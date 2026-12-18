"""可水平扩容的分析 Run Worker。"""

from __future__ import annotations

import asyncio
import os
import socket
import uuid
from contextlib import suppress

from app.core.safe_mode import safe_mode
from app.db.mongodb import get_mongodb
from app.service.analyst.execution import RunSuspended
from app.service.analyst.hitl import HitlService
from app.service.analyst.journal import RunJournal
from app.service.analyst.access import authorize_run, AUTO
from datetime import datetime, timedelta

from loguru import logger

from app.core.config import settings
from app.models.agent.nanobot import (
    NanobotAgentModel,
    NanobotSessionModel,
    NanobotWorkspaceModel,
)
from app.models.agent.runtime import NanobotRunModel
from app.schemas.agent.runtime_state import (
    NanobotRunDesiredStateEnum,
    NanobotRunStatusEnum,
)
from app.schemas.constants import NanobotSessionStatusEnum
from app.schemas.agent.result import RunAnalysisResultPayloadSchema
from app.service.analyst.approval_store import AnalystApprovalStore
from app.service.analyst.execution import AnalysisExecutionError, public_failure
from app.service.analyst.runtime_store import AnalystRuntimeStore
from app.service.analyst.service import AnalystRunOutcome, AnalystService
from app.service.analyst.tool_execution_store import AnalystToolExecutionStore

logger = logger.bind(name=__name__)


