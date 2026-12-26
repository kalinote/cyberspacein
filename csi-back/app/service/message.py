"""会话、消息流及检索共用的可见范围和展示投影。"""

import asyncio
import re
from html import escape

from app.core.exceptions import BadRequestException, ForbiddenException, NotFoundException
from app.core.safe_mode import visible_query
from app.db.elasticsearch import get_es
from app.db.mongodb import get_mongodb
from app.schemas.constants import ALL_INDEX
from app.schemas.search import EntitySearchPage, EntitySearchRequestSchema, SearchResultSchema
from app.service.message_window import live_hits, message_window, window_search
from app.service.auth.service import has_backend_permissions
from app.service.search import hit_to_search_result, keyword_query_body

READ = "operation:content:message:read"
MEMBERS = "operation:content:message-members:read"
MEDIA = "operation:content:message-media:read"
MANAGE = "operation:content:message:update"
MISSING = "会话或消息不存在，或当前不可见"
FIELDS = (
    "uuid source_id record_type conversation_id conversation_name conversation_type conversation_username "
    "visibility verified member_count pinned_message_ids announcement message_id message_type sequence "
    "publish_at edit_at crawled_at clean_content sender_type sender_name sender_id sender_username "
    "sender_signature reply_to thread_id quote reply_count reactions forward_count view_count media_group_id "
    "media_resources url highlight platform spider_name nsfw content_hash content_clock version_conflict "
    "reply_root_id has_topics linked_conversation_id migrated_from_conversation_id migrated_to_conversation_id "
    "content_blocks forward_origin via_bot_id"
).split()
SORT_KEYS = ("publish_at", "sequence", "source_id")
MEDIA_KINDS = ["image", "video", "animation", "video_note", "voice", "audio", "file", "sticker", "link"]


async def visible_chats(user, cid: str | None = None) -> list[str]:
    """复核来源绑定。普通用户只能读取持有或已有使用授权的来源，另需内容权限。"""
    if not await has_backend_permissions(user, [READ]):
        raise ForbiddenException("无消息读取权限")
    db = get_mongodb()
    scope = {"_id": "telegram:" + cid} if cid else {"_id": {"$regex": "^telegram:-[0-9]+$"}}
    if not user.is_system:
        accounts = await db.action_accounts.distinct("_id", {"is_deleted": False, "$or": [
            {"owner_id": user.id},
            {"grants": {"$elemMatch": {"user_id": user.id, "target": "telegram", "operation": "use_credentials"}}},
        ]})
        scope["account_id"] = {"$in": accounts}
    keys = await db.message_sources.distinct("_id", scope)
    if cid and not keys:
        raise NotFoundException(MISSING)
    return [key.split(":", 1)[1] for key in keys]


def message_query(ids: list[str], filters: list, keyword: str = "", roles=None, media=False) -> dict:
    """对关键词、附件文件名和会话归属统一过滤，未分类消息遵循系统安全模式。

    Args:
        ids: 当前用户可读的规范会话编号。
        filters: 已验证的额外过滤条件。
        keyword: 纯文本查询，不接受用户提供的查询表达式。
        roles: 会话资料或实际消息。
        media: 是否允许文件名命中。
    """
    roles = roles or ["message"]
    clauses = [{"terms": {"conversation_id": ids}}, {"term": {"spider_name": "telegram"}},
               {"terms": {"record_type": roles}}, *filters]
    body = {"filter": clauses, "must_not": [{"term": {"deleted": True}}, {"term": {"status": "deleted"}}]}
    if keyword and (term := keyword.strip()):
        fields = ["clean_content", "sender_name", "announcement"]
        if "conversation" in roles:
            fields.append("conversation_name^3")
        bare = term.lstrip("@")
        choices = [{"multi_match": {"query": term, "fields": fields, "operator": "and"}},
                   {"term": {"sender_username": {"value": bare, "case_insensitive": True}}},
                   {"term": {"sender_id": term}}, {"term": {"message_id": term}}]
        if media:
            choices.append({"nested": {"path": "media_resources", "ignore_unmapped": True, "query": {
                "bool": {"minimum_should_match": 1, "should": [
                    {"match": {"media_resources.file_name": {"query": term, "operator": "and"}}},
                    {"prefix": {"media_resources.file_name.keyword": {"value": term, "case_insensitive": True}}},
                ]},
            }}})
        if "conversation" in roles:
            choices.extend([{"term": {"conversation_username": {"value": bare, "case_insensitive": True}}},
                            {"term": {"conversation_id": term}}])
        body.update(should=choices, minimum_should_match=1)
    return visible_query({"bool": body})


