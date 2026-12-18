"""有副作用工具的持久化幂等执行仓储。"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from pymongo.errors import DuplicateKeyError

from app.models.agent.runtime import NanobotToolExecutionModel
from app.schemas.agent.runtime_state import (
    NanobotToolExecutionStatusEnum,
)
from app.service.analyst.runtime_store import AnalystRuntimeStore


class AnalystToolExecutionStore:
    """以 run_id/tool_call_id 唯一键阻止写工具被重复执行。"""

    @staticmethod
    async def existing(run_id: str, tool_call_id: str, operation_id: str, name: str, digest: str):
        """提前识别重放，避免已提交的操作再次生成新的预览或审批。"""
        doc = await NanobotToolExecutionModel.find_one({"_id": f"{run_id}:{tool_call_id}"})
        if not doc:
            doc = await NanobotToolExecutionModel.find_one({"operation_id": operation_id})
        if not doc:
            return None
        from app.service.nanobot.agent.tools.result import ToolResult

        if doc.tool_name != name or doc.arguments_hash != digest:
            return ToolResult("conflict", message="相同操作编号下的参数不匹配", error_code="hash_mismatch")
        if doc.status == NanobotToolExecutionStatusEnum.SUCCEEDED:
            return ToolResult("success", doc.result, operation_id=operation_id, revision=doc.revision)
        if doc.status == NanobotToolExecutionStatusEnum.FAILED:
            return ToolResult(doc.outcome or "failed", message=doc.error_message or "此前执行失败",
                              operation_id=operation_id, error_code="previous_failure")
        return ToolResult("unknown", message="写入结果未知或尚未确认，需要人工核对",
                          operation_id=operation_id, error_code="pending_reconciliation")

    @staticmethod
    async def claim(
        *,
        run_id: str,
        session_id: str,
        agent_id: str,
        tool_call_id: str,
        tool_name: str,
        arguments_hash: str,
        operation_id: str | None = None,
        lease_token: str,
    ) -> tuple[str, Any]:
        """领取工具调用，返回 execute、cached 或 blocked。"""
        execution_id = f"{run_id}:{tool_call_id}"
        now = datetime.now()
        if not await AnalystRuntimeStore.owns_active_lease(run_id, lease_token):
            return "blocked", "当前 Worker 已失去 Run 租约或任务正在停止"
        try:
            await NanobotToolExecutionModel(
                id=execution_id,
                run_id=run_id,
                session_id=session_id,
                agent_id=agent_id,
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                arguments_hash=arguments_hash,
                operation_id=operation_id,
                lease_token=lease_token,
                started_at=now,
                created_at=now,
                updated_at=now,
            ).insert()
            return "execute", None
        except DuplicateKeyError:
            existing = await NanobotToolExecutionModel.find_one({"_id": execution_id})
            if not existing and operation_id:
                existing = await NanobotToolExecutionModel.find_one({"operation_id": operation_id})

        if existing is None:
            return "blocked", "工具幂等记录冲突且无法读取"
        if existing.tool_name != tool_name or existing.arguments_hash != arguments_hash:
            return "conflict", "同一操作编号对应了不同的工具或参数"
        if existing.status == NanobotToolExecutionStatusEnum.SUCCEEDED:
            return "cached", existing.result
        if existing.status == NanobotToolExecutionStatusEnum.FAILED:
            return "blocked", existing.error_message or "该工具调用此前已经失败"
        if existing.status == NanobotToolExecutionStatusEnum.UNKNOWN:
            return "unknown", "该写工具在 Worker 中断前的执行结果未知，需要人工核对"

        if existing.lease_token != lease_token:
            await NanobotToolExecutionModel.get_motor_collection().update_one(
                {
                    "_id": existing.id,
                    "status": NanobotToolExecutionStatusEnum.CLAIMED.value,
                    "lease_token": existing.lease_token,
                },
                {
                    "$set": {
                        "status": NanobotToolExecutionStatusEnum.UNKNOWN.value,
                        "outcome": "unknown",
                        "error_message": "原 Worker 在工具执行完成前失去租约",
                        "finished_at": now,
                        "updated_at": now,
                    }
                },
            )
            return "unknown", "该写工具在原 Worker 中断前的执行结果未知，需要人工核对"
        return "unknown", "同一工具调用正在执行或尚未完成"

    @staticmethod
    async def succeed(
        *,
        run_id: str,
        tool_call_id: str,
        lease_token: str,
        result: Any,
        revision: int | str | None = None,
    ) -> bool:
        """仅由领取该调用的租约持有者提交成功结果。"""
        if not await AnalystRuntimeStore.owns_active_lease(run_id, lease_token):
            return False
        now = datetime.now()
        safe_result = json.loads(json.dumps(result, ensure_ascii=False, default=str))
        update = await NanobotToolExecutionModel.get_motor_collection().update_one(
            {
                "_id": f"{run_id}:{tool_call_id}",
                "status": NanobotToolExecutionStatusEnum.CLAIMED.value,
                "lease_token": lease_token,
            },
            {
                "$set": {
                    "status": NanobotToolExecutionStatusEnum.SUCCEEDED.value,
                    "result": safe_result,
                    "revision": revision,
                    "outcome": "success",
                    "finished_at": now,
                    "updated_at": now,
                }
            },
        )
        return update.modified_count == 1

    @staticmethod
    async def fail(
        *,
        run_id: str,
        tool_call_id: str,
        lease_token: str,
        error_message: str,
        outcome: str = "failed",
    ) -> bool:
        """仅由领取该调用的租约持有者提交失败结果。"""
        if not await AnalystRuntimeStore.owns_active_lease(run_id, lease_token):
            return False
        now = datetime.now()
        update = await NanobotToolExecutionModel.get_motor_collection().update_one(
            {
                "_id": f"{run_id}:{tool_call_id}",
                "status": NanobotToolExecutionStatusEnum.CLAIMED.value,
                "lease_token": lease_token,
            },
            {
                "$set": {
                    "status": "unknown" if outcome == "unknown" else "failed",
                    "outcome": outcome,
                    "error_message": error_message,
                    "finished_at": now,
                    "updated_at": now,
                }
            },
        )
        return update.modified_count == 1

    @staticmethod
    async def mark_unfinished_unknown(run_id: str, reason: str) -> int:
        """Run 中断时将未提交结果的写工具标为结果未知。"""
        now = datetime.now()
        update = await NanobotToolExecutionModel.get_motor_collection().update_many(
            {
                "run_id": run_id,
                "status": NanobotToolExecutionStatusEnum.CLAIMED.value,
            },
            {
                "$set": {
                    "status": NanobotToolExecutionStatusEnum.UNKNOWN.value,
                    "outcome": "unknown",
                    "error_message": reason,
                    "finished_at": now,
                    "updated_at": now,
                }
            },
        )
        return int(update.modified_count)


__all__ = ["AnalystToolExecutionStore"]
