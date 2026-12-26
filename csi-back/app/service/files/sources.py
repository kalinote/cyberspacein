"""只读业务来源，迁移、授权、修复和撤回共用同一套版本判定。"""

from collections import defaultdict

from bson import ObjectId

from .extract import LAYERS, source_layers
from .policy import ES_TYPES, MONGO_TYPES

ES_FIELDS = (
    "uuid platform url title nsfw deleted status topic_id parent_id source_id publish_at update_at "
    "conversation_id conversation_name message_id spider_name sender_name record_type"
).split()
MONGO_EXTRA = {
    "platform": ("name", "is_deleted", "tags", "url"),
    "user": ("uuid", "platform", "user_id", "source_id", "spider_name", "status"),
    "wiki": ("title", "status"),
    "wiki_revision": ("snapshot.title",),
    "analysis_artifact": ("retained_by", "expires_at"),
}
FIELDS = {
    scope: sorted(
        {key for keys in layers.values() for key in keys}
        | set(ES_FIELDS if scope in ES_TYPES else MONGO_EXTRA.get(scope, ()))
    )
    for scope, layers in LAYERS.items()
}
FIELDS["wiki_revision"] = ["revision", "wiki_id", "snapshot.title", "snapshot.content_tree"]
FIELDS["manual"] = ["owner", "name", "file_id", "status", "version"]
FIELDS["message"] += ["content_hash", "content_clock", "sequence", "version_conflict"]


def identity(value) -> str:
    """给 ObjectId 保留类型标识，数字和文本键不混用。"""
    if isinstance(value, ObjectId):
        return "oid:" + str(value)
    if not isinstance(value, str) or not value or value.startswith("oid:"):
        raise ValueError("不支持的来源主键")
    return value


def scope_for(ref: dict) -> str:
    """按已保存的归属和层选择适配器，忽略客户端的集合选择。"""
    if ref["layer"] == "edited_html":
        return "edit"
    if ref["layer"].startswith("wiki_revision:"):
        return "wiki_revision"
    return ref["owner_type"]


async def read_records(db, es, scope: str, ids: list, *, batch_size=32, throttle=None) -> dict:
    """按批次复读真实来源，不取平台凭证、向量、私有正文或用户登录资料。

    Args:
        db: MongoDB 连接。
        es: Elasticsearch 连接。
        scope: 已登记的来源类型。
        ids: 原始来源主键集合。
        batch_size: 单次查询文档数量上限。
        throttle: 后台扫描时按原始库请求计入批次预算。
    """
    ids = list(dict.fromkeys(ids))
    output = {}
    for start in range(0, len(ids), batch_size):
        if throttle:
            await throttle()
        chunk = ids[start : start + batch_size]
        if scope in ES_TYPES:
            result = await es.mget(index=scope, ids=chunk, source_includes=FIELDS[scope], realtime=True)
            if len(result["docs"]) != len(chunk):
                raise RuntimeError("来源批量复查不完整")
            for item in result["docs"]:
                if "error" in item:
                    raise RuntimeError("来源分片不可用")
                if item.get("found") and item.get("_source") is not None:
                    row = item["_source"]
                    if row.get("uuid") and row["uuid"] != item["_id"]:
                        raise ValueError("来源键与实体编号冲突")
                    output[item["_id"]] = row
        else:
            if scope == "manual":
                table, query = "file_jobs", {"kind": "upload", "_id": {"$in": chunk}}
            else:
                table = MONGO_TYPES[scope]
                query = {"_id": {"$in": [ObjectId(x[4:]) if x.startswith("oid:") else x for x in chunk]}}
            async for record in db[table].find(query, dict.fromkeys(FIELDS[scope], 1)):
                output[identity(record["_id"])] = record
    return output


async def current_layers(db, es, items: list[dict], *, throttle=None) -> dict:
    """批量核对引用的权威版本、修订覆盖情况及来源是否仍然存在。

    Args:
        db: 目录和 MongoDB 来源连接。
        es: 实体只读连接。
        items: 受控引用或同步指针。
        throttle: 维护任务可传入原始库限速器。
    Returns:
        以来源层主键映射到实际来源的字典，不可用项不出现在结果中。
    """
    groups = defaultdict(dict)
    for ref in items:
        groups[scope_for(ref)][ref.get("owner_key") or ref["_id"]] = ref
    verified = {}
    for scope, refs in groups.items():
        ids = [r["owner_id"] for r in refs.values()]
        if scope == "edit":
            ids = [f"{r['owner_type']}:{r['owner_id']}" for r in refs.values()]
        if scope == "wiki_revision":
            ids = [r["record_id"] for r in refs.values()]
        records = await read_records(db, es, scope, ids, throttle=throttle)
        if scope == "manual":
            for key, ref in refs.items():
                row = records.get(ref["owner_id"])
                if (
                    row
                    and row.get("status") == "succeeded"
                    and row.get("version") == ref["owner_version"]
                    and row.get("file_id") == ref.get("file_id", row.get("file_id"))
                ):
                    verified[key] = row
            continue
        if scope in ("article", "forum"):
            edits = await read_records(db, es, "edit", [scope + ":" + x for x in ids], throttle=throttle)
        if scope == "edit":
            parents = {}
            for kind in ("article", "forum"):
                keys = [r["owner_id"] for r in refs.values() if r["owner_type"] == kind]
                parents[kind] = await read_records(db, es, kind, keys, throttle=throttle)
        if scope == "wiki_revision":
            pages = await read_records(db, es, "wiki", [r["owner_id"] for r in refs.values()], throttle=throttle)
        for raw_id, row in records.items():
            for layer in source_layers(scope, raw_id, row, extract=False):
                ref = refs.get(layer.key)
                if not ref or layer.version != ref["owner_version"]:
                    continue
                if (
                    scope in ("article", "forum")
                    and layer.name == "collected_html"
                    and scope + ":" + raw_id in edits
                ):
                    continue
                if scope == "edit":
                    parent = parents[layer.kind].get(layer.owner)
                    if not parent:
                        continue
                    row = {**parent, "_edited_version": row["version"]}
                if scope == "wiki_revision":
                    page = pages.get(layer.owner)
                    if not page or page.get("status") == "deleted":
                        continue
                    row = {**row, "title": row["snapshot"].get("title")}
                if row.get("is_deleted") or row.get("deleted") or row.get("status") == "deleted":
                    continue
                verified[layer.key] = row
    return verified