def content_version(row: dict) -> str:
    """按实体及实质内容生成标注、证据和历史共用的版本标识，互动数不会改变版本。"""
    from app.service.files.policy import digest

    if row.get("record_type") == "conversation":
        return digest([row["uuid"], row.get("conversation_name"), row.get("clean_content"), row.get("conversation_username")])
    return digest([row["uuid"], row.get("content_hash") or row.get("clean_content")])


def project(row: dict, media: bool) -> dict:
    """输出可见字段，跨群引用、过期文件引用及未获准的附件信息不透传。"""
    from app.service.files.telegram_links import media_version

    private = {"nsfw", "content_hash", "content_clock", "version_conflict", "reply_root_id", "thread_id", "quote",
               "pinned_message_ids", "linked_conversation_id", "migrated_from_conversation_id", "migrated_to_conversation_id"}
    private.update({"content_blocks", "forward_origin", "via_bot_id"})
    item = {k: row[k] for k in FIELDS if k in row and k not in private}
    item["content_version"] = content_version(row)
    item["safety"] = "unknown" if row.get("nsfw") is None else "sensitive" if row["nsfw"] else "safe"
    # 只输出经原文校对的 UTF-16 区间，不传外链、Telegram 媒体标识和隐藏转发对象。
    spans, offset = [], 0
    text = item.get("clean_content") or ""
    for part in row.get("content_blocks") or []:
        if not isinstance(part, dict) or not isinstance(part.get("text"), str):
            continue
        end = offset + len(part["text"].encode("utf-16-le")) // 2
        if part.get("type") in {"emoji", "mention", "link"} and end > offset:
            spans.append({"type": part["type"], "start": offset, "end": end})
        offset = end
    if spans and text == "".join(p["text"] for p in row["content_blocks"]
                                  if isinstance(p, dict) and isinstance(p.get("text"), str)):
        item["spans"] = spans
    if row.get("forward_origin"):
        item["forwarded"] = True
    if row.get("via_bot_id"):
        item["via_bot"] = True
    if media and (version := media_version(row)):
        item["media_version"] = version
    if not re.fullmatch(r"https://t\.me/[A-Za-z0-9_]+(?:/[0-9]+)?", item.get("url") or ""):
        item.pop("url", None)
    if "reply_to" in item:
        item["reply_to"] = {}
    item["media_resources"] = [
        {k: entry[k] for k in ("role", "type", "file_name", "mime_type", "size") if k in entry}
        for entry in item.get("media_resources", []) if media
    ]
    return item


async def find_rows(query: dict, size=1, *, window=None, **options) -> list:
    """查询指定角色的消息记录，默认按业务主键精确取一条。"""
    if window:
        result = await window_search(get_es(), window, {
            "query": query, "size": size, "_source": ["entity_type", "source_id"], **options,
        })
    else:
        result = await get_es().search(index="message", query=query, size=size, source=FIELDS,
                                       ignore_unavailable=True, allow_no_indices=True, **options)
    return result["hits"]["hits"]


async def resolve(user, key: str, cid=None, roles=None) -> dict:
    """通过 UUID 或当前会话内的原始消息键解析定位目标。"""
    ids = await visible_chats(user, cid)
    test = {"term": {"source_id": key}} if cid and key.startswith(f"telegram:{cid}:") else {"ids": {"values": [key]}}
    hits = await find_rows(message_query(ids, [test], roles=roles or ["conversation", "message"])) if ids else []
    if not hits:
        raise NotFoundException(MISSING)
    return hits[0]["_source"]


