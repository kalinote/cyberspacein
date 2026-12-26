"""已入库的会话与消息。查询和本地资料管理均不连接第三方平台。"""

from datetime import datetime, timezone
from hashlib import md5

from fastapi import APIRouter, Depends, Query, Request

from app.core.exceptions import BadRequestException, ForbiddenException, NotFoundException
from app.db.elasticsearch import get_es
from app.db.mongodb import get_mongodb
from app.dependencies.auth import get_current_user
from app.schemas.highlight import HighlightRequestSchema
from app.schemas.response import ApiResponseSchema
from app.schemas.search import SNAPSHOT_PATTERN
from app.service.message_window import close_window
from app.service.auth.service import has_backend_permissions
from app.service.files.content import stream as file_stream
from app.service.files.policy import policy
from app.service.files.reader import CATALOG, PREVIEW, Reader
from app.service.message_moderation import MessageDecision, decide
from app.service.message_history import history_page
from app.service.message_people import roster_page, user_snapshot
from app.service.message import (
    MANAGE, MEDIA, MEDIA_KINDS, MEMBERS, MISSING, find_rows, message_query, project, resolve, stream, visible_chats,
)

router = APIRouter(prefix="/message", tags=["消息"])
BASE = "/conversations/telegram/{cid}"


@router.post("/snapshots/close", summary="关闭消息检索或阅读快照")
async def release(snapshot: str = Query(pattern=SNAPSHOT_PATTERN), user=Depends(get_current_user)):
    """仅回收当前用户的窗口，不返回其内部状态。"""
    await close_window(get_es(), user, snapshot)
    return ApiResponseSchema.success(data=True)


@router.get("/detail/{uuid}", summary="按引用定位会话或消息")
async def detail(uuid: str, user=Depends(get_current_user)):
    """将通用实体链接解析成会话和消息锚点。"""
    item = await resolve(user, uuid)
    return ApiResponseSchema.success(data={
        **{key: item[key] for key in ("uuid", "conversation_id", "record_type")},
        "conversation_name": item.get("conversation_name") or "会话",
    })


@router.get(BASE, summary="会话基本信息与可见范围统计")
async def conversation(cid: str, user=Depends(get_current_user)):
    """只按可见消息聚合，频道身份与用户发言人数分开计算。"""
    ids = await visible_chats(user, cid)
    profile = await find_rows(message_query(ids, [], roles=["conversation"]))
    media = await has_backend_permissions(user, [MEDIA])
    if profile:
        raw = profile[0]["_source"]
        data = project(raw, media)
    else:
        # 仅在物理记录确实不存在时降级，安全模式、已隐藏或已删除资料均不得恢复。
        key = "telegram:conversation:" + cid
        uuid = md5(("message:" + key).encode()).hexdigest()
        if await get_es().exists(index="message", id=uuid):
            raise NotFoundException(MISSING)
        rows = await find_rows(message_query(ids, []), sort=[{"sequence": "desc"}])
        if not rows:
            raise NotFoundException(MISSING)
        item = rows[0]["_source"]
        raw = {}
        data = {k: item[k] for k in ("platform", "conversation_id", "conversation_name", "conversation_type", "spider_name") if k in item}
        data.update(uuid=uuid, source_id=key, record_type="conversation", profile_pending=True, media_resources=[])
        await get_mongodb().message_sources.update_one(
            {"_id": "telegram:" + cid, "profile_pending": {"$exists": False}},
            {"$set": {"profile_pending": datetime.now(timezone.utc)}},
        )
    response = await get_es().search(index="message", query=message_query(ids, []), size=0, track_total_hits=True,
        aggs={
            "senders": {"filter": {"terms": {"sender_type": ["user", "bot"]}},
                        "aggs": {"people": {"cardinality": {"field": "sender_id", "precision_threshold": 40000}}}},
            "first": {"min": {"field": "publish_at"}}, "last": {"max": {"field": "publish_at"}},
            "kinds": {"terms": {"field": "message_type", "size": 40}},
            "replies": {"filter": {"exists": {"field": "reply_to.source_id"}}},
        })
    stats = response["aggregations"]
    data.update(message_count=response["hits"]["total"]["value"], sender_count=stats["senders"]["people"]["value"],
                first_at=stats["first"].get("value_as_string"), last_at=stats["last"].get("value_as_string"),
                type_counts={b["key"]: b["doc_count"] for b in stats["kinds"]["buckets"]},
                replies=stats["replies"]["doc_count"], can_media=media,
                can_members=await has_backend_permissions(user, [MEMBERS]))
    data["can_manage"] = bool(profile) and await has_backend_permissions(user, [MANAGE])
    if not profile:
        data["can_members"] = False
    if keys := raw.get("pinned_message_ids"):
        pins = await find_rows(message_query(ids, [{"terms": {"source_id": keys}}]), 10)
        visible = {p["_source"]["source_id"]: project(p["_source"], media) for p in pins}
        data["pins"] = [visible[k] for k in keys if k in visible]
        if visible:
            source = await get_mongodb().message_sources.find_one({"_id": "telegram:" + cid}, {"announcement": 1})
            approved = (source or {}).get("announcement") or {}
            for pin in pins:
                item = pin["_source"]
                if approved.get("uuid") == item["uuid"] and approved.get("hash") == item.get("content_hash"):
                    data["announcement"] = item.get("clean_content") or "已核实的置顶公告"
                    data["announcement_uuid"] = item["uuid"]
    relations = {key: raw[key] for key in ("linked_conversation_id", "migrated_from_conversation_id",
                                           "migrated_to_conversation_id") if raw.get(key) and raw[key] != cid}
    if relations:
        allowed = set(await visible_chats(user)).intersection(relations.values())
        if allowed:
            linked = await find_rows(message_query(list(allowed), [], roles=["conversation"]), size=len(allowed))
            for hit in linked:
                chat = hit["_source"]
                for key, related in relations.items():
                    if chat["conversation_id"] == related:
                        data.setdefault("related", []).append({
                            "kind": key, "conversation_id": related, "name": chat.get("conversation_name") or related,
                        })
    return ApiResponseSchema.success(data=data)


