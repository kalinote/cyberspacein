"""专用消息流的幂等入库。业务分项仅在后端回执成功后确认队列。"""

import re
from datetime import datetime

from csi_base_component_sdk import ComponentFailure
from csi_base_component_sdk.messaging import part_digest, validate_part
from elasticsearch import BadRequestError
from elasticsearch.helpers import streaming_bulk

INDEX = "message_v1"
ALIAS = "message"
KEYWORDS = (
    "uuid", "source_id", "entity_type", "record_type", "platform", "spider_name", "conversation_id",
    "conversation_type", "conversation_username", "visibility", "status", "linked_conversation_id",
    "migrated_from_conversation_id", "migrated_to_conversation_id",
    "parent_conversation_id", "pinned_message_ids", "message_id", "message_type", "sender_id", "sender_type",
    "sender_username", "via_bot_id", "thread_id", "reply_root_id", "media_group_id", "url", "content_hash",
)
COUNTS = ("data_version", "sequence", "view_count", "forward_count", "reply_count", "member_count")
NAMES = ("conversation_name", "sender_name", "sender_signature")
TIMES = ("publish_at", "edit_at", "crawled_at")
NAME_TYPE = {"type": "text", "fields": {"keyword": {"type": "keyword", "ignore_above": 256}}}
FIELDS = {
    **{key: {"type": "keyword", "ignore_above": 2048} for key in KEYWORDS},
    **{key: {"type": "long"} for key in COUNTS},
    **{key: NAME_TYPE for key in NAMES},
    **{key: {"type": "date"} for key in TIMES},
    **{key: {"type": "boolean"} for key in ("verified", "has_topics")},
    **{key: {"type": "text"} for key in ("clean_content", "announcement", "quote")},
    **{key: {"type": "object", "enabled": False}
       for key in ("content_blocks", "reactions", "forward_origin", "media_summary")},
    "reply_to": {"properties": {"source_id": {"type": "keyword"}}},
    "media_resources": {"type": "nested", "properties": {
        **{key: {"type": "keyword"} for key in ("type", "media_id", "role", "mime_type")},
        "file_name": NAME_TYPE, "size": {"type": "long"},
    }},
}
# 内容按平台编辑时间保护，互动、资料按采集时间更新。两者都不改写人工标记。
MERGE = """
if (ctx._source.deleted == true || ctx._source.status == 'deleted') { ctx.op = 'noop'; return; }
def doc = params.doc;
boolean profile = doc.record_type == 'conversation';
boolean recent = !ctx._source.containsKey('observation_clock') || params.observed >= ctx._source.observation_clock;
boolean newer = !ctx._source.containsKey('content_clock') || params.version > ctx._source.content_clock;
if ((profile && recent) || (!profile && newer)) {
  if (!profile) {
    ctx._source.remove('version_conflict');
    for (def key : params.replaced) {
      if (!doc.containsKey(key)) { ctx._source.remove(key); }
    }
  } else if (doc.containsKey('pinned_message_ids') && !params.pins_complete &&
             ctx._source.pinned_message_ids != null) {
    def pins = new ArrayList(doc.pinned_message_ids);
    for (def key : ctx._source.pinned_message_ids) {
      if (pins.size() < 10 && !pins.contains(key)) { pins.add(key); }
    }
    doc.pinned_message_ids = pins;
  }
  for (def entry : doc.entrySet()) {
    if (!params.interactions.contains(entry.getKey())) {
      ctx._source[entry.getKey()] = entry.getValue();
    }
  }
  ctx._source.content_clock = params.version;
} else if (!profile && params.version == ctx._source.content_clock && ctx._source.content_hash != doc.content_hash) {
  ctx._source.version_conflict = true;
}
if (recent) {
  for (def key : params.interactions) {
    if (doc.containsKey(key)) { ctx._source[key] = doc[key]; }
  }
  ctx._source.observation_clock = params.observed;
}
"""


