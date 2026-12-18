"""AnalystService：/agent/start / /agent/status(SSE) / /agent/approve 的业务编排中枢。

职责（MIGRATION_PLAN §3.1.3）：
1. `/start` 与 `/message` 只持久化投递 Run，`AnalystRuntimeWorker` 在任意实例原子领取。
2. Worker 按 Agent/Workspace 配置组装 `Nanobot`，并通过 Run 租约与 fencing token 提交终态。
3. MongoDB 保存会话、Run、审批和事件历史，Redis Streams 分发跨实例实时事件。
4. `ContextVar` 向工具与 hooks 传递 agent/session/run/lease 上下文。
"""
from __future__ import annotations

import asyncio
import tempfile
import uuid
from weakref import WeakValueDictionary
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger
from pymongo.errors import DuplicateKeyError

from app.core.config import settings
from app.core.safe_mode import safe_mode
from app.schemas.agent.agent import AnalysisInvocationRef
from app.service.analyst.execution import AnalysisExecutionError, RunSuspended, public_failure
from app.service.analyst.journal import BudgetExceeded, RunJournal
from app.service.analyst.access import (
    AUTO, EXTERNAL, AnalysisScope, can_offer_tool, can_read_material, scope, session_filter, workspace_filter,
)
from app.models.agent.configs import AgentModelConfigModel, AgentPromptTemplateModel
from app.models.agent.nanobot import (
    NanobotAgentModel,
    NanobotSessionModel,
    NanobotWorkspaceModel,
)
from app.models.agent.sse_event import (
    NanobotAgentSseEventModel,
)
from app.schemas.agent.nanobot_agent import AgentServiceError
from app.schemas.agent.runtime_state import NanobotRunDesiredStateEnum
from app.schemas.agent.result import (
    RunAnalysisResultPayloadSchema,
    TASK_SUBMIT_GUIDANCE,
    TaskSubmissionRecordSchema,
)
from app.schemas.constants import AgentStopReasonEnum, NanobotLLMProviderEnum, NanobotSessionStatusEnum
from app.utils import status_codes
from app.service.analyst.context import (
    current_agent_id,
    current_auto_approve_hitl,
    current_initiator_user_id,
    current_run_id,
    current_run_lease_token,
    current_run_worker_id,
    current_session_id,
    current_task_completion,
    get_current_task_completion,
    get_current_run_id,
    get_current_run_lease_token,
)
from app.service.analyst.hooks import default_analyst_hooks
from app.service.analyst.approval_store import AnalystApprovalStore
from app.service.analyst.event_bus import AnalystEventBus, AnalystEventSubscription, EventQueue
from app.service.analyst.events import PRIVATE_EVENTS, append_event, public_event
from app.service.analyst.runtime_store import (
    AnalystRuntimeCapacityError,
    AnalystRuntimeStore,
)
from app.service.analyst.tools import SubmitTaskResultTool, build_business_tools
from app.service.nanobot import Nanobot
from app.service.nanobot.config.schema import DreamConfig
from app.service.nanobot.providers.anthropic_provider import AnthropicProvider
from app.service.nanobot.providers.base import GenerationSettings, LLMProvider
from app.service.nanobot.providers.openai_compat_provider import OpenAICompatProvider
from app.service.nanobot.agent.prompt_repository import AgentPromptRepository
from app.service.analyst.skill_service import SkillService
from app.service.nanobot.config.schema import AgentDefaults
from app.service.nanobot.storage import MongoMemoryBackend, MongoSessionStore
from app.utils.id_lib import generate_id

logger = logger.bind(name=__name__)

_SANDBOX_ROOT: Path = Path(tempfile.gettempdir()) / "csi_nanobot"


_RUN_FAILURE_STOP_REASONS = frozenset(
    {
        AgentStopReasonEnum.TOOL_ERROR,
        AgentStopReasonEnum.ERROR,
    }
)


@dataclass(frozen=True)
class AnalystRunOutcome:
    """一次 Nanobot 执行产生的会话终态。"""

    status: NanobotSessionStatusEnum
    result: dict[str, Any] | None
    error_message: str | None


def _resolve_run_outcome(
    *,
    content: str,
    tools_used: list[str],
    stop_reason: AgentStopReasonEnum | None,
    completion: dict[str, Any] | None,
    write_outcome: str | None = None,
    formal: bool = False,
) -> tuple[NanobotSessionStatusEnum, dict[str, Any], str | None]:
    """根据运行结束原因与可选 submit 判定会话状态与 result 载荷。"""
    completion_received = completion is not None
    last_submission: TaskSubmissionRecordSchema | None = None
    if completion_received and isinstance(completion, dict):
        try:
            last_submission = TaskSubmissionRecordSchema.model_validate(completion)
        except Exception:
            last_submission = None

    short_summary = ""
    payload: dict[str, Any] = {}
    failure_reason: str | None = None
    if last_submission is not None:
        short_summary = last_submission.short_summary
        payload = dict(last_submission.payload or {})
        failure_reason = last_submission.failure_reason

    error_message: str | None = None
    final_status = NanobotSessionStatusEnum.COMPLETED

    task_outcome = "succeeded"
    if write_outcome == "unknown":
        task_outcome = "needs_review"
        error_message = "写入结果尚未确认，请核对业务记录，勿重复执行"
    elif write_outcome in ("failed", "rejected", "conflict"):
        task_outcome = "failed"
        error_message = "必要操作未完成，请查看工具执行记录"
    elif stop_reason in _RUN_FAILURE_STOP_REASONS:
        task_outcome = "failed"
        error_message = (content or "").strip() or f"分析运行异常 {stop_reason}"
    elif completion_received and (last_submission is None or not last_submission.success):
        task_outcome = "failed"
        error_message = (failure_reason or "").strip() or "任务未成功完成"
    elif (
        stop_reason != AgentStopReasonEnum.COMPLETED
        or not (content or "").strip()
        or (last_submission and last_submission.purpose == "intermediate")
        or (formal and (not last_submission or not last_submission.report_id))
    ):
        task_outcome = "partial" if last_submission and payload else "incomplete"
        error_message = {
            AgentStopReasonEnum.MAX_ITERATIONS: "已达到最大迭代次数",
            AgentStopReasonEnum.EMPTY_FINAL_RESPONSE: "未生成有效回答",
        }.get(stop_reason, "缺少有效最终成果或结束原因")
    if task_outcome != "succeeded":
        final_status = NanobotSessionStatusEnum.FAILED
        failure_reason = error_message

    result_payload = RunAnalysisResultPayloadSchema(
        task_outcome=task_outcome,
        success=final_status == NanobotSessionStatusEnum.COMPLETED,
        failure_reason=failure_reason if final_status == NanobotSessionStatusEnum.FAILED else None,
        short_summary=short_summary,
        payload=payload,
        user_markdown=content,
        tools_used=tools_used,
        stop_reason=stop_reason,
        completion_received=completion_received,
        last_submission=last_submission,
    ).model_dump()
    return final_status, result_payload, error_message
    

def _agent_sandbox_dir(workspace_id: str, agent_id: str) -> Path:
    """per-agent 文件系统沙箱目录。

    由于 workspace / fs 工具默认全关（MIGRATION_PLAN §3.2），该目录当前仅作为
    `Nanobot.from_components` 的占位参数；未来 sandbox 上线后再切换到真实路径。
    """
    path = _SANDBOX_ROOT / workspace_id / agent_id
    path.mkdir(parents=True, exist_ok=True)
    return path