@router.get(BASE + "/stream", summary="消息上下文与群内检索")
async def messages(
    cid: str, anchor: str | None = None, before: str | None = None, after: str | None = None,
    limit: int = Query(50, ge=1, le=100), keyword: str = Query("", max_length=300),
    sender: str = Query("", max_length=100), message_type: str = Query("", max_length=40),
    start: datetime | None = None, end: datetime | None = None, media: bool = False, topic: str = "", pinned: bool = False,
    snapshot: str | None = Query(None, pattern=SNAPSHOT_PATTERN), user=Depends(get_current_user),
):
    """查看原始上下文时不附加关键词、发言者或日期限制。"""
    filters = []
    if media:
        if not await has_backend_permissions(user, [MEDIA]):
            raise ForbiddenException("无媒体读取权限")
        filters.append({"terms": {"message_type": MEDIA_KINDS}})
    if topic:
        root = await resolve(user, topic, cid, ["message"])
        filters.append({"bool": {"should": [
            {"term": {"thread_id": root["message_id"]}}, {"term": {"source_id": root["source_id"]}},
        ], "minimum_should_match": 1}})
    if keyword or sender or start or end or message_type or pinned:
        if not await has_backend_permissions(user, ["operation:search:entity:execute"]):
            raise ForbiddenException("无检索权限")
    if pinned:
        ids = await visible_chats(user, cid)
        profiles = await find_rows(message_query(ids, [], roles=["conversation"]))
        keys = profiles[0]["_source"].get("pinned_message_ids") if profiles else []
        filters.append({"terms": {"source_id": keys or []}})
    if message_type:
        filters.append({"term": {"message_type": message_type}})
    if sender:
        filters.append({"bool": {"should": [
            {"term": {"sender_id": sender}}, {"match_phrase": {"sender_name": sender}},
            {"term": {"sender_username": {"value": sender.lstrip("@"), "case_insensitive": True}}},
        ], "minimum_should_match": 1}})
    dates = {key: val.isoformat() for key, val in (("gte", start), ("lt", end)) if val}
    if dates:
        filters.append({"range": {"publish_at": dates}})
    return ApiResponseSchema.success(data=await stream(user, cid, anchor, before, after, limit, filters, keyword, snapshot))


@router.get("/{uuid}/history", summary="查看已授权消息的历史修订")
async def history(uuid: str, page: int = Query(1, ge=1, le=10000), user=Depends(get_current_user)):
    """历史只含确有变动的旧版本，关闭时明确返回关闭状态。"""
    data = await history_page(user, uuid, page)
    return ApiResponseSchema.success(data=data)


