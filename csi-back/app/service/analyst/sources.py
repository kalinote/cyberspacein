"""调查入口与可定位的业务引用，安全过滤发生在读取原文之前。"""

from __future__ import annotations

from elasticsearch import NotFoundError

from app.core.exceptions import BadRequestException, ForbiddenException, NotFoundException
from app.core.safe_mode import content_blocked
from app.db.elasticsearch import get_es
from app.db.mongodb import get_mongodb
from app.schemas.agent.investigation import Citation, ReportPayload
from app.service import evidence, safe_content
from app.service.analyst.access import CONTENT_TYPES, AnalysisScope
from app.service.analyst.snapshot import digest
from app.service.analyst.evidence import graph_source_types

PERMISSIONS = {
    **{kind: f"operation:content:{kind}:read" for kind in CONTENT_TYPES},
    "wiki": "operation:target:wiki:read", "evidence": "operation:evidence:chain:read",
    "action": "operation:action:instance:read", "alert": "operation:alert:instance:read",
}
_PROJECTIONS = {
    "target": ("intel_targets", ("name", "updated", "version")),
    "action": ("action_instances", ("status", "updated_at", "created_at")),
    "alert": ("alert_instances", ("title", "updated_at", "created_at", "status")),
}
ENTITY_FIELDS = ("title", "clean_content", "safe_raw_content", "author_name", "summary", "description")
ISSUES = {
    "deleted": "来源已删除或不存在", "restricted": "来源无权读取", "changed": "来源版本已变化",
    "locator": "定位字段、章节、节点或边不存在", "mismatch": "摘录与指定位置的原文不符",
    "unavailable": "暂时无法核验来源",
}


async def read_source(actor: AnalysisScope, kind: str, key: str) -> tuple[str, dict]:
    """读取获准的最新版本，只给调用方返回可核对字段。

    Args:
        actor: 当前查看人或运行发起人。
        kind: 经枚举约束的业务类型。
        key: 服务端按主键读取的来源编号。

    Returns:
        版本标识和受控内容，调用方不得将完整内容写入事件。
    """
    if not actor.user_id or (kind in PERMISSIONS and not actor.allows(PERMISSIONS[kind])):
        raise ForbiddenException("没有读取调查来源的权限")
    db = get_mongodb()
    if kind in CONTENT_TYPES:
        try:
            hit = await get_es().get(index=kind, id=key, _source_includes=[*ENTITY_FIELDS, "nsfw"])
        except NotFoundError as exc:
            raise NotFoundException("实体不存在") from exc
        document = hit["_source"]
        if content_blocked(document):
            raise ForbiddenException("当前安全模式禁止读取该来源")
        version = f"{hit['_seq_no']}:{hit['_primary_term']}"
        if kind in {"article", "forum"}:
            overlay = await safe_content.read_safe_content(kind, key, document)
            version += ":" + overlay["safe_content_version"]
            document["safe_raw_content"] = overlay["safe_raw_content"]
        return version, {name: document[name] for name in ENTITY_FIELDS if name in document}
    if kind == "wiki":
        row = await db.wiki_pages.find_one({"_id": key}, {"revision": 1, "title": 1, "source_note": 1, "content_tree": 1})
        if not row:
            raise NotFoundException("Wiki 页面不可用")
        return str(row["revision"]), row
    if kind == "evidence":
        row = await evidence.get_chain(key)
        for entity_type in graph_source_types(row):
            if entity_type not in PERMISSIONS or not actor.allows(PERMISSIONS[entity_type]):
                raise ForbiddenException("无权访问证据链关联来源")
        return str(row["revision"]), row
    if kind not in _PROJECTIONS:
        raise BadRequestException("不支持该调查来源")
    collection, fields = _PROJECTIONS[kind]
    row = await db[collection].find_one(
        {"_id": key, "deleted": {"$ne": True}, "is_deleted": {"$ne": True}}, {field: 1 for field in fields}
    )
    if not row:
        raise NotFoundException("调查来源不可用")
    return digest(row), row


async def verify_origin(actor: AnalysisScope, kind: str, ref: dict | None) -> tuple[dict, set[str]]:
    """从业务存储解析入口版本，不把模板注入变量作为来源。"""
    if kind == "manual":
        return {"kind": kind, "verified": True}, set()
    actual = ref["entity_type"] if kind == "entity" else kind
    version, _ = await read_source(actor, actual, ref["id"])
    source = {"kind": kind, "id": ref["id"], "version": version, "verified": True}
    if kind == "entity":
        source["entity_type"] = actual
    return source, {PERMISSIONS[actual]} if actual in PERMISSIONS else set()


def check_quote(ref: Citation, version: str, row: dict) -> str | None:
    """先定位业务字段，再按零基字符位置核实原文，禁止模糊匹配。

    Args:
        ref: 引用及摘录。
        version: 实际版本。
        row: 该版本下的来源数据。

    Returns:
        核验失败类型，匹配时返回空值。
    """
    if ref.version != version:
        return "changed"
    if ref.kind in CONTENT_TYPES:
        fields = ENTITY_FIELDS
    elif ref.kind == "wiki":
        fields = ("title", "source_note")
        if ref.section:
            pending = [row.get("content_tree") or {}]
            while pending:
                node = pending.pop()
                if node.get("section") == ref.section:
                    row, fields = node, ("title", "content")
                    break
                pending.extend(node.get("children") or [])
            else:
                return "locator"
    else:
        items = row.get("nodes" if ref.node_id else "edges", [])
        row = next((item for item in items if item.get("id") == (ref.node_id or ref.edge_id)), {})
        fields = ("label", "description")
    value = row.get(ref.field) if ref.field in fields else None
    if not isinstance(value, str):
        return "locator"
    if not value.startswith(ref.quote, ref.offset):
        return "mismatch"
    return None


async def verify_report(actor: AnalysisScope, payload: ReportPayload) -> tuple[list, set, list]:
    """按结论返回核验问题，并构造权限集合和来源反查索引。

    Args:
        actor: 当前获准的查看者。
        payload: 通过结构校验的正式报告。

    Returns:
        问题列表、读取权限集合、来源反查键。
    """
    issues = []
    permissions = set()
    sources = {}
    for item in payload.conclusions:
        for relation in ("evidence", "counterevidence"):
            for index, ref in enumerate(getattr(item, relation)):
                key = f"{ref.kind}:{ref.id}"
                permissions.add(PERMISSIONS[ref.kind])
                if key not in sources:
                    try:
                        sources[key] = await read_source(actor, ref.kind, ref.id)
                        if ref.kind == "evidence":
                            permissions.update(PERMISSIONS[kind] for kind in graph_source_types(sources[key][1]))
                    except ForbiddenException:
                        sources[key] = "restricted"
                    except NotFoundException:
                        sources[key] = "deleted"
                    except Exception:
                        sources[key] = "unavailable"
                source = sources[key]
                issue = source if isinstance(source, str) else check_quote(ref, *source)
                if issue:
                    issues.append({"conclusion_id": item.id, "relation": relation, "index": index,
                                   "code": issue, "message": ISSUES[issue]})
    return issues, permissions, sorted(sources)