class AnalystRuntimeWorker:
    """从 MongoDB 原子领取 Run，并以租约和 fencing token 保护执行结果。"""

    def __init__(self) -> None:
        suffix = uuid.uuid4().hex[:10]
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}:{suffix}"
        self._poll_task: asyncio.Task | None = None
        self._maintenance: asyncio.Task | None = None
        self._executions: dict[str, asyncio.Task] = {}
        self._stopping = False
        self.last_poll = 0.0

    async def start(self) -> None:
        """启动领取循环，并先收敛上次崩溃遗留的过期租约。"""
        if self._poll_task is not None:
            return
        self._stopping = False
        await self._reap_expired_runs()
        self._poll_task = asyncio.create_task(
            self._poll_loop(),
            name=f"analyst-runtime-worker:{self.worker_id}",
        )
        logger.info("分析 Runtime Worker 已启动: worker_id={}", self.worker_id)

    async def stop(self) -> None:
        """停止领取新 Run，并有界取消本实例持有的执行。"""
        self._stopping = True
        if self._poll_task is not None:
            self._poll_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._poll_task
            self._poll_task = None

        if self._maintenance is not None:
            self._maintenance.cancel()
            with suppress(asyncio.CancelledError):
                await self._maintenance
            self._maintenance = None

        executions = list(self._executions.values())
        if executions:
            await asyncio.wait(executions, timeout=settings.NANOBOT_SHUTDOWN_TIMEOUT_S)
        for task in executions:
            if not task.done():
                task.cancel()
        if executions:
            await asyncio.gather(*executions, return_exceptions=True)
        self._executions.clear()
        if get_mongodb() is not None:
            await get_mongodb().analysis_workers.delete_one({"_id": self.worker_id})
        logger.info("分析 Runtime Worker 已停止: worker_id={}", self.worker_id)

    @staticmethod
    async def _maintain_reports() -> None:
        """将附件清理和来源巡检与领取心跳隔离，单实例同一时间只运行一批。"""
        from app.service.analyst.artifacts import expire_artifacts
        from app.service.analyst.reports import recheck_reports

        for operation in (expire_artifacts, recheck_reports):
            try:
                await operation()
            except Exception:
                logger.warning("分析维护任务 {} 失败，下次扫描时重试", operation.__name__)

    async def _poll_loop(self) -> None:
        capacity = max(1, settings.NANOBOT_RUNTIME_WORKER_CONCURRENCY)
        last_reap_at = 0.0
        loop = asyncio.get_running_loop()
        while True:
            poll_seconds = max(0.1, settings.NANOBOT_RUNTIME_POLL_SECONDS)
            try:
                self._executions = {
                    run_id: task
                    for run_id, task in self._executions.items()
                    if not task.done()
                }
                now = loop.time()
                if now - last_reap_at >= max(
                    1.0,
                    settings.NANOBOT_RUNTIME_HEARTBEAT_SECONDS,
                ):
                    from app.service.studio_metrics import sample_process
                    await sample_process(self.worker_id)
                    await get_mongodb().analysis_workers.update_one(
                        {"_id": self.worker_id},
                        {"$set": {"heartbeat": datetime.now(), "capacity": capacity,
                                  "busy": len(self._executions), "protocol_version": 2}},
                        upsert=True,
                    )
                    await self._reap_expired_runs()
                    if self._maintenance is None or self._maintenance.done():
                        self._maintenance = asyncio.create_task(self._maintain_reports(), name="分析附件与报告维护")
                    last_reap_at = now

                claimed = False
                while len(self._executions) < capacity and not self._stopping:
                    run = await AnalystRuntimeStore.claim_next(self.worker_id)
                    if run is None:
                        break
                    claimed = True
                    task = asyncio.create_task(
                        self._execute_run(run),
                        name=f"analyst-persistent-run:{run.id}",
                    )
                    task.add_done_callback(self._log_execution_result)
                    self._executions[run.id] = task
                self.last_poll = loop.time()
                if not claimed:
                    await asyncio.sleep(poll_seconds)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "分析 Runtime Worker 领取循环异常，将继续重试: worker_id={}",
                    self.worker_id,
                )
                await asyncio.sleep(poll_seconds)

    def _log_execution_result(self, task: asyncio.Task) -> None:
        """记录未被执行主流程消化的 Run 任务异常。"""
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.error("持久化 Run 任务异常退出: {}", error)

    async def _execute_run(self, run: NanobotRunModel) -> None:
        lease_token = str(run.lease_token or "")
        if not lease_token:
            logger.error("已领取 Run 缺少 lease_token: run_id={}", run.id)
            return

        outcome: AnalystRunOutcome
        lost_lease = False
        analysis_task: asyncio.Task | None = None
        monitor_task: asyncio.Task | None = None
        bot = None
        try:
            if not await AnalystRuntimeStore.renew_lease(
                run.id,
                self.worker_id,
                lease_token,
            ):
                logger.warning("Run 执行前已失去租约: run_id={}", run.id)
                return
            session = await NanobotSessionModel.find_one(
                {
                    "_id": run.session_id,
                    "agent_id": run.agent_id,
                    "active_run_id": run.id,
                }
            )
            agent = await NanobotAgentModel.find_one({"_id": run.agent_id})
            workspace = await NanobotWorkspaceModel.find_one({"_id": run.workspace_id})
            if session is None:
                raise AnalysisExecutionError("Run 对应会话不存在或已被新一轮运行替代")
            if agent is None:
                raise AnalysisExecutionError(f"Run 对应 Agent 不存在: {run.agent_id}")
            if workspace is None or workspace.id != agent.workspace_id:
                raise AnalysisExecutionError(f"Run 对应工作区不存在: {run.workspace_id}")

            if run.task_id:
                from app.service.analyst.investigation import project_task

                await project_task(run.model_dump(mode="python", by_alias=True))
            token = safe_mode.set(run.safe_mode is not False)
            try:
                actor = await authorize_run(run.initiator_user_id, run.session_id, run.workspace_id)
                run.auto_approve = run.auto_approve and actor.allows(AUTO)
            finally:
                safe_mode.reset(token)

            bound = await NanobotSessionModel.get_motor_collection().update_one(
                {
                    "_id": run.session_id,
                    "agent_id": run.agent_id,
                    "active_run_id": run.id,
                    "projection_seq": {"$not": {"$gt": run.resume_count}},
                },
                {
                    "$set": {
                        "active_run_lease_token": lease_token,
                        "status": "running",
                        "projection_seq": run.resume_count,
                        "pending_approval": None,
                        "updated_at": datetime.now(),
                    }
                },
            )
            if bound.matched_count != 1:
                raise AnalysisExecutionError("绑定 Run fencing token 时会话状态已变化")
            AnalystService._owned_run_leases[run.id] = lease_token
            await AnalystService.broadcast_sse(run.agent_id, "status", {
                "agent_id": run.agent_id, "session_id": run.session_id, "run_id": run.id,
                "status": "running", "resume_count": run.resume_count,
            })

            bot = await AnalystService._assemble_bot(agent, workspace, run=run, actor=actor)
            if run.protocol_version == 2:
                runner = bot.loop.runner
                runner.journal = RunJournal(run, workspace, runner.tool_executor)
                runner.provider.before_retry = runner.journal.retry_model
            if not await AnalystRuntimeStore.renew_lease(
                run.id,
                self.worker_id,
                lease_token,
            ):
                lost_lease = True
                logger.warning("Run 装配完成后已失去租约: run_id={}", run.id)
                return
            async with AnalystService._bots_lock:
                AnalystService._bots[run.session_id] = bot

            analysis_task = asyncio.create_task(
                AnalystService.run_analysis(
                    agent_id=run.agent_id,
                    session_id=run.session_id,
                    bot=bot,
                    user_prompt=run.user_prompt,
                    context=dict(run.context or {}),
                    auto_approve=run.auto_approve,
                    run_id=run.id,
                    worker_id=self.worker_id,
                    lease_token=lease_token,
                    initiator_user_id=run.initiator_user_id,
                    run_safe_mode=run.safe_mode is not False,
                    persist_result=False,
                    raise_cancelled=False,
                ),
                name=f"analyst-run:{run.agent_id}:{run.session_id}",
            )
            async with AnalystService._task_lock:
                AnalystService._running_tasks[run.session_id] = analysis_task
            monitor_task = asyncio.create_task(
                self._monitor_lease(run, lease_token, analysis_task, bot),
                name=f"analyst-run-lease:{run.id}",
            )
            outcome = await analysis_task
            lost_lease = bool(await monitor_task)
        except RunSuspended as suspended:
            waiting = await AnalystRuntimeStore.suspend(run.id, lease_token, suspended.pending)
            if waiting:
                await HitlService.project_waiting(waiting)
                return
            outcome = AnalystRunOutcome(NanobotSessionStatusEnum.FAILED, None, "审批挂起时运行已失效")
        except asyncio.CancelledError:
            if analysis_task is not None and not analysis_task.done():
                AnalystService._cancel_reasons[run.session_id] = "shutdown"
                analysis_task.cancel()
                await asyncio.gather(analysis_task, return_exceptions=True)
            outcome = AnalystRunOutcome(
                status=NanobotSessionStatusEnum.FAILED,
                result=None,
                error_message="Worker 正在关闭，运行已中断",
            )
        except Exception as exc:
            logger.error("执行持久化运行失败，运行编号 {}，异常类型 {}", run.id, type(exc).__name__)
            outcome = AnalystRunOutcome(
                status=NanobotSessionStatusEnum.FAILED,
                result=None,
                error_message=public_failure(exc),
            )
        finally:
            AnalystService._owned_run_leases.pop(run.id, None)
            if monitor_task is not None:
                if not monitor_task.done():
                    monitor_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await monitor_task
                elif not monitor_task.cancelled():
                    try:
                        lost_lease = lost_lease or bool(monitor_task.result())
                    except Exception:
                        logger.exception(
                            "读取 Run 租约监视结果失败: run_id={}",
                            run.id,
                        )
                        lost_lease = True
            if analysis_task is None and bot is not None:
                with suppress(Exception):
                    await bot.close()

        if lost_lease:
            logger.warning("Worker 已失去租约，放弃提交结果: run_id={}", run.id)
            return

        current = await AnalystRuntimeStore.get(run.id)
        if (
            current is None
            or not current.active
            or current.worker_id != self.worker_id
            or current.lease_token != lease_token
        ):
            logger.warning("Run 已被其他状态收敛，放弃提交结果: run_id={}", run.id)
            return

        run_status = self._run_status_for_outcome(outcome.status)
        uncertain = current.protocol_version == 2 and await get_mongodb().nanobot_tool_executions.find_one(
            {"run_id": current.id, "status": {"$in": ["claimed", "unknown"]}}, {"_id": 1}
        )
        if uncertain:
            changes = await AnalystRuntimeStore.recovery_changes(current)
            if changes.get("status") == "interrupted":
                updated = await get_mongodb().nanobot_runs.update_one(
                    {"_id": current.id, "active": True, "lease_token": lease_token,
                     "lease_expires_at": {"$gt": datetime.now()}}, {"$set": changes},
                )
                if updated.matched_count:
                    await AnalystToolExecutionStore.mark_unfinished_unknown(current.id, changes["error_message"])
                    await AnalystApprovalStore.cancel_pending_for_run(current.id, changes["error_message"])
                    await AnalystService.finalize_persistent_run(
                        run_id=current.id, agent_id=current.agent_id, session_id=current.session_id,
                        outcome=AnalystRunOutcome(NanobotSessionStatusEnum.FAILED, changes["result"],
                                                  changes["error_message"]),
                    )
                return
        if self._stopping and current.protocol_version == 2 and outcome.status != NanobotSessionStatusEnum.COMPLETED:
            changes = await AnalystRuntimeStore.recovery_changes(current, shutdown=True)
            await get_mongodb().nanobot_runs.update_one(
                {"_id": current.id, "active": True, "lease_token": lease_token,
                 "desired_state": current.desired_state.value}, {"$set": changes},
            )
            return
        elif current.desired_state == NanobotRunDesiredStateEnum.CANCELLED:
            run_status = NanobotRunStatusEnum.CANCELLED
            outcome = AnalystRunOutcome(
                status=NanobotSessionStatusEnum.CANCELLED,
                result=None,
                error_message=current.requested_reason or "任务被取消",
            )
        elif current.desired_state == NanobotRunDesiredStateEnum.PAUSED:
            paused = await AnalystRuntimeStore.suspend(run.id, lease_token)
            if paused:
                await HitlService.project_waiting(paused)
                return
            run_status = NanobotRunStatusEnum.PAUSED
            outcome = AnalystRunOutcome(
                status=NanobotSessionStatusEnum.PAUSED,
                result=None,
                error_message=current.requested_reason or "任务已暂停",
            )

        if current.protocol_version == 2 and run_status == NanobotRunStatusEnum.FAILED and not outcome.result:
            result = RunAnalysisResultPayloadSchema(
                success=False, task_outcome="failed", failure_reason=outcome.error_message,
            ).model_dump()
            outcome = AnalystRunOutcome(outcome.status, result, outcome.error_message)
        committed = await AnalystRuntimeStore.finish(
            current=current,
            run_id=run.id,
            worker_id=self.worker_id,
            lease_token=lease_token,
            status=run_status,
            result=outcome.result,
            error_message=outcome.error_message,
        )
        if not committed:
            logger.warning("Run 终态提交被 fencing 拒绝: run_id={}", run.id)
            return
        current.status = run_status
        current.result = outcome.result
        current.error_message = outcome.error_message
        await AnalystToolExecutionStore.mark_unfinished_unknown(
            run.id,
            outcome.error_message or "运行已结束，但工具未提交结果",
        )
        await AnalystApprovalStore.cancel_pending_for_run(
            run.id,
            outcome.error_message or "运行已结束",
        )
        await AnalystService.finalize_persistent_run(
            run_id=run.id,
            agent_id=run.agent_id,
            session_id=run.session_id,
            outcome=outcome,
        )

    async def _monitor_lease(
        self,
        run: NanobotRunModel,
        lease_token: str,
        analysis_task: asyncio.Task,
        bot,
    ) -> bool:
        """续租并观察取消意图；返回 True 表示租约已经丢失。"""
        heartbeat_seconds = max(1.0, settings.NANOBOT_RUNTIME_HEARTBEAT_SECONDS)
        poll_seconds = min(1.0, max(0.2, settings.NANOBOT_RUNTIME_POLL_SECONDS))
        loop = asyncio.get_running_loop()
        next_heartbeat = loop.time() + heartbeat_seconds
        while not analysis_task.done():
            await asyncio.sleep(poll_seconds)
            try:
                current = await AnalystRuntimeStore.get(run.id)
                if (
                    current is None
                    or not current.active
                    or current.worker_id != self.worker_id
                    or current.lease_token != lease_token
                    or current.lease_expires_at is None
                    or current.lease_expires_at <= datetime.now()
                ):
                    AnalystService._owned_run_leases.pop(run.id, None)
                    AnalystService._cancel_reasons[run.session_id] = "lost lease"
                    analysis_task.cancel()
                    return True
                if current.desired_state != NanobotRunDesiredStateEnum.RUNNING:
                    AnalystService._owned_run_leases.pop(run.id, None)
                    reason = current.requested_reason or current.desired_state.value
                    AnalystService._cancel_reasons[run.session_id] = (
                        "pause"
                        if current.desired_state == NanobotRunDesiredStateEnum.PAUSED
                        else reason
                    )
                    analysis_task.cancel()
                    return False
                if loop.time() >= next_heartbeat:
                    renewed = await AnalystRuntimeStore.renew_lease(
                        run.id,
                        self.worker_id,
                        lease_token,
                    )
                    if not renewed:
                        AnalystService._owned_run_leases.pop(run.id, None)
                        AnalystService._cancel_reasons[run.session_id] = "lost lease"
                        analysis_task.cancel()
                        return True
                    next_heartbeat = loop.time() + heartbeat_seconds
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "Run 租约检查异常，停止执行以避免失租后继续产生副作用: run_id={}",
                    run.id,
                )
                AnalystService._owned_run_leases.pop(run.id, None)
                AnalystService._cancel_reasons[run.session_id] = "lost lease"
                analysis_task.cancel()
                return True
        return False

    async def _reap_expired_runs(self) -> None:
        """将崩溃 Worker 遗留的过期 Run 收敛为可解释终态。"""
        expired = await AnalystRuntimeStore.expire_stale()
        expired.extend(await AnalystRuntimeStore.expire_unready())
        for run in expired:
            await AnalystToolExecutionStore.mark_unfinished_unknown(
                run.id,
                run.error_message or "Worker 租约过期",
            )
            await AnalystApprovalStore.cancel_pending_for_run(
                run.id,
                run.error_message or "Worker 租约过期",
            )
            await AnalystService.finalize_persistent_run(
                run_id=run.id,
                agent_id=run.agent_id,
                session_id=run.session_id,
                outcome=AnalystRunOutcome(
                    status=NanobotSessionStatusEnum.FAILED,
                    result=run.result,
                    error_message=run.error_message,
                ),
            )
        if expired:
            logger.warning("已收敛 {} 个租约过期的分析 Run", len(expired))
        await self._reconcile_terminal_sessions()

    async def _reconcile_terminal_sessions(self) -> None:
        """修复 Run 已终态但 Worker 未完成会话写回的跨文档中断窗口。"""
        from app.service.analyst.events import drain_event

        db = get_mongodb()
        async for state in db.nanobot_agent_sse_event_state.find({
            "pending.created_at": {"$lt": datetime.now() - timedelta(seconds=3)}
        }).limit(50):
            await drain_event(state)
        async for approval in db.nanobot_approvals.find({"resume_pending": True}).sort("updated_at", 1).limit(50):
            run = await AnalystRuntimeStore.get(approval["run_id"])
            if (run and run.active and run.status.value == "awaiting_approval"
                    and (run.pending_approval or {}).get("approval_request_id") == approval["_id"]):
                await HitlService.requeue(run, await AnalystApprovalStore.get(approval["_id"]))
            else:
                await db.nanobot_approvals.update_one({"_id": approval["_id"]}, {"$set": {"resume_pending": False}})
        async for row in db.nanobot_approvals.find(
            {"notification_pending": True}, {"_id": 1}
        ).sort("updated_at", 1).limit(50):
            await HitlService.publish_resolution(await AnalystApprovalStore.get(row["_id"]))
        async for raw in db.nanobot_runs.find({"projection_pending": True}).sort("updated_at", 1).limit(50):
            run = NanobotRunModel.model_validate(raw)
            if run.active:
                if run.status.value in {"awaiting_approval", "paused"}:
                    await HitlService.project_waiting(run)
                continue
            await AnalystToolExecutionStore.mark_unfinished_unknown(run.id, "运行已结束，待人工确认")
            await AnalystApprovalStore.cancel_pending_for_run(run.id, "运行已结束")
            status = {
                NanobotRunStatusEnum.COMPLETED: NanobotSessionStatusEnum.COMPLETED,
                NanobotRunStatusEnum.CANCELLED: NanobotSessionStatusEnum.CANCELLED,
                NanobotRunStatusEnum.PAUSED: NanobotSessionStatusEnum.PAUSED,
            }.get(run.status, NanobotSessionStatusEnum.FAILED)
            await AnalystService.finalize_persistent_run(
                run_id=run.id, agent_id=run.agent_id, session_id=run.session_id,
                outcome=AnalystRunOutcome(status=status, result=run.result, error_message=run.error_message),
            )
        deadline = datetime.now() - timedelta(seconds=settings.NANOBOT_RUNTIME_LEASE_SECONDS)
        async for session in db.nanobot_sessions.aggregate([
            {"$match": {"active_run_id": {"$type": "string"}, "updated_at": {"$lt": deadline}}},
            {"$project": {"agent_id": 1, "active_run_id": 1}},
            {"$lookup": {"from": "nanobot_runs", "localField": "active_run_id", "foreignField": "_id", "as": "run"}},
            {"$match": {"run.active": {"$ne": True}}}, {"$limit": 50},
        ]):
            if session["run"]:
                await db.nanobot_runs.update_one(
                    {"_id": session["active_run_id"], "active": False}, {"$set": {"projection_pending": True}}
                )
            else:
                await AnalystService.finalize_persistent_run(
                    run_id=session["active_run_id"], agent_id=session["agent_id"], session_id=session["_id"],
                    outcome=AnalystRunOutcome(NanobotSessionStatusEnum.FAILED, None, "会话引用的运行不存在"),
                )

    @staticmethod
    def _run_status_for_outcome(
        session_status: NanobotSessionStatusEnum,
    ) -> NanobotRunStatusEnum:
        """将会话终态映射为持久化 Run 终态。"""
        return {
            NanobotSessionStatusEnum.COMPLETED: NanobotRunStatusEnum.COMPLETED,
            NanobotSessionStatusEnum.CANCELLED: NanobotRunStatusEnum.CANCELLED,
            NanobotSessionStatusEnum.PAUSED: NanobotRunStatusEnum.PAUSED,
        }.get(session_status, NanobotRunStatusEnum.FAILED)


__all__ = ["AnalystRuntimeWorker"]