@router.get("/{uuid}/replies", summary="消息上游回复链及直接回复")
async def replies(uuid: str, page: int = Query(1, ge=1, le=200), user=Depends(get_current_user)):
    """沿直接引用回溯，遇到缺失、跨群或循环回复时保留中断提示。"""
    row = await resolve(user, uuid, roles=["message"])
    cid = row["conversation_id"]
    media = await has_backend_permissions(user, [MEDIA])
    branch = [row]
    seen = {row["source_id"]}
    reason = ""
    while "reply_to" in branch[0]:
        parent = (branch[0].get("reply_to") or {}).get("source_id", "")
        if len(branch) >= 16 or not parent.startswith(f"telegram:{cid}:") or parent in seen:
            reason = "limit" if len(branch) >= 16 else "cycle" if parent in seen else "unavailable"
            break
        hits = await find_rows(message_query([cid], [{"term": {"source_id": parent}}]))
        if not hits:
            reason = "unavailable"
            break
        seen.add(parent)
        branch.insert(0, hits[0]["_source"])
    order = [{"publish_at": "asc"}, {"sequence": "asc"}, {"source_id": "asc"}]
    children = await find_rows(message_query([cid], [{"term": {"reply_to.source_id": row["source_id"]}}]),
                               41, sort=order, from_=(page - 1) * 40)
    root = branch[0] if not reason and branch[0].get("reply_root_id") == branch[0]["source_id"] else None
    if not root and not reason:
        reason = "unknown"
    # 回复根可加速候选查询，展示前仍逐条验证到根的路径，避免穿过隐藏的中间消息。
    discussion, truncated = [], False
    if root:
        nearby = await find_rows(message_query([cid], [{"term": {"reply_root_id": root["source_id"]}}]),
                                 201, sort=order)
        truncated = len(nearby) > 200
        nodes = {n["source_id"]: n for n in branch}
        nodes.update({item["_source"]["source_id"]: item["_source"] for item in nearby[:200]})
        for doc in nodes.values():
            current = doc
            for _ in range(16):
                if not current:
                    break
                if current["source_id"] == root["source_id"]:
                    discussion.append(project(doc, media))
                    break
                current = nodes.get((current.get("reply_to") or {}).get("source_id"))
        discussion.sort(key=lambda item: (item["publish_at"], item["sequence"], item["source_id"]))
    return ApiResponseSchema.success(data={
        "chain": [project(node, media) for node in branch], "incomplete": bool(reason), "reason": reason,
        "root_uuid": root["uuid"] if root else None, "discussion": discussion, "truncated": truncated,
        "replies": [project(x["_source"], media) for x in children[:40] if x["_source"]["source_id"] not in seen],
        "more": len(children) > 40,
    })


@router.get(BASE + "/members", summary="已核实的成员及可见资料")
async def members(
    cid: str, page: int = Query(1, ge=1, le=10000), role: str = "", user=Depends(get_current_user),
    keyword: str = "", scope: str = "all", period: str = "history",
):
    """按会话和轮次查询关系，未请求、不可见和确认为空分别展示。"""
    ids = await visible_chats(user, cid)
    if not await find_rows(message_query(ids, [], roles=["conversation"])):
        raise NotFoundException(MISSING)
    if len(keyword) > 100:
        raise BadRequestException("成员关键词过长")
    return ApiResponseSchema.success(data=await roster_page(get_mongodb(), cid, page, role, keyword, scope, period))


@router.get(BASE + "/users/{uid}", summary="会话内可见用户资料")
async def user_info(cid: str, uid: str, user=Depends(get_current_user)):
    """所属群的成员资料与当前用户可读的发言分别核实。"""
    ids = await visible_chats(user, cid)
    if not await find_rows(message_query(ids, [], roles=["conversation"])):
        raise NotFoundException(MISSING)
    db = get_mongodb()
    data = await user_snapshot(db, cid, uid)
    data["has_avatar"] = False
    if policy().config.catalog_read and await has_backend_permissions(user, [MEDIA, CATALOG, PREVIEW]):
        try:
            current = await Reader.load(db, get_es(), policy(), user)
            await current.avatar(cid, uid)
            data["has_avatar"] = True
        except (NotFoundException, ForbiddenException):
            pass
    return ApiResponseSchema.success(data=data)


@router.get(BASE + "/users/{uid}/avatar", summary="当前成员头像缩略图")
async def avatar(cid: str, uid: str, request: Request, user=Depends(get_current_user)):
    """仅通过带登录凭证的会话请求提供私有缩略图，关闭目录时停止读取。"""
    if not policy().config.catalog_read:
        raise NotFoundException(MISSING)
    current = await Reader.load(get_mongodb(), get_es(), policy(), user)
    return await file_stream(current, request, None, "thumbnail", avatar=(cid, uid))


@router.put("/{uuid}/decision", summary="确认置顶公告或本地撤回指定版本")
async def decision(uuid: str, data: MessageDecision, user=Depends(get_current_user)):
    """操作仅作用于本系统，不修改 Telegram 端的原始会话。"""
    await decide(user, uuid, data)
    return ApiResponseSchema.success(data={"action": data.action})


@router.put("/{uuid}/highlight", summary="标记会话或消息为重点目标")
async def highlight(uuid: str, data: HighlightRequestSchema, user=Depends(get_current_user)):
    """使用消息映射中已有的人工标记字段，采集更新保留该字段。"""
    await resolve(user, uuid)
    await get_es().update(index="message", id=uuid, doc={"highlight": data.is_highlighted}, refresh="wait_for")
    return ApiResponseSchema.success(data={"is_highlighted": data.is_highlighted})