async def search_with_messages(es, params: EntitySearchRequestSchema, user):
    """一次 Elasticsearch 查询完成跨类型排序及分页，旧索引和消息使用独立过滤分支。

    Args:
        es: 共享只读检索连接。
        params: 当前页面的全文搜索参数。
        user: 当前登录用户。
    """
    if params.search_mode != "keyword":
        raise BadRequestException("消息仅支持关键词检索")
    allowed = await visible_chats(user, params.conversation_id)
    if params.conversation_visibility:
        # 公开范围只取当前可见资料，不根据消息快照猜测。
        matched = []
        for offset in range(0, len(allowed), 500):
            visible = message_query(allowed[offset:offset + 500], [
                {"term": {"visibility": params.conversation_visibility}},
            ], roles=["conversation"])
            result = await es.search(index="message", query=visible, size=500, source=["conversation_id"],
                                     ignore_unavailable=True, allow_no_indices=True)
            matched.extend(hit["_source"]["conversation_id"] for hit in result["hits"]["hits"])
        allowed = matched
    legacy = [name for name in (params.entity_type or []) if name in ALL_INDEX]
    roles = params.message_records or ["conversation", "message"]
    old = params.model_copy(update={"entity_type": legacy or None})
    body = keyword_query_body(old, (params.page - 1) * params.page_size, params.page_size)
    filters = []
    for flag, field in ((params.platform, "platform"), (params.nsfw, "nsfw"), (params.aigc, "aigc"),
                        (params.author, "sender_name.keyword"), (params.message_type, "message_type"),
                        (params.sender_id, "sender_id")):
        if flag is not None:
            filters.append({"term": {field: flag}})
    if params.is_highlighted is not None:
        filters.append({"term": {"highlight": True}} if params.is_highlighted else
                       {"bool": {"must_not": [{"term": {"highlight": True}}]}})
    dates = {op: value.isoformat() for op, value in (("gte", params.start_at), ("lte", params.end_at)) if value}
    if dates:
        filters.append({"bool": {"should": [
            {"range": {"publish_at": dates}},
            {"bool": {"filter": [{"term": {"record_type": "conversation"}}, {"range": {"crawled_at": dates}}]}},
        ], "minimum_should_match": 1}})
    can_media = await has_backend_permissions(user, [MEDIA])
    clauses = [message_query(allowed, filters, params.keywords, roles, can_media)]
    if legacy:
        # 旧索引的授权和查询仍走原过滤条件，消息不能从该分支命中。
        clauses.append({"bool": {"filter": [{"terms": {"_index": legacy}}], "must": [body["query"]]}})
    body["query"] = {"bool": {"should": clauses, "minimum_should_match": 1}}
    body["track_total_hits"] = True
    if "runtime_mappings" in body:
        clock = body["runtime_mappings"]["content_time"]
        body["runtime_mappings"] = {"content_time": {**clock, "script": """
          if (doc.containsKey('record_type') && doc['record_type'].size() > 0) {
            if (doc['publish_at'].size() > 0) {emit(doc['publish_at'].value.toInstant().toEpochMilli());}
            else {emit(doc['crawled_at'].value.toInstant().toEpochMilli());}
          } else {""" + clock["script"] + "}"}}
    indices = [*legacy, "message"]
    scope = [params.model_dump(mode="json", exclude={"page", "snapshot"}), can_media]
    async with message_window(es, user, params.snapshot, allowed, scope, indices) as window:
        if window:
            result = await window_search(es, window, body)
            hits = await live_hits(es, result["hits"]["hits"], allowed)
        else:
            result = await es.search(index=indices, body=body, ignore_unavailable=True, allow_no_indices=True)
            hits = result["hits"]["hits"]
    items = []
    for hit in hits:
        raw = hit["_source"]
        if raw.get("entity_type") != "message":
            items.append(await hit_to_search_result(hit))
            continue
        row = project(raw, can_media)
        chat = row["record_type"] == "conversation"
        name = row.get("conversation_name") or row["conversation_id"]
        text = row.get("clean_content") or ""
        filenames = [f["file_name"] for f in row["media_resources"] if f.get("file_name")]
        if not text:
            text = " · ".join(filenames) or ("暂无简介" if chat else "仅包含附件或服务事件")
        needle = (params.keywords or "").strip()
        pos = text.casefold().find(needle.casefold()) if needle else -1
        begin = max(0, pos - 55)
        snippet = ("…" if begin else "") + text[begin:begin + 180]
        items.append(SearchResultSchema(
            uuid=row["uuid"], entity_type="message", record_type=row["record_type"], conversation_id=row["conversation_id"],
            source_id=row["source_id"], data_version=1, platform=row["platform"], section=row["conversation_type"],
            title=escape(name), clean_content=escape(snippet), author_name=row.get("sender_name") or "",
            update_at=row.get("publish_at") or row["crawled_at"], keywords=filenames, nsfw=raw.get("nsfw"), aigc=None,
            message_type=row.get("message_type"), member_count=row.get("member_count"), sender_type=row.get("sender_type"),
            content_version=row["content_version"],
            keywords_hits=int(pos >= 0), is_highlighted=bool(row.get("highlight")),
        ))
    page = EntitySearchPage.create(items, result["hits"]["total"]["value"], params.page, params.page_size)
    if window:
        page.snapshot = window["_id"]
    return page