def _ensure_index(client):
    """显式创建单一写别名，拒绝覆盖已有同名物理索引或错配别名。"""
    if not client.indices.exists_alias(name=ALIAS):
        if client.indices.exists(index=ALIAS):
            raise ComponentFailure("消息索引名称冲突，请核对物理索引与写入别名")
        try:
            client.indices.create(
                index=INDEX, aliases={ALIAS: {"is_write_index": True}},
                settings={"number_of_shards": 1, "number_of_replicas": 0},
                mappings={"dynamic": "strict", "properties": {
                    **FIELDS, "observation_clock": {"type": "long"}, "content_clock": {"type": "long"},
                    "version_conflict": {"type": "boolean"}, "deleted": {"type": "boolean"},
                    "highlight": {"type": "boolean"}, "nsfw": {"type": "boolean"},
                }},
            )
        except BadRequestError:
            if not client.indices.exists_alias(name=ALIAS):
                raise
    alias = client.indices.get_alias(name=ALIAS)
    if set(alias) != {INDEX} or not alias[INDEX]["aliases"][ALIAS].get("is_write_index"):
        raise ComponentFailure("消息写入别名与当前版本不匹配")
    fields = ("migrated_from_conversation_id", "migrated_to_conversation_id")
    mapping = client.indices.get_mapping(index=INDEX)[INDEX]["mappings"]["properties"]
    if any(k in mapping and mapping[k].get("type") != "keyword" for k in fields):
        raise ComponentFailure("会话迁移字段类型不匹配")
    if missing := {k: FIELDS[k] for k in fields if k not in mapping}:
        client.indices.put_mapping(index=INDEX, properties=missing)


def _update(doc):
    """只允许声明的业务字段进入 ES，禁用原始采集对象和控制数据。"""
    doc = dict(doc)
    pins = doc.pop("pins_complete", False) is True and doc["record_type"] == "conversation"
    if doc.keys() - FIELDS.keys():
        raise ComponentFailure("消息包含未注册字段")
    for key in TIMES:
        if key in doc and not datetime.fromisoformat(doc[key].replace("Z", "+00:00")).tzinfo:
            raise ComponentFailure("消息时间缺少时区")
    observed = int(datetime.fromisoformat(doc["crawled_at"].replace("Z", "+00:00")).timestamp() * 1_000_000)
    latest = doc.get("edit_at") or doc.get("publish_at") or doc["crawled_at"]
    version = int(datetime.fromisoformat(latest.replace("Z", "+00:00")).timestamp() * 1_000_000)
    return {
        "_op_type": "update", "_index": ALIAS, "_id": doc["uuid"], "_retry_on_conflict": 3,
        "scripted_upsert": True, "upsert": {},
        "script": {"lang": "painless", "source": MERGE, "params": {
            "doc": doc, "observed": observed, "version": version, "pins_complete": pins,
            "replaced": ["reply_to", "reply_root_id", "thread_id", "quote", "media_resources", "media_group_id",
                         "content_blocks", "media_summary", "forward_origin"],
            "interactions": ["view_count", "forward_count", "reply_count", "reactions", "crawled_at"],
        }},
    }


