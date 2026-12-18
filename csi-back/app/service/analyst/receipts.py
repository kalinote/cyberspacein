"""按业务系统已经保存的标识核对不确定写入，绝不重发业务请求。"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime

from loguru import logger

from app.db.mongodb import get_mongodb
from app.service.nanobot.agent.tools.result import ToolResult
from app.utils.id_lib import generate_id


async def saved_submission(session_id: str, run_id: str, operation_id: str) -> tuple[int, dict] | None:
    """只认本会话、本轮和同一工具调用已提交的结构化记录。"""
    key = generate_id(f"submission:{session_id}:{operation_id}")
    row = await get_mongodb().nanobot_sessions.find_one(
        {"_id": session_id, "task_submissions.id": key}, {"task_submissions": 1}
    )
    for index, item in enumerate((row or {}).get("task_submissions", [])):
        if item["id"] == key and item.get("run_id") == run_id:
            return index, item
    return None


async def _business_receipt(record: dict) -> tuple | None:
    """只接受目标存储能够独立证明的成功，值碰巧相同不能证明执行者。

    Args:
        record: 已领取或结果未知的工具执行记录。

    Returns:
        可恢复的工具输出和版本。没有足够证据时保留未知状态。
    """
    db = get_mongodb()
    operation = record.get("operation_id")
    name = record["tool_name"]
    if not operation or not operation.startswith(record["run_id"] + ":"):
        return None
    if name == "submit_task_result":
        if await saved_submission(record["session_id"], record["run_id"], operation):
            return "已核对并恢复本轮提交的机读结果。", None
        return None
    approval = await db.nanobot_approvals.find_one({
        "_id": hashlib.sha256(f"approval:{operation}".encode()).hexdigest(),
        "operation_id": operation, "run_id": record["run_id"], "session_id": record["session_id"],
        "source": f"tool:{name}", "arguments_hash": record["arguments_hash"], "status": "approved",
    })
    if not approval:
        return None
    preview = approval["payload"]
    if name == "modify_entity" and "safe_content_version" in preview:
        doc = await db.safe_content_edits.find_one({
            "_id": f'{preview["entity_type"]}:{preview["entity_uuid"]}', "operation_id": operation,
            "content": preview["diff"][0]["after"],
        }, {"version": 1})
        if doc:
            return f'已核对安全正文修改，版本 {doc["version"]}', doc["version"]
    if name in {"wiki_create", "wiki_edit"}:
        expected = 1 if name == "wiki_create" else preview["expected_revision"] + 1
        query = {"operation_id": operation, "revision": expected}
        if name == "wiki_edit":
            query["wiki_id"] = preview["wiki_id"]
        rev = await db.wiki_page_revisions.find_one(query, {"wiki_id": 1, "target_section": 1})
        if rev:
            detail = {"ok": True, "wikiId": rev["wiki_id"], "revision": expected}
            if preview.get("operation") == "add_section":
                detail["newSectionId"] = rev.get("target_section")
            if name == "wiki_create":
                detail["title"] = preview["title"]
            return json.dumps(detail, ensure_ascii=False), expected
    if name in {"evidence_save", "evidence_create", "evidence_delete"}:
        request = await db.evidence_agent_requests.find_one({
            "approval_request_id": approval["_id"], "run_id": record["run_id"],
            "operation_id": operation, "tool": name, "request_id": preview["request_id"],
        })
        if not request:
            return None
        expected = (preview.get("expected_revision") or 0) + 1
        result = request.get("result") or {}
        if request["status"] == "executing":
            deleted = name == "evidence_delete"
            query = {"last_operation_id": operation, "revision": expected, "deleted": deleted}
            if name != "evidence_create":
                query["_id"] = preview["chain_id"]
            chain = await db.evidence_chains.find_one(query, {"_id": 1})
            if not chain:
                return None
            result = {"ok": True, "chain_id": chain["_id"], "revision": expected, "deleted": deleted,
                      "request_id": request["request_id"], "id_map": request["id_map"], "reconciled": True}
            await db.evidence_agent_requests.update_one(
                {"_id": request["_id"], "status": "executing", "operation_id": operation},
                {"$set": {"status": "succeeded", "result": result, "completed_at": datetime.now()}},
            )
        if (result.get("ok") is True and result.get("revision") == expected and result.get("chain_id")
                and (name == "evidence_create" or result["chain_id"] == preview["chain_id"])):
            return json.dumps(result, ensure_ascii=False, default=str), expected
    return None


async def reconcile_execution(record: dict) -> ToolResult | None:
    """利用独立业务凭证补记执行结果，多个巡检者同时处理也只改变一次。

    Args:
        record: 需要复核的执行记录。

    Returns:
        已确认的成功回执。暂时无法核实时不得继续发起同一写操作。
    """
    try:
        if record["status"] == "succeeded":
            return ToolResult("success", record["result"], operation_id=record["operation_id"],
                              revision=record.get("revision"))
        if record["status"] not in {"claimed", "unknown"}:
            return None
        receipt = await _business_receipt(record)
        if not receipt:
            return None
        data, revision = receipt
        now = datetime.now()
        updated = await get_mongodb().nanobot_tool_executions.update_one(
            {"_id": record["_id"], "operation_id": record["operation_id"], "status": {"$in": ["claimed", "unknown"]}},
            {"$set": {"status": "succeeded", "result": data, "revision": revision, "error_message": None,
                      "outcome": "success", "finished_at": now, "updated_at": now, "reconciled_at": now}},
        )
        if updated.matched_count:
            return ToolResult("success", data, operation_id=record["operation_id"], revision=revision)
    except Exception:
        logger.warning("无法核对工具执行记录，保留原状态，编号 {}", record["_id"])
    return None