class AnalystService:
    """分析引擎业务编排入口（类级别共享状态，不实例化）。"""

    # 当前 Worker 的本地资源句柄，仅用于进程退出清理；不是运行状态权威来源。
    _bots: dict[str, Nanobot] = {}
    _bots_lock: asyncio.Lock = asyncio.Lock()

    # SSE 订阅者队列，key=(agent_id, session_id)；前端订阅时新建 Queue，取消时移除。
    _sse_subscribers: dict[tuple[str, str], list[asyncio.Queue]] = {}
    _sse_lock: asyncio.Lock = asyncio.Lock()
    _sse_event_subscriptions: dict[asyncio.Queue, AnalystEventSubscription] = {}

    _sse_stream_buffers: dict[tuple[str, str], dict[str, Any]] = {}
    _sse_locks: WeakValueDictionary = WeakValueDictionary()

    # 当前 Worker 的本地执行句柄；跨实例取消以 NanobotRunModel.desired_state 为准。
    _running_tasks: dict[str, asyncio.Task] = {}
    _task_lock: asyncio.Lock = asyncio.Lock()

    # 取消/暂停原因标注，key=session_id；业务工具可以据此决定落 paused / failed。
    _cancel_reasons: dict[str, str] = {}
    _owned_run_leases: dict[str, str] = {}

    # 进程级单例：Mongo backend 本身无状态（in-process cache 在 MongoSessionStore
    # 内部），共享后可以跨多个 AnalystService 调用复用 session 缓存。
    _memory_backend: MongoMemoryBackend | None = None
    _session_store: MongoSessionStore | None = None

    _MESSAGE_ALLOWED_STATUSES: frozenset[NanobotSessionStatusEnum] = frozenset(
        {
            NanobotSessionStatusEnum.COMPLETED,
            NanobotSessionStatusEnum.FAILED,
            NanobotSessionStatusEnum.CANCELLED,
        }
    )

    # ------------------------------------------------------------------
    # 基础组件获取（懒加载 + 进程级单例）
    # ------------------------------------------------------------------

    @classmethod
    async def _persist_sse_event(
        cls, *, agent_id: str, session_id: str, event: str, data: dict, compressed: bool = False,
    ) -> int | None:
        """持久化与发布共用序号，写入中断由待提交记录或业务投影重试。"""
        try:
            owner = get_current_run_id()
            if owner and not await AnalystRuntimeStore.owns_active_lease(owner, get_current_run_lease_token()):
                return None
            return await append_event(agent_id, session_id, event, data, compressed)
        except Exception:
            logger.exception("分析事件写入失败，会话 {}，事件 {}", session_id, event)
            return None

    @classmethod
    async def _delayed_flush(cls, key: tuple[str, str]) -> None:
        """低速输出无后续增量时也能在设定期限内推送首段。"""
        await asyncio.sleep(settings.NANOBOT_SSE_FLUSH_MS / 1000)
        await cls._flush_stream_buffer(*key)

    @classmethod
    async def _flush_stream_buffer(cls, agent_id: str, session_id: str) -> None:
        """每个会话串行分配片段和业务事件的序号，其他会话互不阻塞。"""
        key = (agent_id, session_id)
        async with cls._sse_locks.setdefault(key, asyncio.Lock()):
            await cls._emit_buffer(key)

    @classmethod
    async def _emit_buffer(cls, key: tuple[str, str]) -> None:
        """持有会话锁时清空合并片段并取消尚未触发的定时器。"""
        buffer = cls._sse_stream_buffers.pop(key, None)
        if not buffer:
            return
        task = buffer["timer"]
        if task is not asyncio.current_task():
            task.cancel()
        # 订阅或新代次也能触发冲刷，此时当前协程不一定持有原片段的租约。
        owner, lease = buffer.get("owner"), buffer.get("lease")
        if owner and (owner != get_current_run_id() or lease != get_current_run_lease_token()):
            if not await AnalystRuntimeStore.owns_active_lease(owner, lease):
                return
        await cls._emit_event(key, "stream", buffer["data"])

    @classmethod
    async def _emit_event(cls, key: tuple[str, str], event: str, data: dict, *, persist=True) -> bool:
        """先提交事件再发送通知。通知失败不影响其他实例的定期对账。"""
        agent_id, session_id = key
        seq = None
        if persist:
            seq = await cls._persist_sse_event(agent_id=agent_id, session_id=session_id, event=event,
                                               data=data, compressed=event == "stream")
            if seq is None:
                return False
        for queue in list(cls._sse_subscribers.get(key, ())):
            if queue.replaying:
                continue
            if seq is None or type(seq) is not int or seq == queue.last_seq + 1:
                queue.offer({"event": event, "id": seq, "data": data})
        if persist:
            await AnalystEventBus.publish(agent_id=agent_id, session_id=session_id, event=event, data=None, seq=seq)
        return True

    @classmethod
    def _get_memory_backend(cls) -> MongoMemoryBackend:
        if cls._memory_backend is None:
            cls._memory_backend = MongoMemoryBackend()
        return cls._memory_backend

    @classmethod
    def _get_session_store(cls) -> MongoSessionStore:
        if cls._session_store is None:
            cls._session_store = MongoSessionStore()
        return cls._session_store

    # ------------------------------------------------------------------
    # SSE：订阅 / 取消 / 广播
    # ------------------------------------------------------------------

    @staticmethod
    def _slice_replay_events(
        events: list[Any], *, limit: int | None, offset: int
    ) -> list[Any]:
        n = len(events)
        if offset == 0 and limit is None:
            return events
        if limit is None:
            return events[: max(0, n - offset)]
        start = max(0, n - offset - limit)
        end = max(0, n - offset)
        return events[start:end]

    @classmethod
    async def _load_replay_events(
        cls, agent_id: str, session_id: str, *, limit: int | None = None, offset: int = 0,
        after_seq: int | None = None, before_seq: int | None = None, through_seq: int | None = None,
    ) -> list[NanobotAgentSseEventModel]:
        """先固定回放上界，再按不可变序号取页，旧版仍可从末尾跳过若干条。"""
        query = {"agent_id": agent_id, "session_id": session_id, "event": {"$nin": list(PRIVATE_EVENTS)}}
        bounds = {}
        if after_seq is not None:
            bounds["$gt"] = after_seq
        if before_seq is not None:
            bounds["$lt"] = before_seq
        if through_seq is not None:
            bounds["$lte"] = through_seq
        if bounds:
            query["seq"] = bounds
        ascending = after_seq is not None
        cursor = NanobotAgentSseEventModel.find(query).sort("+seq" if ascending else "-seq")
        if offset:
            cursor = cursor.skip(offset)
        if limit is not None:
            cursor = cursor.limit(limit)
        events = await cursor.to_list()
        return events if ascending else events[::-1]

    @classmethod
    async def _latest_persisted_sse_seq(
        cls,
        agent_id: str,
        session_id: str,
    ) -> int:
        """读取 MongoDB 中该会话已持久化的最大事件序号。"""
        rows = (
            await NanobotAgentSseEventModel.find(
                {"agent_id": agent_id, "session_id": session_id, "event": {"$nin": list(PRIVATE_EVENTS)}}
            )
            .sort("-seq")
            .limit(1)
            .to_list()
        )
        return int(rows[0].seq or 0) if rows else 0

    @classmethod
    async def _build_session_fallback_replay(
        cls,
        agent_id: str,
        session_id: str,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """SSE 事件库为空时，从 NanobotSessionModel 合成可回放事件（如 TTL 过期后的旧会话）。"""
        session = await NanobotSessionModel.find_one({"_id": session_id, "agent_id": agent_id,
                                                       **session_filter(require_read=True)})
        if session is None:
            return []

        aid = str(session.agent_id or agent_id)
        sid = str(session.id)
        status_val = (
            session.status.value
            if hasattr(session.status, "value")
            else str(session.status or "unknown")
        )
        payloads: list[dict[str, Any]] = []

        def add(event: str, data: dict[str, Any]) -> None:
            payloads.append({"event": event, "data": public_event(event, data), "id": None})

        prompt = str(session.user_prompt or "").strip()
        if prompt:
            add(
                "user_message",
                {"agent_id": aid, "session_id": sid, "content": prompt},
            )

        add("status", {"agent_id": aid, "session_id": sid, "status": status_val})

        for i, step in enumerate(list(session.steps or [])):
            if not isinstance(step, dict):
                continue
            add(
                "step",
                {
                    "phase": "after_iteration",
                    "iteration": step.get("iteration", i),
                    "session_id": sid,
                    "step": step,
                },
            )
            content = str(step.get("content") or "").strip()
            if content:
                add(
                    "stream",
                    {"agent_id": aid, "session_id": sid, "delta": content},
                )
                add(
                    "stream_end",
                    {"agent_id": aid, "session_id": sid, "resuming": False},
                )

        if session.todos:
            add(
                "todos",
                {"agent_id": aid, "session_id": sid, "todos": list(session.todos)},
            )

        if isinstance(session.pending_approval, dict) and session.pending_approval:
            add(
                "approval_required",
                {**session.pending_approval, "agent_id": aid, "session_id": sid},
            )

        for sub in list(session.task_submissions or []):
            if isinstance(sub, dict):
                add("task_submitted", {"agent_id": aid, "session_id": sid, **sub})

        if session.result is not None:
            add(
                "result",
                {
                    "agent_id": aid,
                    "session_id": sid,
                    "status": status_val,
                    "result": session.result,
                    "error": session.error_message,
                },
            )

        return cls._slice_replay_events(payloads, limit=limit, offset=offset)

    @classmethod
    async def subscribe(
        cls, agent_id: str, session_id: str, *, limit: int | None = None, offset: int = 0,
        after_seq: int | None = None, before_seq: int | None = None, through_seq: int | None = None,
        cursor_mode: bool = False,
    ) -> EventQueue:
        """先检查会话范围，再固定上界，把历史页与实时流在同一序号处交接。

        Args:
            agent_id: 引擎编号。
            session_id: 会话编号。
            limit: 旧分页大小或新游标页大小。
            offset: 仅供旧版倒序分页。
            after_seq: 断线前已确认的最后序号。
            before_seq: 向前翻页的排他起点。
            through_seq: 首次回放的固定上界。
            cursor_mode: 发送明确的回放边界和过期快照。

        Returns:
            消费者独立的有界事件队列。
        """
        session_id = str(session_id or "").strip()
        if not session_id or (after_seq is not None and before_seq is not None):
            raise AgentServiceError(status_codes.INVALID_ARGUMENT, "会话编号或回放游标无效")
        session = await NanobotSessionModel.find_one({
            "_id": session_id, "agent_id": agent_id, **session_filter(require_read=True),
        })
        if not session or not await can_read_material(session):
            raise AgentServiceError(status_codes.NOT_FOUND_SESSION, "分析会话不可见")
        key = (agent_id, session_id)
        queue = EventQueue()
        subscription = await AnalystEventBus.prepare_subscription(agent_id, session_id, queue)
        await cls._flush_stream_buffer(*key)
        upper = await cls._latest_persisted_sse_seq(*key)
        if through_seq is not None and before_seq is not None:
            upper = min(upper, through_seq)
        expired = False
        if after_seq:
            first = await cls._load_replay_events(*key, after_seq=0, through_seq=upper, limit=1)
            expired = not first or after_seq < first[0].seq - 1 or after_seq > upper
        if cursor_mode:
            limit = min(limit or 80, queue.maxsize - 3)
        events = [] if expired else await cls._load_replay_events(
            *key, limit=limit + 1 if cursor_mode else limit, offset=offset,
            after_seq=after_seq, before_seq=before_seq, through_seq=upper,
        )
        more = bool(cursor_mode and len(events) > limit)
        if more:
            events = events[:limit] if after_seq is not None else events[-limit:]
        items = [{"event": e.event, "data": public_event(e.event, e.data), "id": e.seq} for e in events]
        if (not upper or expired) and not before_seq and not offset:
            if cursor_mode:
                items.append({"event": "snapshot", "data": {
                    "session_id": session_id, "agent_id": agent_id, "through_seq": upper,
                    "status": getattr(session.status, "value", session.status),
                    "run_id": session.active_run_id or session.last_run_id,
                    "user_prompt": session.user_prompt, "todos": session.todos,
                    "pending_approval": session.pending_approval, "result": session.result,
                    "error": session.error_message, "expired": expired,
                }})
            else:
                items = await cls._build_session_fallback_replay(*key, limit=limit, offset=offset)
        if cursor_mode:
            items.append({"event": "replay_end", "data": {
                "through_seq": upper, "first_seq": events[0].seq if events else None,
                "has_older": more and after_seq is None, "catching_up": more and after_seq is not None,
            }})
        # 重连追赶多页时，由实时对账从本页末尾继续取。历史翻页本身不订阅实时流。
        queue.last_seq = events[-1].seq if more and after_seq is not None else upper
        queue.replaying = len(items) > queue.maxsize
        for item in items[:queue.maxsize]:
            queue.put_nowait(item)
        queue.peak = queue.qsize()
        if cursor_mode and before_seq is not None:
            return queue
        async with cls._sse_lock:
            cls._sse_subscribers.setdefault(key, []).append(queue)
            if subscription is not None:
                cls._sse_event_subscriptions[queue] = subscription
        if subscription is not None:
            AnalystEventBus.start_subscription(subscription, items[queue.maxsize:])
        return queue

    @classmethod
    async def unsubscribe(
        cls, agent_id: str, session_id: str, queue: asyncio.Queue
    ) -> None:
        session_id = str(session_id or "").strip()
        key = (agent_id, session_id)
        event_subscription: AnalystEventSubscription | None = None
        async with cls._sse_lock:
            event_subscription = cls._sse_event_subscriptions.pop(queue, None)
            subs = cls._sse_subscribers.get(key)
            if subs:
                try:
                    subs.remove(queue)
                except ValueError:
                    pass
                if not subs:
                    cls._sse_subscribers.pop(key, None)
        if event_subscription is not None:
            await event_subscription.close()

    @classmethod
    async def broadcast_sse(
        cls, agent_id: str, event: str, data: Any, *, persist: bool = True, first_delta: bool = False,
    ) -> bool:
        """合并短正文，状态、工具、审批和终态优先发送，不传播内部调试事件。"""
        if event in PRIVATE_EVENTS or not isinstance(data, dict) or not data.get("session_id"):
            return False
        run_id = get_current_run_id()
        if run_id and cls._owned_run_leases.get(run_id) != get_current_run_lease_token():
            return False
        key = (agent_id, data["session_id"])
        data = public_event(event, {**data, **({"run_id": run_id} if run_id else {})})
        async with cls._sse_locks.setdefault(key, asyncio.Lock()):
            if event == "stream":
                delta = data.get("delta")
                if not isinstance(delta, str) or not delta:
                    return False
                old = cls._sse_stream_buffers.get(key)
                lease = get_current_run_lease_token()
                if old and (old["data"].get("run_id") != data.get("run_id") or old.get("lease") != lease):
                    await cls._emit_buffer(key)
                    old = None
                if old:
                    old["data"]["delta"] += delta
                else:
                    old = cls._sse_stream_buffers[key] = {
                        "data": data, "owner": run_id, "lease": lease,
                        "timer": asyncio.create_task(
                            cls._flush_stream_buffer(*key) if first_delta else cls._delayed_flush(key),
                            name="合并分析正文",
                        ),
                    }
                if len(old["data"]["delta"]) >= settings.NANOBOT_SSE_FLUSH_CHARS:
                    await cls._emit_buffer(key)
                return True
            await cls._emit_buffer(key)
            return await cls._emit_event(key, event, data, persist=persist)

    @classmethod
    async def submit_approval(
        cls,
        agent_id: str,
        session_id: str,
        approval_request_id: str,
        decisions: list[dict],
        resolver_user_id: str | None = None,
    ) -> None:
        """路由层 `/agent/approve` 调用，委托 `HitlService.submit_decisions`。"""
        from app.service.analyst.hitl import HitlService

        await HitlService.submit_decisions(
            agent_id,
            session_id,
            approval_request_id,
            decisions,
            resolver_user_id=resolver_user_id,
        )

    # ------------------------------------------------------------------
    # 在本次运行内解析或恢复配置并装配分析引擎
    # ------------------------------------------------------------------

    @classmethod
    async def _assemble_bot(
        cls,
        agent: NanobotAgentModel,
        workspace: NanobotWorkspaceModel,
        *, run=None, actor: AnalysisScope | None = None,
    ) -> Nanobot:
        """按 Agent/Workspace 配置装配 Nanobot（不创建会话文档）。"""
        from app.service.analyst.snapshot import digest, freeze_inputs, restore_inputs

        if actor:
            agent = agent.model_copy(update={
                "tools": [name for name in agent.tools if can_offer_tool(actor, name)],
                "mcp_servers": agent.mcp_servers if actor.allows(EXTERNAL) and run.protocol_version == 2 else [],
            })
        agent, frozen = await restore_inputs(run, agent, workspace)
        model_cfg = await AgentModelConfigModel.find_one({"_id": agent.model_config_id})
        if model_cfg is None:
            raise AgentServiceError(
                status_codes.NOT_FOUND_MODEL_CONFIG,
                f"Agent 绑定的模型配置不存在: {agent.model_config_id}",
            )

        if frozen:
            if digest(model_cfg.base_url) != frozen["endpoint_hash"]:
                raise AnalysisExecutionError("模型接入地址已变化，请显式重新分析")
            model_cfg = model_cfg.model_copy(update={"model": frozen["model"]})
        prompt_tpl = None if frozen else await AgentPromptTemplateModel.find_one(
            {"_id": agent.prompt_template_id}
        )
        if not frozen and prompt_tpl is None:
            raise AgentServiceError(
                status_codes.NOT_FOUND_TEMPLATE,
                f"Agent 绑定的提示词模板不存在: {agent.prompt_template_id}",
            )

        if agent.llm_provider == NanobotLLMProviderEnum.ANTHROPIC_COMPAT:
            provider = AnthropicProvider(
                api_key=model_cfg.api_key,
                api_base=model_cfg.base_url,
                default_model=model_cfg.model,
            )
        elif agent.llm_provider == NanobotLLMProviderEnum.OPENAI_COMPAT:
            provider = OpenAICompatProvider(
                api_key=model_cfg.api_key,
                api_base=model_cfg.base_url,
                default_model=model_cfg.model,
            )
        else:
            raise AgentServiceError(
                status_codes.INVALID_ARGUMENT,
                f"不支持的 LLM 提供商: {agent.llm_provider}",
            )

        # OpenAI 兼容 provider：将 llm_config 透传给 SDK 的 extra_body。
        # 说明：这里不负责解析/拆分 temperature、max_tokens 等顶层生成参数；
        # llm_config 仅用于“额外载荷”直传。
        set_extra_body = getattr(provider, "set_extra_body", None)
        if callable(set_extra_body):
            set_extra_body(getattr(agent, "llm_config", None))

        # 将 Agent 的 reasoning_effort 应用到 provider 生成参数（未设置则为 None）。
        if isinstance(provider, LLMProvider):
            prev = provider.generation
            provider.generation = GenerationSettings(
                temperature=prev.temperature,
                max_tokens=prev.max_tokens,
                reasoning_effort=(
                    agent.reasoning_effort.value
                    if agent.reasoning_effort is not None
                    else None
                ),
            )

        if frozen:
            provider.generation = GenerationSettings(**frozen["generation"])

        from app.service.nanobot.config.schema import MCPServerConfig

        mcp_subset = {}
        for server_name in agent.mcp_servers:
            if server_name in (workspace.enabled_mcp_servers or {}):
                config = MCPServerConfig.model_validate(workspace.enabled_mcp_servers[server_name])
                if config.read_only_tools:
                    mcp_subset[server_name] = config

        prompt_repo = AgentPromptRepository()
        if frozen:
            prompt_repo.frozen = frozen["internal"]
            always_skills_content = frozen["always"]
            skills_summary = frozen["summary"]
            builtin_sections = frozen["builtin"]
        else:
            always_skills_content = await SkillService.load_always_content(
                list(agent.skills or []),
                list(workspace.enabled_skills or []),
            )
            metas = await SkillService.list_enabled_for_agent(
                list(agent.skills or []),
                list(workspace.enabled_skills or []),
            )
            exclude_always = {m.skill_id for m in metas if m.always}
            skills_summary = await SkillService.build_summary(
                list(agent.skills or []),
                list(workspace.enabled_skills or []),
                exclude_skill_ids=exclude_always,
            )

            prompt_ids = list(agent.agent_builtin_prompt_ids)
            if prompt_ids:
                jinja_ctx = await prompt_repo.resolve_builtin_render_context(
                    prompt_ids,
                    channel="cli",
                    skills_summary=skills_summary,
                    max_iterations=AgentDefaults().max_tool_iterations,
                )
                builtin_sections = await prompt_repo.render_many_by_ids(
                    prompt_ids,
                    **jinja_ctx,
                )
            else:
                builtin_sections = []
            if run and run.protocol_version == 2:
                await prompt_repo.warm_internal_templates()
                prompt_repo.frozen = dict(prompt_repo._name_cache)

        from app.service.analyst.execution import AnalystToolExecutor
        from app.service.studio_metrics import record_call

        bot = Nanobot.from_components(
            tool_executor=AnalystToolExecutor(workspace_id=agent.workspace_id),
            record_call=record_call,
            agent_id=agent.id,
            workspace_id=agent.workspace_id,
            provider=provider,
            memory_backend=cls._get_memory_backend(),
            session_store=MongoSessionStore(run.id, run.lease_token, AnalystRuntimeStore.owns_active_lease)
            if run else cls._get_session_store(),
            workspace=_agent_sandbox_dir(agent.workspace_id, agent.id),
            model=model_cfg.model,
            dream_config=DreamConfig(),
            mcp_servers=mcp_subset or None,
            hooks=default_analyst_hooks(),
            prompt_repo=prompt_repo,
            builtin_prompt_sections=builtin_sections,
            always_skills_content=always_skills_content,
            skills_summary=skills_summary,
        )

        enabled = set(getattr(workspace, "enabled_tools", ()))
        for tool in build_business_tools([name for name in agent.tools if name in enabled]):
            bot.loop.tools.register(tool)
        if run and (enabled.intersection(agent.tools) or mcp_subset):
            from app.service.analyst.artifacts import ReadArtifactTool, store_text

            bot.loop.tools.register(ReadArtifactTool())
            bot.loop.runner.artifact_writer = store_text
        submit = SubmitTaskResultTool()
        submit.formal = bool(run and run.task_id)
        bot.loop.tools.register(submit)
        if submit.formal:
            bot.loop.completion_tool_names = frozenset({submit.name})

        system_suffix_parts: list[str] = []
        system_prompt = frozen["template"]["system_prompt"] if frozen else prompt_tpl.system_prompt
        if system_prompt and system_prompt.strip():
            system_suffix_parts.append(system_prompt.strip())
        if submit.formal:
            from app.service.analyst.reports import FORMAL_GUIDANCE

            system_suffix_parts.append(FORMAL_GUIDANCE)
        else:
            system_suffix_parts.append(TASK_SUBMIT_GUIDANCE)
        bot.loop.context.extra_system_suffix = "\n\n".join(system_suffix_parts)

        if run and run.protocol_version == 2:
            try:
                files = await freeze_inputs(
                    run=run, agent=agent, workspace=workspace, model=model_cfg, template=prompt_tpl,
                    bot=bot, internal=prompt_repo.frozen, summary=skills_summary, mcp=mcp_subset, previous=frozen,
                )
                skill = bot.loop.tools.get("use_skill")
                if skill:
                    skill.frozen_files = files
            except BaseException:
                await bot.close()
                raise
        return bot

    # ------------------------------------------------------------------
    # /agent/start：启动分析任务
    # ------------------------------------------------------------------

    @classmethod
    async def start_agent(
        cls,
        agent_id: str,
        user_prompt: str,
        context: dict[str, Any] | None = None,
        auto_approve: bool = False,
        initiator_user_id: str | None = None,
        dispatch: dict | None = None,
    ) -> AnalysisInvocationRef:
        """创建会话和第一代运行，直接返回本次投递引用。"""
        agent = await NanobotAgentModel.find_one({"_id": agent_id, **workspace_filter("workspace_id")})
        if agent is None:
            raise AgentServiceError(
                status_codes.NOT_FOUND_AGENT, f"Agent 不存在: {agent_id}"
            )
        actor = scope.get()
        if actor:
            initiator_user_id = actor.user_id
            auto_approve = bool(auto_approve and actor.allows(AUTO))
        workspace = await NanobotWorkspaceModel.find_one({"_id": agent.workspace_id, **workspace_filter()})
        if workspace is None:
            raise AgentServiceError(
                status_codes.NOT_FOUND_WORKSPACE,
                f"Agent 所属工作区不存在: {agent.workspace_id}",
            )
        dispatch = dispatch or {}
        if dispatch.get("workspace_id", workspace.id) != workspace.id:
            raise AgentServiceError(status_codes.CONFLICT_STATE, "调查工作区已变化")
        auto_approve = bool(auto_approve and set(workspace.auto_approve_tools).intersection(agent.tools, workspace.enabled_tools))

        now = datetime.now()
        session_id = generate_id(f"session:{agent.id}:{dispatch.get('run_id') or now.isoformat()}")
        run_id = dispatch.get("run_id") or generate_id(f"run:{session_id}:1:{uuid.uuid4()}")
        session = NanobotSessionModel(
            id=session_id,
            agent_id=agent.id,
            workspace_id=agent.workspace_id,
            metadata={},
            last_consolidated_seq=0,
            active_run_id=run_id,
            active_run_lease_token=None,
            run_generation=1,
            owner_user_id=initiator_user_id,
            task_id=dispatch.get("task_id"), required_permissions=dispatch.get("required_permissions", []),
            transfer_report_id=(dispatch.get("transfer") or {}).get("report_id"),
            source_report_ids=dispatch.get("source_report_ids", []),
            safe_mode=safe_mode.get(),
            initiator_user_id=initiator_user_id,
            status=NanobotSessionStatusEnum.RUNNING,
            steps=[],
            todos=[],
            pending_approval=None,
            result=None,
            user_prompt=user_prompt,
            error_message=None,
            started_at=now,
            finished_at=None,
            created_at=now,
            updated_at=now,
        )
        await session.insert()
        try:
            await AnalystRuntimeStore.create_run(
                run_id=run_id,
                session_id=session_id,
                agent_id=agent_id,
                workspace_id=workspace.id,
                generation=1,
                user_prompt=user_prompt,
                context=context, dispatch=dispatch,
                auto_approve=auto_approve,
                initiator_user_id=initiator_user_id,
            )
        except AnalystRuntimeCapacityError as exc:
            await NanobotSessionModel.get_motor_collection().delete_one(
                {"_id": session_id, "active_run_id": run_id}
            )
            max_parallel = settings.NANOBOT_AGENT_MAX_PARALLEL_SESSIONS
            logger.info(
                "拒绝启动: agent_id={} 已达持久化并行上限 max={}",
                agent_id,
                max_parallel,
            )
            raise AgentServiceError(
                status_codes.CONFLICT_STATE,
                f"该 Agent 已达到并行上限 {max_parallel}，请稍后再试",
            ) from exc
        except Exception:
            await NanobotSessionModel.get_motor_collection().delete_one(
                {"_id": session_id, "active_run_id": run_id}
            )
            raise

        await cls.broadcast_sse(
            agent_id,
            "user_message",
            {
                "agent_id": agent_id,
                "session_id": session_id,
                "run_id": run_id,
                "content": user_prompt,
            },
        )
        await cls.broadcast_sse(
            agent_id,
            "status",
            {
                "agent_id": agent_id,
                "session_id": session_id,
                "run_id": run_id,
                "status": NanobotSessionStatusEnum.RUNNING.value,
                "queued": True,
            },
        )
        if dispatch.get("task_id"):
            from app.service.analyst.investigation import project_current_task

            await project_current_task(run_id)
        if not await AnalystRuntimeStore.activate_queued(run_id):
            await AnalystRuntimeStore.abandon_queued(run_id, "Run 投递激活失败")
            await cls.finalize_persistent_run(
                run_id=run_id,
                agent_id=agent_id,
                session_id=session_id,
                outcome=AnalystRunOutcome(
                    status=NanobotSessionStatusEnum.FAILED,
                    result=None,
                    error_message="Run 投递激活失败",
                ),
            )
            raise AgentServiceError(
                status_codes.INTERNAL_ERROR,
                "分析任务投递失败，请稍后重试",
            )

        logger.info(
            f"启动 agent 成功: agent_id={agent_id} session_id={session_id}"
        )
        return AnalysisInvocationRef(
            agent_id=agent_id, session_id=session_id, run_id=run_id,
            task_id=dispatch.get("task_id"),
            approval_policy="auto_all" if auto_approve else dispatch.get("approval_policy", "manual"),
        )

    # ------------------------------------------------------------------
    # /agent/message：已结束会话续聊
    # ------------------------------------------------------------------

    @classmethod
    def _validate_session_for_message(cls, sess: NanobotSessionModel) -> None:
        if sess.status in (
            NanobotSessionStatusEnum.RUNNING,
            NanobotSessionStatusEnum.AWAITING_APPROVAL,
        ):
            raise AgentServiceError(
                status_codes.CONFLICT_STATE,
                "会话仍在运行中，请等待输出完成后再提交消息",
            )
        if sess.status == NanobotSessionStatusEnum.PAUSED:
            raise AgentServiceError(
                status_codes.CONFLICT_STATE,
                "会话已暂停，当前不支持续聊",
            )
        if sess.status == NanobotSessionStatusEnum.IDLE:
            raise AgentServiceError(
                status_codes.CONFLICT_STATE,
                "会话尚未完成首轮执行，无法续聊",
            )
        if sess.status not in cls._MESSAGE_ALLOWED_STATUSES:
            raise AgentServiceError(
                status_codes.CONFLICT_STATE,
                f"当前会话状态不允许续聊: {sess.status.value}",
            )

    @classmethod
    async def send_message(
        cls,
        agent_id: str,
        session_id: str,
        user_prompt: str,
        context: dict[str, Any] | None = None,
        auto_approve: bool = False,
        initiator_user_id: str | None = None,
        dispatch: dict | None = None,
    ) -> AnalysisInvocationRef:
        """向已结束会话原子投递下一代持久化 Run。"""
        session_id = str(session_id or "").strip()
        if not session_id:
            raise AgentServiceError(
                status_codes.INVALID_ARGUMENT, "session_id 不能为空"
            )

        sess = await NanobotSessionModel.find_one({"_id": session_id, **session_filter()})
        if sess is None or sess.agent_id != agent_id:
            raise AgentServiceError(
                status_codes.NOT_FOUND_AGENT,
                f"会话不存在或不属于该 Agent: session_id={session_id}",
            )

        if getattr(sess, "transfer_report_id", None):
            raise AgentServiceError(status_codes.CONFLICT_STATE, "独立写入审批不可续聊")
        cls._validate_session_for_message(sess)

        agent = await NanobotAgentModel.find_one({"_id": agent_id, **workspace_filter("workspace_id")})
        if agent is None:
            raise AgentServiceError(
                status_codes.NOT_FOUND_AGENT, f"Agent 不存在: {agent_id}"
            )
        actor = scope.get()
        if actor:
            initiator_user_id = actor.user_id
            auto_approve = bool(auto_approve and actor.allows(AUTO))
        workspace = await NanobotWorkspaceModel.find_one({"_id": agent.workspace_id, **workspace_filter()})
        if workspace is None:
            raise AgentServiceError(
                status_codes.NOT_FOUND_WORKSPACE,
                f"Agent 所属工作区不存在: {agent.workspace_id}",
            )
        dispatch = dispatch or {}
        if dispatch.get("workspace_id", workspace.id) != workspace.id:
            raise AgentServiceError(status_codes.CONFLICT_STATE, "调查工作区已变化")
        auto_approve = bool(auto_approve and set(workspace.auto_approve_tools).intersection(agent.tools, workspace.enabled_tools))

        generation = int(sess.run_generation or 0) + 1
        if getattr(sess, "task_id", None) != dispatch.get("task_id"):
            raise AgentServiceError(status_codes.CONFLICT_STATE, "续聊与原任务不一致")
        dispatch["previous_run_id"] = getattr(sess, "last_run_id", None)
        run_id = dispatch.get("run_id") or generate_id(
            f"run:{session_id}:{generation}:{uuid.uuid4()}"
        )
        try:
            await AnalystRuntimeStore.create_run(
                run_id=run_id,
                session_id=session_id,
                agent_id=agent_id,
                workspace_id=workspace.id,
                generation=generation,
                user_prompt=user_prompt,
                context=context, dispatch=dispatch,
                auto_approve=auto_approve,
                initiator_user_id=initiator_user_id,
            )
        except AnalystRuntimeCapacityError as exc:
            max_parallel = settings.NANOBOT_AGENT_MAX_PARALLEL_SESSIONS
            logger.info(
                "拒绝续聊: agent_id={} 已达持久化并行上限 max={}",
                agent_id,
                max_parallel,
            )
            raise AgentServiceError(
                status_codes.CONFLICT_STATE,
                f"该 Agent 已达到并行上限 {max_parallel}，请稍后再试",
            ) from exc
        except DuplicateKeyError as exc:
            raise AgentServiceError(
                status_codes.CONFLICT_STATE,
                "会话已有新一轮任务被提交，请刷新后查看",
            ) from exc

        now = datetime.now()
        generation_filter: dict[str, Any] = {
                "_id": session_id,
                "agent_id": agent_id,
                "active_run_id": None,
                "status": {"$in": [item.value for item in cls._MESSAGE_ALLOWED_STATUSES]},
        }
        previous_generation = int(sess.run_generation or 0)
        if previous_generation:
            generation_filter["run_generation"] = previous_generation
        else:
            generation_filter["$or"] = [
                {"run_generation": 0},
                {"run_generation": {"$exists": False}},
            ]
        inherited = {key: {"$each": dispatch[key]} for key in ("required_permissions", "source_report_ids")
                     if dispatch.get(key)}
        update = await NanobotSessionModel.get_motor_collection().update_one(
            generation_filter,
            {
                **({"$addToSet": inherited} if inherited else {}),
                "$set": {
                    "active_run_id": run_id,
                    "active_run_lease_token": None,
                    "run_generation": generation,
                    "projection_seq": 0,
                    "safe_mode": safe_mode.get() and getattr(sess, "safe_mode", False),
                    "initiator_user_id": initiator_user_id,
                    "status": NanobotSessionStatusEnum.RUNNING.value,
                    "user_prompt": user_prompt,
                    "finished_at": None,
                    "error_message": None,
                    "pending_approval": None,
                    "started_at": now,
                    "updated_at": now,
                }
            },
        )
        if update.modified_count != 1:
            await AnalystRuntimeStore.abandon_queued(
                run_id,
                "会话状态已变化，投递已撤销",
            )
            raise AgentServiceError(
                status_codes.CONFLICT_STATE,
                "会话状态已变化，请刷新后重试",
            )

        await cls.broadcast_sse(
            agent_id,
            "user_message",
            {
                "agent_id": agent_id,
                "session_id": session_id,
                "run_id": run_id,
                "content": user_prompt,
            },
        )
        await cls.broadcast_sse(
            agent_id,
            "status",
            {
                "agent_id": agent_id,
                "session_id": session_id,
                "run_id": run_id,
                "status": NanobotSessionStatusEnum.RUNNING.value,
                "queued": True,
            },
        )
        if dispatch.get("task_id"):
            from app.service.analyst.investigation import project_current_task

            await project_current_task(run_id)
        if not await AnalystRuntimeStore.activate_queued(run_id):
            await AnalystRuntimeStore.abandon_queued(run_id, "Run 投递激活失败")
            await cls.finalize_persistent_run(
                run_id=run_id,
                agent_id=agent_id,
                session_id=session_id,
                outcome=AnalystRunOutcome(
                    status=NanobotSessionStatusEnum.FAILED,
                    result=None,
                    error_message="Run 投递激活失败",
                ),
            )
            raise AgentServiceError(
                status_codes.INTERNAL_ERROR,
                "分析任务投递失败，请稍后重试",
            )

        logger.info(
            f"续聊消息已提交: agent_id={agent_id} session_id={session_id}"
        )
        return AnalysisInvocationRef(
            agent_id=agent_id, session_id=session_id, run_id=run_id,
            task_id=dispatch.get("task_id"),
            approval_policy="auto_all" if auto_approve else dispatch.get("approval_policy", "manual"),
        )

    # ------------------------------------------------------------------
    # run_analysis：后台执行
    # ------------------------------------------------------------------

    @classmethod
    async def run_analysis(
        cls,
        agent_id: str,
        session_id: str,
        bot: Nanobot,
        user_prompt: str,
        context: dict[str, Any],
        auto_approve: bool = False,
        *,
        run_id: str | None = None,
        worker_id: str | None = None,
        lease_token: str | None = None,
        initiator_user_id: str | None = None,
        persist_result: bool = True,
        raise_cancelled: bool = True,
        run_safe_mode: bool | None = None,
    ) -> AnalystRunOutcome:
        """后台任务：设 ContextVar → bot.run → 解析结果 → 写回会话 → 广播 SSE。"""
        safe_token = safe_mode.set(safe_mode.get() if run_safe_mode is None else run_safe_mode)
        journal = getattr(getattr(getattr(bot, "loop", None), "runner", None), "journal", None)
        if not isinstance(journal, RunJournal):
            journal = None
        token_completion = current_task_completion.set(journal.state.get("completion") if journal else None)
        token_agent = current_agent_id.set(agent_id)
        token_session = current_session_id.set(session_id)
        token_auto_approve = current_auto_approve_hitl.set(auto_approve)
        token_run = current_run_id.set(run_id)
        token_worker = current_run_worker_id.set(worker_id)
        token_lease = current_run_lease_token.set(lease_token)
        token_initiator = current_initiator_user_id.set(initiator_user_id)
        final_session_status = NanobotSessionStatusEnum.COMPLETED
        result_payload: dict | None = None
        error_message: str | None = None
        try:
            # SSE 优化：优先走 loop.process_direct（可开启流式回调）；不支持时回退到 bot.run
            content: str = ""
            tools_used: list[str] = []

            loop = getattr(bot, "loop", None)
            process_direct = getattr(loop, "process_direct", None) if loop is not None else None

            if (journal and journal.run.transfer) or asyncio.iscoroutinefunction(process_direct):
                first_delta = True

                async def _on_stream(delta: str) -> None:
                    """首段在下一轮事件循环优先发送，后续增量按时间和字符数合并。"""
                    nonlocal first_delta
                    if delta:
                        await cls.broadcast_sse(
                            agent_id, "stream", {"agent_id": agent_id, "session_id": session_id, "delta": delta},
                            first_delta=first_delta,
                        )
                        first_delta = False

                async def _on_stream_end(*, resuming: bool = False, **_kw: Any) -> None:
                    # stream_end 到来时把当前缓冲的 stream 合并块先落库（用于回放）
                    await cls._flush_stream_buffer(agent_id, session_id)
                    await cls.broadcast_sse(
                        agent_id,
                        "stream_end",
                        {
                            "agent_id": agent_id,
                            "session_id": session_id,
                            "resuming": bool(resuming),
                        },
                    )

                async def _on_progress(content_: str, *, tool_hint: bool = False) -> None:
                    await cls.broadcast_sse(
                        agent_id,
                        "progress",
                        {
                            "agent_id": agent_id,
                            "session_id": session_id,
                            "content": content_,
                            "tool_hint": bool(tool_hint),
                        },
                    )

                remaining = None
                if journal and "seconds" in journal.limits:
                    remaining = journal.limits["seconds"] - journal.prior
                    if remaining <= 0:
                        raise BudgetExceeded("本轮执行时间预算不足")
                deadline = asyncio.timeout(remaining)
                try:
                    async with deadline:
                        if journal and journal.run.transfer:
                            from app.service.analyst.knowledge import execute_transfer

                            return await execute_transfer(journal, loop.tools)
                        response = await process_direct(
                            user_prompt,
                            session_id=session_id,
                            channel="cli",
                            chat_id="direct",
                            on_progress=_on_progress,
                            on_stream=_on_stream,
                            on_reasoning_stream=None,
                            on_stream_end=_on_stream_end,
                        )
                except TimeoutError as exc:
                    if deadline.expired():
                        raise BudgetExceeded("本轮执行时间预算已耗尽") from exc
                    raise
                content = (getattr(response, "content", None) if response else None) or ""
                meta = getattr(response, "metadata", None) or {}
                if isinstance(meta, dict):
                    tools_used = list(meta.get("_tools_used") or [])
                    stop_reason_meta = meta.get("_stop_reason")
                else:
                    tools_used = []
                    stop_reason_meta = None
            else:
                run_result = await bot.run(user_prompt, session_id=session_id)
                content = (getattr(run_result, "content", None) if run_result else None) or ""
                tools_used = list(getattr(run_result, "tools_used", []) or [])
                stop_reason_meta = getattr(run_result, "stop_reason", None)

            stop_reason = AgentStopReasonEnum.coerce(stop_reason_meta)
            completion = get_current_task_completion()
            executor = getattr(getattr(loop, "runner", None), "tool_executor", None)
            final_session_status, result_payload, resolved_error = _resolve_run_outcome(
                content=content,
                tools_used=tools_used,
                stop_reason=stop_reason,
                completion=completion,
                write_outcome=getattr(executor, "write_outcome", None),
                formal=bool(journal and journal.run.task_id),
            )
            if resolved_error:
                error_message = resolved_error
        except RunSuspended:
            raise
        except BudgetExceeded as exc:
            error_message = str(exc)
            final_session_status, result_payload, _ = _resolve_run_outcome(
                content=error_message, tools_used=[], stop_reason=AgentStopReasonEnum.BUDGET_EXHAUSTED,
                completion=get_current_task_completion(),
                write_outcome=journal.executor.write_outcome if journal else None,
            )
            result_payload["failure_reason"] = error_message
            if journal:
                if journal.reserved:
                    journal.budget["billing_uncertain"] = True
                await journal.persist("budget_exhausted")
                result_payload["budget"] = journal.budget
        except asyncio.CancelledError:
            final_session_status = NanobotSessionStatusEnum.CANCELLED
            error_message = cls._cancel_reasons.get(session_id) or "任务被取消"
            if cls._cancel_reasons.get(session_id) == "pause":
                final_session_status = NanobotSessionStatusEnum.PAUSED
            logger.info(
                f"agent 任务取消: agent_id={agent_id} session_id={session_id} "
                f"reason={error_message}"
            )
            if raise_cancelled:
                raise
        except Exception as exc:  # noqa: BLE001 - 顶层兜底
            final_session_status = NanobotSessionStatusEnum.FAILED
            error_message = public_failure(exc)
            result_payload = None
            logger.error("分析任务执行异常，运行编号 {}，异常类型 {}", run_id, type(exc).__name__)
        finally:
            try:
                # run 结束前冲刷一次 stream 缓冲，保证回放不缺尾巴
                await cls._flush_stream_buffer(agent_id, session_id)
                if persist_result:
                    sess = await NanobotSessionModel.find_one({"_id": session_id})
                    if sess is not None:
                        sess.status = final_session_status
                        sess.result = result_payload or {"error": error_message}
                        sess.pending_approval = None
                        sess.error_message = error_message
                        sess.finished_at = datetime.now()
                        sess.updated_at = datetime.now()
                        await sess.save()
                    await cls.broadcast_sse(
                        agent_id,
                        "result",
                        {
                            "agent_id": agent_id,
                            "session_id": session_id,
                            "status": final_session_status.value,
                            "result": result_payload,
                            "error": error_message,
                        },
                    )
            finally:
                try:
                    await bot.close()
                except Exception:
                    logger.exception(f"关闭 bot 资源异常: agent_id={agent_id}")

                async with cls._bots_lock:
                    cls._bots.pop(session_id, None)
                async with cls._task_lock:
                    cls._running_tasks.pop(session_id, None)

                cls._cancel_reasons.pop(session_id, None)

                current_session_id.reset(token_session)
                current_agent_id.reset(token_agent)
                safe_mode.reset(safe_token)
                current_task_completion.reset(token_completion)
                current_auto_approve_hitl.reset(token_auto_approve)
                current_initiator_user_id.reset(token_initiator)
                current_run_lease_token.reset(token_lease)
                current_run_worker_id.reset(token_worker)
                current_run_id.reset(token_run)

        return AnalystRunOutcome(
            status=final_session_status,
            result=result_payload,
            error_message=error_message,
        )

    @classmethod
    async def finalize_persistent_run(
        cls,
        *,
        run_id: str,
        agent_id: str,
        session_id: str,
        outcome: AnalystRunOutcome,
    ) -> bool:
        """仅在会话仍指向该 Run 时写终态并发布结果事件。"""
        now = datetime.now()
        update = await NanobotSessionModel.get_motor_collection().update_one(
            {
                "_id": session_id,
                "agent_id": agent_id,
                "active_run_id": run_id,
            },
            {
                "$set": {
                    "active_run_id": None,
                    "last_run_id": run_id,
                    "active_run_lease_token": None,
                    "status": outcome.status.value,
                    "result": outcome.result or {"error": outcome.error_message},
                    "pending_approval": None,
                    "error_message": outcome.error_message,
                    "finished_at": now,
                    "updated_at": now,
                }
            },
        )
        from app.db.mongodb import get_mongodb

        db = get_mongodb()
        if db is not None:
            from app.service.analyst.investigation import project_task

            run = await db.nanobot_runs.find_one({"_id": run_id, "task_id": {"$type": "string"}})
            if run:
                await project_task(run)
        if update.matched_count != 1:
            if not await db.nanobot_sessions.find_one(
                {"_id": session_id, "last_run_id": run_id, "active_run_id": None}, {"_id": 1}
            ):
                await db.nanobot_runs.update_one({"_id": run_id, "active": False},
                                                 {"$set": {"projection_pending": False}})
                return False
        delivered = await cls.broadcast_sse(
            agent_id,
            "result",
            {
                "agent_id": agent_id,
                "session_id": session_id,
                "run_id": run_id,
                "status": outcome.status.value,
                "result": outcome.result,
                "error": outcome.error_message,
            },
        )
        if delivered is not False:
            await db.nanobot_runs.update_one({"_id": run_id, "active": False}, {"$set": {"projection_pending": False}})
        return True

    # ------------------------------------------------------------------
    # 取消 / 暂停
    # ------------------------------------------------------------------

    @classmethod
    async def cancel_agent(
        cls, agent_id: str, session_id: str, *, reason: str = "cancel", expected_run_id: str | None = None
    ) -> bool:
        """持久化取消意图；任意 API 实例都可取消由其他 Worker 执行的 Run。"""
        session_id = str(session_id or "").strip()
        if not session_id:
            return False
        sess = await NanobotSessionModel.find_one({"_id": session_id, **session_filter()})
        if sess is None or sess.agent_id != agent_id:
            return False
        if expected_run_id and sess.active_run_id != expected_run_id:
            return False
        if sess.active_run_id:
            desired_state = (
                NanobotRunDesiredStateEnum.PAUSED
                if reason == "pause"
                else NanobotRunDesiredStateEnum.CANCELLED
            )
            run = await AnalystRuntimeStore.request_session_stop(
                agent_id=agent_id,
                expected_run_id=sess.active_run_id,
                session_id=session_id,
                desired_state=desired_state,
                reason=reason,
            )
            if run is None:
                return False
            if not run.active:
                outcome = AnalystRunOutcome(
                    status=(
                        NanobotSessionStatusEnum.PAUSED
                        if desired_state == NanobotRunDesiredStateEnum.PAUSED
                        else NanobotSessionStatusEnum.CANCELLED
                    ),
                    result=None,
                    error_message=reason,
                )
                await AnalystApprovalStore.cancel_pending_for_run(run.id, reason)
                await cls.finalize_persistent_run(
                    run_id=run.id,
                    agent_id=agent_id,
                    session_id=session_id,
                    outcome=outcome,
                )
            return True

        # 兼容尚未迁移的进程内旧会话；新投递不会进入此分支。
        async with cls._task_lock:
            task = cls._running_tasks.get(session_id)
        if task is None or task.done():
            return False
        cls._cancel_reasons[session_id] = reason
        task.cancel()
        return True

    @staticmethod
    def _parse_run_task_agent_id(task: asyncio.Task, session_id: str) -> str | None:
        name = task.get_name() if hasattr(task, "get_name") else ""
        prefix = "analyst-run:"
        suffix = f":{session_id}"
        if not name.startswith(prefix) or not name.endswith(suffix):
            return None
        agent_id = name[len(prefix) : -len(suffix)]
        return agent_id or None

    @classmethod
    async def _cancel_orphan_run_task(cls, session_id: str) -> None:
        async with cls._task_lock:
            task = cls._running_tasks.get(session_id)
        if task is None or task.done():
            return
        cls._cancel_reasons[session_id] = "shutdown"
        task.cancel()

    @classmethod
    async def shutdown_running_agents(cls, *, timeout: float | None = None) -> None:
        """进程退出时取消所有后台 run_analysis，并在有界时间内等待收尾。"""

        raw_timeout = (
            settings.NANOBOT_SHUTDOWN_TIMEOUT_S if timeout is None else timeout
        )
        wait_timeout = max(1.0, float(raw_timeout)) if raw_timeout else 1.0

        async with cls._task_lock:
            snapshot = list(cls._running_tasks.items())

        for session_id, task in snapshot:
            if task.done():
                continue
            agent_id: str | None = None
            async with cls._bots_lock:
                bot = cls._bots.get(session_id)
            if bot is not None:
                agent_id = bot.agent_id

            if not agent_id:
                agent_id = cls._parse_run_task_agent_id(task, session_id)

            cancelled = False
            if agent_id:
                cancelled = await cls.cancel_agent(
                    agent_id, session_id, reason="shutdown"
                )
            if not cancelled:
                await cls._cancel_orphan_run_task(session_id)

        async with cls._task_lock:
            pending = [t for t in cls._running_tasks.values() if not t.done()]

        if pending:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*pending, return_exceptions=True),
                    timeout=wait_timeout,
                )
            except asyncio.TimeoutError:
                still_running = sum(1 for t in pending if not t.done())
                logger.warning(
                    "关闭分析引擎超时: 仍有 {} 个任务未完成 (timeout={}s)",
                    still_running,
                    wait_timeout,
                )