def _repair_roots(client, seeds):
    """在单个会话内分层读取直接引用，补算后到父项影响的回复根。

    Args:
        client: 已核验写别名的 ES 连接。
        seeds: 实际写入的消息键。每批最多扩展 16 层、2000 条。
    """
    if not seeds:
        return
    cid = seeds[0]["conversation_id"]
    prefix = "telegram:" + cid + ":"
    rows, visited = {}, set()
    frontier = {doc["source_id"] for doc in seeds}
    for _ in range(16):
        if not frontier or len(rows) >= 2000:
            break
        level = sorted(frontier)
        visited.update(frontier)
        frontier = set()
        result = client.search(
            index=ALIAS, size=2000 - len(rows), seq_no_primary_term=True,
            source=["source_id", "reply_to", "reply_root_id"], allow_partial_search_results=False,
            query={"bool": {
                "filter": [{"term": {"conversation_id": cid}}, {"term": {"record_type": "message"}},
                           {"term": {"spider_name": "telegram"}}],
                "must_not": [{"term": {"deleted": True}}, {"term": {"status": "deleted"}}],
                "should": [{"terms": {"source_id": level}}, {"terms": {"reply_to.source_id": level}}],
                "minimum_should_match": 1,
            }},
        )
        for hit in result["hits"]["hits"]:
            doc = hit["_source"]
            key = doc["source_id"]
            if not key.startswith(prefix):
                continue
            rows[key] = hit
            parent = (doc.get("reply_to") or {}).get("source_id", "")
            if parent.startswith(prefix) and parent not in visited:
                frontier.add(parent)
            if key not in visited:
                frontier.add(key)
    updates = []
    for hit in rows.values():
        doc = item = hit["_source"]
        if "reply_to" not in doc:
            continue
        seen = set()
        while item and "reply_to" in item and len(seen) < 16:
            key = item["source_id"]
            if key in seen:
                break
            seen.add(key)
            parent = (item.get("reply_to") or {}).get("source_id")
            item = rows.get(parent, {}).get("_source")
        if not item or "reply_to" in item:
            continue
        root = item["source_id"]
        if root != item.get("reply_root_id") or root == doc.get("reply_root_id"):
            continue
        updates.append({
            "_op_type": "update", "_index": ALIAS, "_id": hit["_id"],
            "_if_seq_no": hit["_seq_no"], "_if_primary_term": hit["_primary_term"],
            "doc": {"reply_root_id": root},
        })
    if updates:
        results = streaming_bulk(client, updates, raise_on_error=False, require_alias=True, refresh="wait_for")
        if sum(ok for ok, _ in results) != len(updates):
            raise ComponentFailure("回复链修复期间消息已变化，请续跑核对")


def store_parts(component, client, entries):
    """先核对待确认页和分项，再写 ES 并确认业务回执，失败时保留原页以便续跑。

    Args:
        component: 仅有存储权限的 SDK 组件上下文。
        client: 已配置的 ES 连接。
        entries: 当前一批消息分项及队列交付编号。
    """
    pages = {}
    phase = "分项校验"
    try:
        for item, tag in entries:
            payload = item["payload"]
            validate_part(item, payload.get("conversation_id", "-1"))
            page, key = item["event_key"].split(":")
            if not re.fullmatch("[a-f0-9]{64}", page) or key != part_digest(item):
                raise ComponentFailure("消息签收键与内容不匹配")
            pages.setdefault(page, []).append((key, item, tag))
        for page, rows in pages.items():
            keys = [k for k, _, _ in rows]
            phase = "来源核对与用户合并"
            state = component.message_batch("prepare", page=page, keys=keys)
            if not state.get("duplicate"):
                docs = [_update(item["payload"]) for _, item, _ in rows if item["kind"] == "message"]
                if docs:
                    phase = "索引检查"
                    _ensure_index(client)
                    phase = "消息写入"
                    results = streaming_bulk(client, docs, raise_on_error=False, max_retries=2, require_alias=True,
                                             refresh="wait_for")
                    if sum(ok for ok, _ in results) != len(docs):
                        raise ComponentFailure("部分消息写入失败，保留本批次以便重放")
                    phase = "回复根补算"
                    _repair_roots(client, [item["payload"] for _, item, _ in rows
                                           if item["payload"].get("record_type") == "message"])
                phase = "进度确认"
                component.message_batch("commit", page=page, keys=keys)
            phase = "队列确认"
            for _, _, tag in rows:
                if not component.rabbitmq.ack_message(tag):
                    raise ComponentFailure("消息已入库，队列确认失败")
                component.mark_successful_result()
    except ComponentFailure:
        raise
    except Exception as exc:
        raise ComponentFailure(f"消息{phase}失败（{type(exc).__name__}），未确认项将在续跑时重放") from None
