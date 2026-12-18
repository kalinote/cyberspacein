"""分析引擎持久化 Run 的原子领取、租约与终态仓储。"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.core.config import settings
from app.core.safe_mode import safe_mode
from app.models.agent.runtime import NanobotRunModel, NanobotToolExecutionModel
from app.schemas.agent.runtime_state import (
    NanobotRunDesiredStateEnum,
    NanobotRunStatusEnum,
)


class AnalystRuntimeCapacityError(RuntimeError):
    """Agent 的持久化并行 Run 槽位已用尽。"""


class AnalystRuntimeStore:
    """以 MongoDB 为权威状态的分布式 Run 仓储。"""

    @staticmethod
    async def create_run(
        *,
        run_id: str,
        session_id: str,
        agent_id: str,
        workspace_id: str,
        generation: int,
        user_prompt: str,
        context: dict[str, Any] | None = None,
        auto_approve: bool = False,
        initiator_user_id: str | None = None,
        dispatch: dict | None = None,
    ) -> NanobotRunModel:
        """创建一个等待 Worker 领取的持久化 Run。"""
        now = datetime.now()
        dispatch = dispatch or {}
        max_parallel = settings.NANOBOT_AGENT_MAX_PARALLEL_SESSIONS
        slots: tuple[int | None, ...] = (
            tuple(range(max_parallel)) if max_parallel > 0 else (None,)
        )
        for parallel_slot in slots:
            doc = NanobotRunModel(
                id=run_id,
                session_id=session_id,
                agent_id=agent_id,
                workspace_id=workspace_id,
                generation=generation,
                protocol_version=2,
                source=dispatch.get("source", {}), task_id=dispatch.get("task_id"),
                knowledge_refs=dispatch.get("knowledge_refs", []), transfer=dispatch.get("transfer"),
                previous_run_id=dispatch.get("previous_run_id"), request_digest=dispatch.get("request_digest"),
                budget={"limits": dispatch.get("budget_limits", {})},
                checkpoint={"schema_version": 2, "run_id": run_id, "seq": 0, "phase": "start",
                            "responses": {}, "tools": {}},
                parallel_slot=parallel_slot,
                user_prompt=user_prompt,
                context=dict(context or {}),
                safe_mode=safe_mode.get(),
                auto_approve=auto_approve,
                approval_policy="auto_all" if auto_approve else dispatch.get("approval_policy", "manual"),
                initiator_user_id=initiator_user_id,
                max_attempts=max(1, settings.NANOBOT_RUNTIME_MAX_ATTEMPTS),
                queued_at=now,
                created_at=now,
                updated_at=now,
            )
            try:
                await doc.insert()
                return doc
            except DuplicateKeyError:
                if max_parallel <= 0:
                    raise
        raise AnalystRuntimeCapacityError(
            f"Agent 已达到持久化并行 Run 上限: {max_parallel}"
        )

    @staticmethod
    async def claim_next(worker_id: str) -> NanobotRunModel | None:
        """原子领取最早的 queued Run，并分配新的 fencing lease token。"""
        now = datetime.now()
        lease_token = str(uuid.uuid4())
        collection = NanobotRunModel.get_motor_collection()
        raw = await collection.find_one_and_update(
            {
                "active": True,
                "dispatch_ready": True,
                "status": NanobotRunStatusEnum.QUEUED.value,
                "desired_state": NanobotRunDesiredStateEnum.RUNNING.value,
                "$or": [
                    {"protocol_version": 2, "$expr": {"$lte": ["$failure_count", "$max_attempts"]}},
                    {"protocol_version": {"$in": [None, 1]}, "$expr": {"$lt": ["$attempt", "$max_attempts"]}},
                ],
            },
            {
                "$set": {
                    "status": NanobotRunStatusEnum.RUNNING.value,
                    "worker_id": worker_id,
                    "lease_token": lease_token,
                    "lease_expires_at": now
                    + timedelta(seconds=settings.NANOBOT_RUNTIME_LEASE_SECONDS),
                    "last_heartbeat_at": now,
                    "last_claimed_at": now,
                    "updated_at": now,
                },
                "$inc": {"attempt": 1},
            },
            sort=[("queued_at", 1)],
            return_document=ReturnDocument.AFTER,
        )
        if raw:
            # 每次重新入队单独累计等待，首个 started_at 只记录一次。
            queued = max(0, (now - (raw.get("queued_at") or now)).total_seconds())
            fields = {"queue_seconds": (raw.get("queue_seconds") or 0) + queued,
                      "started_at": raw.get("started_at") or now}
            changed = await collection.update_one(
                {"_id": raw["_id"], "active": True, "lease_token": lease_token}, {"$set": fields}
            )
            if not changed.matched_count:
                return None
            raw.update(fields)
        return NanobotRunModel.model_validate(raw) if raw else None

    @staticmethod
    async def activate_queued(run_id: str) -> bool:
        """会话状态和首批事件就绪后开放 Run 给 Worker 领取。"""
        result = await NanobotRunModel.get_motor_collection().update_one(
            {
                "_id": run_id,
                "active": True,
                "dispatch_ready": {"$ne": True},
                "status": NanobotRunStatusEnum.QUEUED.value,
            },
            {"$set": {"dispatch_ready": True, "updated_at": datetime.now()}},
        )
        return result.modified_count == 1

    @staticmethod
    async def renew_lease(run_id: str, worker_id: str, lease_token: str) -> bool:
        """仅允许当前租约持有者续租。"""
        now = datetime.now()
        result = await NanobotRunModel.get_motor_collection().update_one(
            {
                "_id": run_id,
                "active": True,
                "worker_id": worker_id,
                "lease_token": lease_token,
                "lease_expires_at": {"$gt": now},
                "status": {
                    "$in": [
                        NanobotRunStatusEnum.RUNNING.value,
                        NanobotRunStatusEnum.AWAITING_APPROVAL.value,
                    ]
                },
            },
            {
                "$set": {
                    "lease_expires_at": now
                    + timedelta(seconds=settings.NANOBOT_RUNTIME_LEASE_SECONDS),
                    "last_heartbeat_at": now,
                    "updated_at": now,
                }
            },
        )
        return result.matched_count == 1

    @staticmethod
    async def get(run_id: str) -> NanobotRunModel | None:
        """按 ID 读取 Run。"""
        return await NanobotRunModel.find_one({"_id": run_id})

    @staticmethod
    async def owns_active_lease(run_id: str, lease_token: str) -> bool:
        """验证 fencing token 仍持有可执行的有效租约。"""
        now = datetime.now()
        run = await NanobotRunModel.get_motor_collection().find_one(
            {
                "_id": run_id,
                "active": True,
                "desired_state": NanobotRunDesiredStateEnum.RUNNING.value,
                "lease_token": lease_token,
                "lease_expires_at": {"$gt": now},
                "status": {
                    "$in": [
                        NanobotRunStatusEnum.RUNNING.value,
                        NanobotRunStatusEnum.AWAITING_APPROVAL.value,
                    ]
                },
            }, {"_id": 1},
        )
        return run is not None

    @staticmethod
    async def get_active_for_session(
        agent_id: str,
        session_id: str,
    ) -> NanobotRunModel | None:
        """查询会话当前唯一的活动 Run。"""
        return await NanobotRunModel.find_one(
            {
                "agent_id": agent_id,
                "session_id": session_id,
                "active": True,
            }
        )

    @staticmethod
    async def request_state(
        run_id: str,
        desired_state: NanobotRunDesiredStateEnum,
        reason: str | None = None,
    ) -> bool:
        """持久化取消或暂停意图，供任意 Worker 观察。"""
        now = datetime.now()
        result = await NanobotRunModel.get_motor_collection().update_one(
            {"_id": run_id, "active": True},
            {
                "$set": {
                    "desired_state": desired_state.value,
                    "requested_reason": reason,
                    "updated_at": now,
                }
            },
        )
        return result.modified_count == 1

    @staticmethod
    async def request_session_stop(
        *,
        agent_id: str,
        session_id: str,
        desired_state: NanobotRunDesiredStateEnum,
        reason: str,
        expected_run_id: str | None = None,
    ) -> NanobotRunModel | None:
        """只影响所见代次，挂起或未领取的运行可直接取消。"""
        now = datetime.now()
        collection = NanobotRunModel.get_motor_collection()
        target = {"agent_id": agent_id, "session_id": session_id, "active": True}
        if expected_run_id:
            target["_id"] = expected_run_id
        change = {"desired_state": desired_state.value, "requested_reason": reason, "updated_at": now}
        if desired_state == NanobotRunDesiredStateEnum.PAUSED:
            target.update(protocol_version=2, status="running", desired_state="running")
            target["checkpoint.schema_version"] = 2
            target["checkpoint.phase"] = {"$nin": ["start", "final_response", "done"]}
        else:
            raw = await collection.find_one_and_update(
                {**target, "lease_token": None, "status": {"$in": ["queued", "awaiting_approval", "paused"]}},
                {"$set": {**change, "active": False, "status": "cancelled", "error_message": reason,
                          "finished_at": now, "pending_approval": None, "projection_pending": True}},
                return_document=ReturnDocument.AFTER,
            )
            if raw:
                return NanobotRunModel.model_validate(raw)
            target.update(status="running")
        raw = await collection.find_one_and_update(target, {"$set": change}, return_document=ReturnDocument.AFTER)
        return NanobotRunModel.model_validate(raw) if raw else None

    @staticmethod
    def elapsed_budget(run: NanobotRunModel, now: datetime) -> dict:
        """补计最近一次检查点到暂停或失租的时间，排除之前的审批与排队等待。"""
        if run.protocol_version != 2 or not run.last_claimed_at:
            return {}
        checkpoint = run.checkpoint.get("budget_at")
        start = max(run.last_claimed_at, checkpoint) if isinstance(checkpoint, datetime) else run.last_claimed_at
        seconds = max(0, (min(now, run.lease_expires_at or now) - start).total_seconds())
        fields = {"budget.used.seconds": run.budget.get("used", {}).get("seconds", 0) + seconds}
        if any(key.startswith("m") for key in run.budget.get("reserved", {})):
            fields["budget.billing_uncertain"] = True
        return fields

    @staticmethod
    async def suspend(run_id: str, lease: str, pending: dict | None = None) -> NanobotRunModel | None:
        """原子绑定待审批快照并释放执行租约，手动暂停也保留活动槽位。"""
        now = datetime.now()
        status = "awaiting_approval" if pending else "paused"
        current = await AnalystRuntimeStore.get(run_id)
        if not current or current.lease_token != lease:
            return None
        raw = await NanobotRunModel.get_motor_collection().find_one_and_update(
            {"_id": run_id, "active": True, "protocol_version": 2, "status": "running",
             "desired_state": "running" if pending else "paused", "checkpoint.schema_version": 2,
             "lease_token": lease, "lease_expires_at": {"$gt": now}},
            {"$set": {**AnalystRuntimeStore.elapsed_budget(current, now),
                      "status": status, "pending_approval": pending, "worker_id": None, "lease_token": None,
                      "lease_expires_at": None, "waiting_since": now, "updated_at": now, "dispatch_ready": False,
                      "checkpoint.approval_id": pending["approval_request_id"] if pending else None,
                      "projection_pending": True}},
            return_document=ReturnDocument.AFTER,
        )
        return NanobotRunModel.model_validate(raw) if raw else None

    @staticmethod
    async def resume(run: NanobotRunModel, approval_id: str | None = None) -> bool:
        """按状态、审批和代次提交同一 Run，恢复不计为故障。"""
        now = datetime.now()
        query = {"_id": run.id, "active": True, "protocol_version": 2, "generation": run.generation,
                 "lease_token": None, "desired_state": "running" if approval_id else "paused",
                 "status": "awaiting_approval" if approval_id else "paused"}
        if approval_id:
            query["pending_approval.approval_request_id"] = approval_id
        waited = max(0.0, (now - (run.waiting_since or now)).total_seconds())
        result = await NanobotRunModel.get_motor_collection().update_one(
            query, {"$set": {"status": "queued", "desired_state": "running", "dispatch_ready": True,
                             "resume_reason": "approval" if approval_id else "manual", "updated_at": now,
                             "pending_approval": None, "queued_at": now, "requested_reason": None,
                             "waiting_since": None, "projection_pending": False},
                    "$inc": {"resume_count": 1, "waiting_seconds": waited}},
        )
        return result.modified_count == 1

    @staticmethod
    async def abandon_queued(run_id: str, error_message: str) -> bool:
        """投递会话失败时关闭尚未领取的 Run。"""
        now = datetime.now()
        result = await NanobotRunModel.get_motor_collection().update_one(
            {
                "_id": run_id,
                "active": True,
                "status": NanobotRunStatusEnum.QUEUED.value,
            },
            {
                "$set": {
                    "active": False,
                    "status": NanobotRunStatusEnum.FAILED.value,
                    "error_message": error_message,
                    "finished_at": now,
                    "updated_at": now,
                }
            },
        )
        return result.modified_count == 1

    @staticmethod
    async def set_status(
        run_id: str,
        worker_id: str,
        lease_token: str,
        status: NanobotRunStatusEnum,
    ) -> bool:
        """当前租约持有者更新非终态状态。"""
        now = datetime.now()
        result = await NanobotRunModel.get_motor_collection().update_one(
            {
                "_id": run_id,
                "active": True,
                "worker_id": worker_id,
                "lease_token": lease_token,
                "lease_expires_at": {"$gt": now},
            },
            {"$set": {"status": status.value, "updated_at": now}},
        )
        return result.modified_count == 1

    @staticmethod
    async def finish(
        *,
        run_id: str,
        worker_id: str,
        lease_token: str,
        status: NanobotRunStatusEnum,
        current: NanobotRunModel | None = None,
        result: dict[str, Any] | None = None,
        error_message: str | None = None,
    ) -> bool:
        """使用 fencing token 原子提交 Run 终态，失租 Worker 无权覆盖结果。"""
        now = datetime.now()
        update = await NanobotRunModel.get_motor_collection().update_one(
            {
                "_id": run_id,
                "active": True,
                "desired_state": "cancelled" if status == NanobotRunStatusEnum.CANCELLED else "running",
                "worker_id": worker_id,
                "lease_token": lease_token,
                "lease_expires_at": {"$gt": now},
            },
            {
                "$set": {
                    **(AnalystRuntimeStore.elapsed_budget(current, now) if current else {}),
                    "active": False,
                    "status": status.value,
                    "worker_id": None,
                    "lease_token": None,
                    "projection_pending": True,
                    "pending_approval": None,
                    "result": result,
                    "error_message": error_message,
                    "finished_at": now,
                    "updated_at": now,
                    "lease_expires_at": None,
                }
            },
        )
        return update.modified_count == 1

    @staticmethod
    async def recovery_changes(doc: NanobotRunModel, *, shutdown: bool = False) -> dict:
        """按最后确认的检查点和业务回执决定失租后是否允许继续。

        Args:
            doc: 持有即将释放或已经过期的租约的运行。
            shutdown: 有序停机不消耗失败重试额度。

        Returns:
            供租约条件更新使用的状态字段，不在此处执行任何业务工具。
        """
        now = datetime.now()
        changes = dict(worker_id=None, lease_token=None, lease_expires_at=None, updated_at=now,
                       dispatch_ready=False, projection_pending=True)
        changes.update(AnalystRuntimeStore.elapsed_budget(doc, now))
        if doc.protocol_version == 2:
            from app.service.analyst.receipts import reconcile_execution

            async for record in NanobotToolExecutionModel.get_motor_collection().find(
                {"run_id": doc.id, "status": {"$in": ["claimed", "unknown"]}}
            ):
                await reconcile_execution(record)
        uncertain = await NanobotToolExecutionModel.get_motor_collection().find_one(
            {"run_id": doc.id, "status": {"$in": ["claimed", "unknown"]}}, {"_id": 1}
        )
        if uncertain:
            message = "存在未确认的业务写入，已停止自动重试，请核对执行记录"
            changes.update(active=False, status="interrupted", finished_at=now, error_message=message,
                           result={"result_version": 2, "success": False, "task_outcome": "needs_review",
                                   "failure_reason": message})
        elif doc.desired_state == NanobotRunDesiredStateEnum.CANCELLED:
            changes.update(active=False, status="cancelled", finished_at=now, error_message=doc.requested_reason)
        elif doc.protocol_version == 2 and doc.checkpoint.get("schema_version") == 2:
            if doc.desired_state == NanobotRunDesiredStateEnum.PAUSED:
                return {**changes, "status": "paused", "waiting_since": now}
            safe = doc.checkpoint.get("phase") in {
                "model_returned", "awaiting_tools", "executing_tool", "tools_completed", "final_response"
            }
            attempts = doc.failure_count + (0 if shutdown else 1)
            if shutdown or (safe and attempts <= doc.max_attempts) or attempts < doc.max_attempts:
                return {**changes, "status": "queued", "dispatch_ready": True, "projection_pending": False,
                        "resume_reason": "shutdown" if shutdown else "recovery", "resume_count": doc.resume_count + 1,
                        "failure_count": attempts, "queued_at": now}
        if "status" not in changes:
            changes.update(active=False, status="interrupted", finished_at=now,
                           error_message="Worker 心跳租约已过期，运行已中断")
            if doc.protocol_version == 2:
                changes["result"] = {"result_version": 2, "success": False, "task_outcome": "incomplete",
                                     "failure_reason": changes["error_message"]}
        return changes

    @staticmethod
    async def expire_stale() -> list[NanobotRunModel]:
        """收敛租约过期的执行中 Run，避免数据库长期残留幽灵任务。"""
        now = datetime.now()
        docs = await NanobotRunModel.find(
            {
                "active": True,
                "status": {
                    "$in": [
                        NanobotRunStatusEnum.RUNNING.value,
                        NanobotRunStatusEnum.AWAITING_APPROVAL.value,
                    ]
                },
                "lease_expires_at": {"$type": "date", "$lte": now},
            }
        ).limit(100).to_list()
        expired: list[NanobotRunModel] = []
        collection = NanobotRunModel.get_motor_collection()
        for doc in docs:
            fence = {"_id": doc.id, "active": True, "lease_token": doc.lease_token,
                     "desired_state": doc.desired_state.value, "lease_expires_at": {"$lte": now}}
            changes = await AnalystRuntimeStore.recovery_changes(doc)
            result = await collection.find_one_and_update(
                fence, {"$set": changes}, return_document=ReturnDocument.AFTER
            )
            if result and not result["active"]:
                expired.append(NanobotRunModel.model_validate(result))
        return expired

    @staticmethod
    async def expire_unready() -> list[NanobotRunModel]:
        """收敛 API 投递过程中崩溃而从未开放领取的 Run。"""
        now = datetime.now()
        deadline = now - timedelta(seconds=settings.NANOBOT_RUNTIME_LEASE_SECONDS)
        docs = await NanobotRunModel.find(
            {
                "active": True,
                "dispatch_ready": {"$ne": True},
                "status": NanobotRunStatusEnum.QUEUED.value,
                "queued_at": {"$lte": deadline},
            }
        ).limit(100).to_list()
        expired: list[NanobotRunModel] = []
        collection = NanobotRunModel.get_motor_collection()
        for doc in docs:
            result = await collection.update_one(
                {
                    "_id": doc.id,
                    "active": True,
                    "dispatch_ready": {"$ne": True},
                    "status": NanobotRunStatusEnum.QUEUED.value,
                },
                {
                    "$set": {
                        "active": False,
                        "status": NanobotRunStatusEnum.INTERRUPTED.value,
                        "error_message": "API 投递未完成，运行未进入可领取状态",
                        "projection_pending": True,
                        "finished_at": now,
                        "updated_at": now,
                    }
                },
            )
            if result.modified_count == 1:
                doc.active = False
                doc.status = NanobotRunStatusEnum.INTERRUPTED
                doc.error_message = "API 投递未完成，运行未进入可领取状态"
                doc.finished_at = now
                expired.append(doc)
        return expired


__all__ = ["AnalystRuntimeCapacityError", "AnalystRuntimeStore"]