async def stream(user, cid, anchor=None, before=None, after=None, limit=50, filters=None, keyword="", snapshot=None):
    """读取一段有序消息。翻页时重新核验边界并按发布时间、序号和来源键排他续读。

    Args:
        user: 当前用户。
        cid: 已配置的会话编号。
        anchor: 定位到指定消息并读取上下文。
        before: 向前翻页的排他边界。
        after: 向后翻页的排他边界。
        limit: 返回的消息数量上限。
        filters: 查看发言者、媒体或时间范围时附加的限制。
        keyword: 会话内检索词。
        snapshot: 首屏申请或沿用当前范围的短期快照。
    """
    if sum(bool(x) for x in (anchor, before, after)) > 1:
        raise BadRequestException("定位和翻页参数不能同时使用")
    ids = await visible_chats(user, cid)
    can_media = await has_backend_permissions(user, [MEDIA])
    query = message_query(ids, filters or [], keyword, media=can_media)
    pivot = anchor or before or after
    boundary = []
    scope = ["stream", cid, filters or [], keyword, can_media]
    async with message_window(get_es(), user, snapshot, ids, scope, ["message"]) as window:
        if pivot:
            match = {"term": {"source_id": pivot}} if pivot.startswith(f"telegram:{cid}:") else {"ids": {"values": [pivot]}}
            boundary = await find_rows({"bool": {"filter": [query, match]}}, **(
                {"window": window, "sort": [{field: "asc"} for field in (*SORT_KEYS, "_shard_doc")]} if window else {}
            ))
            if not boundary:
                raise NotFoundException(MISSING)
        cursor = None
        if boundary:
            cursor = boundary[0]["sort"] if window else [boundary[0]["_source"][k] for k in SORT_KEYS]

        async def read(side, count):
            """额外读取一条判断是否还有内容，避免把边界行重复返回。"""
            opts = {"sort": [{field: side} for field in SORT_KEYS]}
            if window:
                opts["window"] = window
                opts["sort"].append({"_shard_doc": side})
            if cursor:
                opts["search_after"] = cursor
            return await find_rows(query, count + 1, **opts)

        if anchor:
            older, newer = await asyncio.gather(read("desc", limit - 1), read("asc", limit - 1))
            left = min(len(older), max(limit // 2, limit - 1 - len(newer)))
            right = limit - 1 - left
            hits = older[:left][::-1] + boundary + newer[:right]
            has_older, has_newer = len(older) > left, len(newer) > right
        elif after:
            hits = await read("asc", limit)
            has_older, has_newer = True, len(hits) > limit
            hits = hits[:limit]
        else:
            hits = await read("desc", limit)
            has_older, has_newer = len(hits) > limit, bool(before)
            hits = hits[:limit][::-1]
        if window:
            hits = await live_hits(get_es(), hits, ids)
    rows = [project(hit["_source"], can_media) for hit in hits]
    targets = set()
    for hit in hits:
        raw = hit["_source"]
        parent = (raw.get("reply_to") or {}).get("source_id", "")
        if parent.startswith(f"telegram:{cid}:") and parent != raw["source_id"]:
            targets.add(parent)
        if raw.get("thread_id"):
            targets.add(f"telegram:{cid}:{raw['thread_id']}")
    lookup = {}
    if targets:
        for hit in await find_rows(message_query(ids, [{"terms": {"source_id": list(targets)}}]), len(targets)):
            target = hit["_source"]
            lookup[target["source_id"]] = {
                "uuid": target["uuid"], "sender_name": target.get("sender_name"),
                "text": (target.get("clean_content") or "")[:96], "message_type": target["message_type"],
            }
    if rows:
        counts = await get_es().search(index="message", size=0, query=message_query(ids, [
            {"terms": {"reply_to.source_id": [r["source_id"] for r in rows]}}
        ]), aggs={"counts": {"terms": {"field": "reply_to.source_id", "size": len(rows)}}})
        replies = {b["key"]: b["doc_count"] for b in counts["aggregations"]["counts"]["buckets"]}
        for row, hit in zip(rows, hits):
            raw = hit["_source"]
            row["visible_replies"] = replies.get(row["source_id"], 0)
            if "reply_to" in raw:
                parent = (raw.get("reply_to") or {}).get("source_id")
                row["parent"] = lookup.get(parent) if parent != raw["source_id"] else None
                if row["parent"]:
                    row["reply_to"] = {"source_id": parent}
                    if raw.get("quote"):
                        row["quote"] = raw["quote"]
            if raw.get("thread_id") and (topic := lookup.get(f"telegram:{cid}:{raw['thread_id']}")):
                row.update(thread_id=raw["thread_id"], topic=topic)
    return {**({"snapshot": window["_id"]} if window else {}),
            "items": rows, "has_older": has_older, "has_newer": has_newer,
            "anchor_uuid": boundary[0]["_id"] if anchor else None}
