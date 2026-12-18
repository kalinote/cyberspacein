"""持久化审批。决策、可执行性校验及写入权在不同时间点处理。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pymongo.errors import DuplicateKeyError

from app.db.mongodb import get_mongodb
from app.models.agent.nanobot import NanobotSessionModel
from app.schemas.agent.hitl import validate_source
from app.schemas.agent.nanobot_agent import AgentServiceError
from app.service.analyst import context
from app.service.analyst.access import AUTO, authorize_tool, can_read_material, live_actor, scope, session_filter
from app.service.analyst.approval_store import AnalystApprovalStore
from app.service.analyst.execution import ReceiptReady, RunSuspended, current_invocation
from app.service.analyst.runtime_store import AnalystRuntimeStore
from app.service.nanobot.agent.tools.result import ToolResult
from app.utils import status_codes


@dataclass
class HitlOutcome:
    approved: list[dict[str, Any]]
    rejections: list[str]
    resolution: str
    approval_request_id: str
    raw: dict[str, Any]


def parse_approval_decisions(
    decisions: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    approved: list[dict[str, Any]] = []
    rejections: list[str] = []
    for item in decisions or []:
        action = str(item.get("action") or "").lower()
        if not action:
            action = "approve" if item.get("approved") else "reject"
        if action in {"approve", "approved", "yes"}:
            approved.append(item)
        else:
            rejections.append(str(item.get("reason") or ""))
    return approved, rejections


def approval_resolution_label(
    approved: list[dict[str, Any]], rejections: list[str]
) -> str:
    if rejections and approved:
        return "mixed"
    if rejections:
        return "rejected"
    if approved:
        return "approved"
    return "rejected"


class HitlService:
    """以 Run 上的待审快照为准，允许跨 API、Worker 进程恢复。"""

    @staticmethod
    async def ensure_approval(run, pending: dict):
        """挂起成功后幂等补齐审批文档，重试不会创建新的审批对象。"""
        key = pending["approval_request_id"]
        doc = await AnalystApprovalStore.get(key)
        if doc is None:
            try:
                doc = await AnalystApprovalStore.create(
                    approval_request_id=key, run_id=run.id, session_id=run.session_id, agent_id=run.agent_id,
                    source=pending["source"], payload=pending["payload"], binding=pending["binding"],
                )
            except DuplicateKeyError:
                doc = await AnalystApprovalStore.get(key)
        if not doc or doc.run_id != run.id or doc.generation != run.generation:
            raise RuntimeError("审批与当前运行不匹配")
        return doc

    @classmethod
    async def project_waiting(cls, run) -> None:
        """恢复挂起提交与审批文档、会话投影之间的中断窗口。"""
        from app.service.analyst.service import AnalystService

        pending = run.pending_approval
        if pending:
            approval = await cls.ensure_approval(run, pending)
            if approval.status.value != "pending":
                if approval.status.value != "cancelled":
                    await cls.requeue(run, approval)
                return
        public = {k: v for k, v in pending.items() if k != "binding"} if pending else None
        db = get_mongodb()
        if not await db.nanobot_runs.find_one(
            {"_id": run.id, "active": True, "status": run.status.value, "resume_count": run.resume_count},
            {"_id": 1},
        ):
            if pending:
                current = await AnalystRuntimeStore.get(run.id)
                if not current or not current.active:
                    await AnalystApprovalStore.cancel_pending_for_run(run.id, "运行已取消")
            return
        update = await db.nanobot_sessions.update_one(
            {"_id": run.session_id, "active_run_id": run.id, "run_generation": run.generation,
             "projection_seq": {"$not": {"$gt": run.resume_count}}},
            {"$set": {"status": run.status.value, "pending_approval": public, "active_run_lease_token": None,
                      "updated_at": datetime.now(), "projection_seq": run.resume_count}},
        )
        if not update.matched_count:
            return
        if run.task_id:
            from app.service.analyst.investigation import project_task

            await project_task(run.model_dump(mode="python", by_alias=True))
        common = dict(agent_id=run.agent_id, session_id=run.session_id, run_id=run.id, resume_count=run.resume_count)
        if public:
            delivered = await AnalystService.broadcast_sse(run.agent_id, "approval_required", {
                **common, **public, "resolution": None, "reject_reasons": None,
            })
            if delivered is False:
                return
        if await AnalystService.broadcast_sse(run.agent_id, "status", {**common, "status": run.status.value}) is False:
            return
        await db.nanobot_runs.update_one(
            {"_id": run.id, "status": run.status.value, "resume_count": run.resume_count},
            {"$set": {"projection_pending": False}},
        )

    @staticmethod
    async def publish_resolution(approval) -> None:
        """仅在决议持久事件落库后撤销补发标记，跨实例重试按审批编号去重。"""
        from app.service.analyst.service import AnalystService

        if not approval or not approval.notification_pending:
            return
        delivered = await AnalystService.broadcast_sse(approval.agent_id, "approval_required", {
            "agent_id": approval.agent_id, "session_id": approval.session_id, "run_id": approval.run_id,
            "source": approval.source, "payload": approval.payload,
            "approval_request_id": approval.id, "resolution": approval.resolution,
            "reject_reasons": approval.reject_reasons,
        })
        if delivered is not False:
            await get_mongodb().nanobot_approvals.update_one(
                {"_id": approval.id, "resolution": approval.resolution}, {"$set": {"notification_pending": False}}
            )

    @staticmethod
    async def requeue(run, approval=None) -> bool:
        """只消费当前审批一次，旧消息不能覆盖后续状态。"""
        from app.service.analyst.service import AnalystService

        if approval:
            await HitlService.publish_resolution(approval)
        if not await AnalystRuntimeStore.resume(run, approval.id if approval else None):
            return False
        db = get_mongodb()
        if run.task_id:
            from app.service.analyst.investigation import project_current_task

            await project_current_task(run.id)
        if approval:
            await db.nanobot_approvals.update_one({"_id": approval.id}, {"$set": {"resume_pending": False}})
        projected = await db.nanobot_sessions.update_one(
            {"_id": run.session_id, "active_run_id": run.id, "active_run_lease_token": None,
             "projection_seq": {"$not": {"$gt": run.resume_count}}},
            {"$set": {"status": "running", "pending_approval": None, "updated_at": datetime.now(),
                      "projection_seq": run.resume_count + 1}},
        )
        common = dict(agent_id=run.agent_id, session_id=run.session_id, run_id=run.id, resume_count=run.resume_count + 1)
        if projected.matched_count:
            await AnalystService.broadcast_sse(run.agent_id, "status", {**common, "status": "running", "queued": True})
        return True

    @classmethod
    async def submit_decisions(
        cls, agent_id: str, session_id: str, approval_request_id: str,
        decisions: list[dict], resolver_user_id: str | None = None,
    ) -> None:
        """在已授权会话内提交决定。完全相同的重发无副作用，矛盾决定冲突。"""
        session = await NanobotSessionModel.find_one(
            {"_id": session_id, "agent_id": agent_id, **session_filter()}
        )
        if not session or session.agent_id != agent_id or not await can_read_material(session):
            raise AgentServiceError(status_codes.NOT_FOUND_AGENT, "分析会话不存在")
        actor = scope.get()
        resolver = actor.user_id if actor else resolver_user_id
        conflict = AgentServiceError(status_codes.CONFLICT_STATE, "审批已失效或与此前决定不一致")
        if not resolver or not decisions:
            raise conflict
        approval = await AnalystApprovalStore.get(approval_request_id)
        if (not approval or approval.automatic
                or approval.agent_id != agent_id or approval.session_id != session_id):
            raise conflict
        run = await AnalystRuntimeStore.get(approval.run_id)
        if not run or run.agent_id != agent_id or run.session_id != session_id:
            raise conflict
        if approval.status.value != "pending":
            if approval.resolver_user_id == resolver and approval.decisions == decisions:
                if run.status.value == "awaiting_approval" and run.protocol_version == 2:
                    await cls.requeue(run, approval)
                return
            raise conflict
        pending = session.pending_approval or {}
        if (session.active_run_id != run.id or not run.active or run.status.value != "awaiting_approval"
                or pending.get("approval_request_id") != approval_request_id
                or (run.protocol_version == 2 and (
                    (run.pending_approval or {}).get("approval_request_id") != approval_request_id
                    or run.generation != approval.generation or session.run_generation != run.generation))):
            raise conflict
        approved, rejections = parse_approval_decisions(decisions)
        resolved = await AnalystApprovalStore.resolve(
            approval_request_id=approval_request_id, agent_id=agent_id, session_id=session_id,
            decisions=decisions, resolution=approval_resolution_label(approved, rejections),
            reject_reasons=rejections or None, resolver_user_id=resolver,
            run_id=run.id if run.protocol_version == 2 else None, generation=run.generation,
        )
        if not resolved:
            existing = await AnalystApprovalStore.get(approval_request_id)
            if existing and existing.resolver_user_id == resolver and existing.decisions == decisions:
                return
            raise conflict
        if run.protocol_version == 2 and not await cls.requeue(run, resolved):
            current = await AnalystRuntimeStore.get(run.id)
            if not current or current.desired_state.value == "cancelled":
                raise conflict

    @classmethod
    async def request_approval(cls, agent_id: str, session_id: str, source: str, payload: dict) -> HitlOutcome:
        """生成稳定的待审快照，恢复后校验预览、授权与租约才领取业务写入权。

        Args:
            agent_id: 当前分析引擎。
            session_id: 当前会话。
            source: 注册的操作来源。
            payload: 由业务工具生成的预览，含目标版本。

        Returns:
            已持久化的审批决定。尚无决定时将挂起信号交给 Worker。
        """
        invocation = current_invocation.get()
        if not invocation or not invocation.workspace_id or validate_source(source) != f"tool:{invocation.name}":
            raise RuntimeError("审批需要持久化执行身份和工具上下文")
        run = await AnalystRuntimeStore.get(invocation.run_id)
        if (not run or run.agent_id != agent_id or run.session_id != session_id or not run.active
                or run.desired_state.value != "running" or run.lease_token != invocation.lease):
            raise RuntimeError("审批对应的运行已失效")
        if run.protocol_version != 2 or run.safe_mode is None or not run.initiator_user_id:
            raise ReceiptReady(ToolResult("rejected", message="历史运行缺少可信上下文或检查点，请重新发起操作",
                                          error_code="legacy_approval"))
        actor = await authorize_tool(invocation.workspace_id, invocation.name, invocation.params)
        key = hashlib.sha256(f"approval:{invocation.operation_id}".encode()).hexdigest()
        digest = hashlib.sha256(json.dumps(
            payload, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":")
        ).encode()).hexdigest()
        space = await get_mongodb().nanobot_workspaces.find_one(
            {"_id": invocation.workspace_id}, {"auto_approve_tools": 1}
        )
        destructive = invocation.name == "evidence_delete" or any(
            item.get("action") == "remove" or (item.get("action") == "set" and not item.get("value"))
            for item in payload.get("modifications", [])
        ) or any(item.get("op", "").startswith("remove") for item in invocation.params.get("operations", []))
        automatic = bool(
            context.get_current_auto_approve_hitl() and run.auto_approve and actor.allows(AUTO)
            and not destructive and invocation.name in (space or {}).get("auto_approve_tools", [])
        )
        binding = dict(
            generation=run.generation, operation_id=invocation.operation_id, tool_call_id=invocation.call_id,
            arguments_hash=invocation.arguments_hash, preview_hash=digest, automatic=automatic,
        )
        pending = {"approval_request_id": key, "source": source, "requested_at": datetime.now().isoformat(),
                   "payload": payload, "binding": binding}
        approval = await AnalystApprovalStore.get(key)
        if not approval and not automatic:
            raise RunSuspended(pending)
        if not approval:
            approval = await cls.ensure_approval(run, pending)
        if not approval.automatic and approval.status.value == "pending":
            raise RunSuspended(pending)
        if (approval.preview_hash != digest or approval.arguments_hash != invocation.arguments_hash
                or approval.run_id != run.id or approval.generation != run.generation
                or approval.source != source or approval.policy_version != 1):
            raise ReceiptReady(ToolResult("conflict", message="审批期间目标或参数已变化，请刷新后重新提交",
                                          error_code="preview_changed"))
        if approval.automatic:
            if not automatic:
                raise ReceiptReady(ToolResult("rejected", message="自动执行授权已失效", error_code="auto_revoked"))
            if approval.status.value == "pending":
                approval = await AnalystApprovalStore.resolve(
                    approval_request_id=key, agent_id=agent_id, session_id=session_id, run_id=run.id,
                    generation=run.generation, decisions=[{"action": "approve", "auto": True}],
                    resolution="approved", resolver_user_id=actor.user_id, automatic=True,
                )
                if approval is None:
                    raise RuntimeError("自动执行授权未提交")
        decisions = list(approval.decisions or [])
        approved, rejections = parse_approval_decisions(decisions)
        if approval.status.value == "approved" and approved and not rejections:
            if not approval.automatic:
                reviewer = await live_actor(approval.resolver_user_id)
                if (not reviewer.allows("operation:agent:approval:execute")
                        or not await get_mongodb().nanobot_sessions.find_one(
                            {"_id": session_id, **session_filter(actor=reviewer)}, {"_id": 1}
                        )):
                    raise ReceiptReady(ToolResult("rejected", message="审批人授权已撤销", error_code="reviewer_revoked"))
            await authorize_tool(invocation.workspace_id, invocation.name, invocation.params)
            cached = await invocation.claim()
            if cached:
                raise ReceiptReady(cached)
        else:
            approved = []
        return HitlOutcome(approved, rejections, approval.status.value, key, {"decisions": decisions})
