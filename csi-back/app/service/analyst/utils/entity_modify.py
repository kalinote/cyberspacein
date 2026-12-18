"""在审批前按业务白名单生成差异，审批后按原版本提交和读回。"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime

from elasticsearch.exceptions import BadRequestError, ConflictError, NotFoundError

from app.core.safe_mode import BLOCKED_MESSAGE, content_blocked
from app.db.elasticsearch import get_es
from app.schemas.constants import ENTITY_TYPE_INDEX_MAP
from app.service import safe_content
from app.service.nanobot.agent.tools.result import ToolResult

FIELDS = frozenset({
    "tags", "keywords", "entities.person", "entities.location", "entities.organization",
    "entities.company", "entities.region", "entities.network_user",
})
_UPDATE_SCRIPT = (
    "for (def key : params.deleted) {ctx._source.remove(key);} "
    "for (def entry : params.set.entrySet()) {ctx._source[entry.getKey()] = entry.getValue();}"
)


def apply_modifications_to_source(source: dict, modifications: list[dict]) -> dict:
    """在副本上计算精确的根字段替换和删除操作。

    Args:
        source: 读取的完整文档，仅复制准许变更的字段。
        modifications: 数组设置、追加、删除或移除指定元素。

    Returns:
        可安全交给固定脚本的参数以及可审核的逐项差异。
    """
    if not modifications or len(modifications) > 100:
        raise ValueError("一次需要提交 1 至 100 条修改")
    roots = set()
    working = {}
    diffs = []
    for item in modifications:
        field = item.get("field")
        if field not in FIELDS:
            raise ValueError("字段不在允许修改的分析字段清单内")
        root, _, leaf = field.partition(".")
        if root not in roots:
            roots.add(root)
            if root in source:
                working[root] = deepcopy(source[root])
        target = working.setdefault(root, {}) if leaf else working
        if not isinstance(target, dict):
            raise ValueError("原字段结构异常，禁止覆盖")
        key = leaf or root
        exists = key in target
        before = target.get(key)
        action = item.get("action")
        value = item.get("value")
        if action == "set" and "value" in item:
            if value is not None and not isinstance(value, list):
                raise ValueError("设置分析字段需要字符串数组或显式空值")
            target[key] = value
        elif action == "remove" and "value" not in item:
            if not exists:
                raise ValueError("待删除的字段不存在")
            del target[key]
        elif action in {"append", "remove"}:
            if not isinstance(value, str) or not value.strip():
                raise ValueError("数组操作需要非空字符串，删除整个字段请省略 value")
            current = [] if not exists and action == "append" else before
            if not isinstance(current, list):
                raise ValueError("该字段不是数组")
            if action == "append":
                target[key] = current if value in current else [*current, value]
            else:
                if value not in current:
                    raise ValueError("待移除的元素不存在")
                target[key] = [entry for entry in current if entry != value]
        else:
            raise ValueError("修改动作或参数无效")
        after = target.get(key)
        if after is not None and (
            len(after) > 500 or any(not isinstance(v, str) or not v.strip() or len(v) > 256 for v in after)
        ):
            raise ValueError("分析字段最多容纳 500 个长度不超过 256 的非空字符串")
        if field == "keywords" and source.get("nsfw") is not None:
            if ("NSFW" in (after or [])) != bool(source["nsfw"]):
                raise ValueError("关键词不得改变已有的安全标记")
        diffs.append({"field": field, "action": action, "before": before, "after": after,
                      "existed": exists, "deleted": key not in target})
    return {"set": working, "deleted": sorted(roots - working.keys()), "diff": diffs}


async def preview_entity(entity_type: str, entity_uuid: str, modifications: list[dict], reason: str) -> dict:
    """基于当前可见版本生成待审内容，不接受模型提供的旧值或版本。"""
    index = ENTITY_TYPE_INDEX_MAP.get(entity_type)
    if not index or not entity_uuid or not reason.strip():
        raise ValueError("实体类型、编号或修改理由无效")
    try:
        document = await get_es().get(index=index, id=entity_uuid)
    except NotFoundError as exc:
        raise ValueError("实体不存在") from exc
    source = document["_source"]
    if content_blocked(source):
        raise ValueError(BLOCKED_MESSAGE)
    preview = {
        "entity_type": entity_type, "entity_uuid": entity_uuid, "reason": reason,
        "seq_no": document["_seq_no"], "primary_term": document["_primary_term"],
        "modifications": modifications,
    }
    if any(change.get("field") == "safe_raw_content" for change in modifications):
        change = modifications[0]
        if (len(modifications) != 1 or entity_type not in {"article", "forum"}
                or change.get("action") != "set" or not isinstance(change.get("value"), str)
                or len(change["value"]) > 1_000_000):
            raise ValueError("安全正文只能单独设置，限文章和论坛")
        cleaned = safe_content.clean_safe_content(change["value"])
        if not cleaned or len(cleaned) > 1_000_000:
            raise ValueError("清洗后的正文为空或过长")
        current = await safe_content.read_safe_content(entity_type, entity_uuid, source)
        preview.update(
            safe_content_version=current["safe_content_version"],
            modifications=[{"field": "safe_raw_content", "action": "set", "value": cleaned}],
            diff=[{"field": "safe_raw_content", "action": "set",
                   "before": current["safe_raw_content"], "after": cleaned}],
        )
    else:
        patch = apply_modifications_to_source(source, modifications)
        preview["diff"] = patch["diff"]
    return preview


async def commit_entity(preview: dict, operator: str, operation_id: str) -> ToolResult:
    """按审批绑定的原始版本修改，读回后才确认成功。

    Args:
        preview: 已批准且未发生变化的服务端预览。
        operator: 实时校验过的发起人。
        operation_id: 幂等执行记录编号。

    Returns:
        明确的成功、版本冲突、失败或需人工核对的回执。
    """
    entity_type = preview["entity_type"]
    entity_id = preview["entity_uuid"]
    version = (preview["seq_no"], preview["primary_term"])
    conflict = ToolResult("conflict", message="实体版本已变化，请重新查看差异并审批", error_code="version_conflict")
    unknown = ToolResult("unknown", message="无法核实写入结果，请按操作编号核对", error_code="readback_failed")
    es = get_es()
    index = ENTITY_TYPE_INDEX_MAP[entity_type]
    if "safe_content_version" in preview:
        edit = safe_content.SafeContentEdit(
            content=preview["diff"][0]["after"], version=preview["safe_content_version"]
        )
        receipt = await safe_content.write_safe_content(
            entity_type, entity_id, edit, operator, operation_id=operation_id, source_version=version,
        )
        if receipt.code:
            return conflict if receipt.code == 240409 else ToolResult(
                "failed", message=receipt.message, error_code=str(receipt.code)
            )
        actual = await safe_content.read_safe_content(entity_type, entity_id, {})
        if actual != receipt.data or actual["safe_raw_content"] != edit.content:
            return unknown
        revision = actual["safe_content_version"]
    else:
        try:
            latest = await es.get(index=index, id=entity_id)
            if content_blocked(latest["_source"]) or (latest["_seq_no"], latest["_primary_term"]) != version:
                return conflict
            patch = apply_modifications_to_source(latest["_source"], preview["modifications"])
            if patch.pop("diff") != preview["diff"]:
                return conflict
            patch["set"]["update_at"] = datetime.now().isoformat(timespec="seconds")
            response = await es.update(
                index=index, id=entity_id, if_seq_no=version[0], if_primary_term=version[1],
                script={"lang": "painless", "source": _UPDATE_SCRIPT, "params": patch},
            )
        except (ConflictError, NotFoundError):
            return conflict
        except BadRequestError:
            return ToolResult("failed", message="索引拒绝该字段修改", error_code="invalid_patch")
        try:
            actual = await es.get(index=index, id=entity_id)
        except Exception:
            return unknown
        if ((actual["_seq_no"], actual["_primary_term"]) != (response["_seq_no"], response["_primary_term"])
                or any(key not in actual["_source"] or actual["_source"][key] != value
                       for key, value in patch["set"].items())
                or any(key in actual["_source"] for key in patch["deleted"])):
            return unknown
        revision = f'{actual["_seq_no"]}:{actual["_primary_term"]}'
    return ToolResult("success", f"修改已写入并核对，版本 {revision}", operation_id=operation_id, revision=revision)
