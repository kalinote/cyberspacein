import asyncio
import json
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from loguru import logger

from app.models.agent.configs import AgentPromptTemplateModel  # noqa: F401
from app.models.agent.nanobot import NanobotAgentModel  # noqa: F401
from app.schemas.agent.agent import (
    AgentRuntimeRequestSchema,
    ApproveRequestSchema,
    CancelAgentRequestSchema,
    CancelAgentResponseSchema,
    SendAgentMessageResponseSchema,
    StartAgentResponseSchema,
)
from app.schemas.agent.nanobot_agent import AgentServiceError
from app.schemas.agent.investigation import RequestMode
from app.schemas.response import ApiResponseSchema
from app.service.analyst.service import AnalystService
from app.service.analyst.access import MATERIAL_FIELDS, AnalysisScope, can_read_material, session_filter, scope
from app.service.auth.session import authenticate_access_token
from app.db.mongodb import get_mongodb
from app.core.exceptions import ApiException
from app.service.analysis_invocation import (
    AnalysisInvocationRequest,
    AnalysisInvocationRef,
    AnalysisInvocationService,
)
import app.utils.status_codes as status_codes

logger = logger.bind(name=__name__)

router = APIRouter()


@router.get("/artifacts/{artifact_id}")
async def read_artifact(
    artifact_id: str, request: Request, run_id: str, offset: int = Query(0, ge=0),
    limit: int = Query(4096, ge=1, le=8192),
):
    """读取有权访问的分析附件片段。"""
    from app.service.analyst.artifacts import read_text

    return ApiResponseSchema.success(await read_text(
        artifact_id, run_id, request.state.auth_context.user.id, offset, limit
    ))


@router.post(
    "/start",
    response_model=ApiResponseSchema[StartAgentResponseSchema],
    summary="启动分析引擎",
    description=(
        "成功时返回 `data.session_id`。后续 SSE `/agent/status` 会收到 `user_message`（首轮用户输入）与 `status` 等事件；"
        "取消与审批接口均须携带同一 `session_id`。"
        "自动执行需发起人及工作区共同授权，仅本轮有效。"
        "请求体 `merge_user_prompts=true` 时，将提示词模板 user_prompt（前）与请求 user_prompt（后）分别 Jinja 渲染后合并，"
        "两段之间空一行，且请求 `user_prompt` 必填。"
        "当环境变量 `NANOBOT_AGENT_MAX_PARALLEL_SESSIONS` 大于 0 且该 Agent 的持久化活动 Run 已占满原子槽位时，"
        "返回 HTTP 200 且业务码为冲突态（`CONFLICT_STATE`），不会在库中新建本会话。"
    ),
)
async def start_agent(data: AgentRuntimeRequestSchema, request: Request):
    try:
        ref = await AnalysisInvocationService.submit(
            AnalysisInvocationRequest(
                **data.model_dump(include=set(RequestMode.model_fields)),
                agent_id=data.agent_id,
                user_prompt=data.user_prompt,
                injection_param=dict(data.injection_param),
                merge_user_prompts=data.merge_user_prompts,
                auto_approve=data.auto_approve, approval_policy=data.approval_policy,
                initiator_user_id=getattr(
                    getattr(
                        getattr(request.state, "auth_context", None),
                        "user",
                        None,
                    ),
                    "id",
                    None,
                ),
            )
        )
    except AgentServiceError as exc:
        return ApiResponseSchema.error(code=exc.code, message=exc.message, data=exc.data)
    return ApiResponseSchema.success(
        data=StartAgentResponseSchema(**ref.model_dump())
    )


@router.post(
    "/message",
    response_model=ApiResponseSchema[SendAgentMessageResponseSchema],
    summary="向已结束会话提交续聊消息",
    description=(
        "仅当会话状态为 `completed`、`failed` 或 `cancelled` 时可提交；"
        "`running`、`awaiting_approval`、`paused` 等状态返回冲突错误。"
        "成功后会话重新进入 `running`，并通过 SSE 推送 `user_message`（用户本轮输入）与 `status`；"
        "后续仍通过 `/agent/status` 订阅其它事件。"
        "自动执行需发起人及工作区共同授权，仅本轮有效。"
    ),
)
async def send_agent_message(data: AgentRuntimeRequestSchema, request: Request):
    try:
        ref = await AnalysisInvocationService.submit(AnalysisInvocationRequest(
            **data.model_dump(include=set(RequestMode.model_fields)),
            agent_id=data.agent_id, session_id=(data.session_id or "").strip(), user_prompt=data.user_prompt,
            injection_param=data.injection_param, auto_approve=data.auto_approve, approval_policy=data.approval_policy,
            initiator_user_id=getattr(getattr(getattr(request.state, "auth_context", None), "user", None), "id", None),
        ))
    except AgentServiceError as exc:
        return ApiResponseSchema.error(code=exc.code, message=exc.message, data=exc.data)
    return ApiResponseSchema.success(
        data=SendAgentMessageResponseSchema(**ref.model_dump())
    )

@router.get(
    "/status",
    summary="订阅指定会话的状态事件流（SSE）",
    description=(
        "默认全量回放历史事件后持续推送实时事件。"
        "可选 `limit`/`offset` 仅影响历史回放：`limit` 限制回放条数（从最新起算），"
        "`offset` 从最新事件起跳过条数；实时新事件不受分页参数影响。"
    ),
)
async def get_agent_status(
    request: Request,
    agent_id: str = Query(..., description="分析引擎ID"),
    session_id: str = Query(..., description="会话ID"),
    limit: Annotated[int | None, Query(ge=1, description="回放条数上限")] = None,
    offset: Annotated[int, Query(ge=0, description="旧版回放偏移")] = 0,
    cursor: bool = False,
    after_seq: Annotated[int | None, Query(ge=0)] = None,
    before_seq: Annotated[int | None, Query(ge=1)] = None,
    through_seq: Annotated[int | None, Query(ge=0)] = None,
):
    headers = getattr(request, "headers", {})
    last = headers.get("last-event-id") or headers.get("Last-Event-ID")
    if after_seq is None and last:
        if not last.isascii() or not last.isdecimal() or len(last) > 18:
            return JSONResponse(ApiResponseSchema.error(status_codes.INVALID_ARGUMENT, "事件游标无效").model_dump())
        after_seq = int(last)
    cursor = cursor or after_seq is not None or before_seq is not None
    extra = dict(cursor_mode=True, after_seq=after_seq, before_seq=before_seq, through_seq=through_seq) if cursor else {}
    actor = scope.get()
    credential = headers.get("authorization", "").partition(" ")[2]
    try:
        queue = await AnalystService.subscribe(agent_id, session_id, limit=limit, offset=offset, **extra)
    except AgentServiceError as exc:
        return JSONResponse(
            status_code=200,
            content=ApiResponseSchema.error(
                code=exc.code,
                message=exc.message,
                data=exc.data,
            ).model_dump(),
        )

    async def event_stream():
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    payload = None
                if actor:
                    try:
                        auth = await authenticate_access_token(credential)
                        current = await AnalysisScope.load(auth.user)
                        check_sources = not payload or payload.get("event") in {
                            "approval_required", "snapshot", "result", "report", "task_submitted", "user_message",
                        }
                        session = await get_mongodb().nanobot_sessions.find_one({
                            "_id": session_id, "agent_id": agent_id, **session_filter(actor=current, require_read=True)
                        }, MATERIAL_FIELDS if check_sources else {"_id": 1})
                        allowed = current.user_id == actor.user_id and session and (
                            not check_sources or await can_read_material(session, current)
                        )
                    except ApiException:
                        allowed = False
                    if not allowed:
                        yield 'event: access_revoked\ndata: {}\n\n'
                        break
                if payload is None:
                    yield ": keep-alive\n\n"
                    continue
                event = payload.get("event", "message")
                data_str = json.dumps(payload.get("data"), ensure_ascii=False, default=str)
                event_id = payload.get("id")
                if event_id is not None:
                    yield f"id: {event_id}\nevent: {event}\ndata: {data_str}\n\n"
                else:
                    yield f"event: {event}\ndata: {data_str}\n\n"
                if event == "resync" or (event == "replay_end" and before_seq is not None):
                    break
        finally:
            await AnalystService.unsubscribe(agent_id, session_id, queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            **({"X-Analysis-Cursor": "1"} if cursor else {}),
        },
    )


@router.post("/approve", response_model=ApiResponseSchema[Any], summary="提交行为批准")
async def approve_agent(data: ApproveRequestSchema, request: Request):
    try:
        await AnalystService.submit_approval(
            data.agent_id,
            data.session_id,
            data.approval_request_id,
            data.decisions,
            resolver_user_id=getattr(
                getattr(getattr(request.state, "auth_context", None), "user", None),
                "id",
                None,
            ),
        )
    except AgentServiceError as exc:
        return ApiResponseSchema.error(code=exc.code, message=exc.message, data=exc.data)
    return ApiResponseSchema.success(data=None, message="批准决策已提交")


@router.post(
    "/cancel",
    response_model=ApiResponseSchema[CancelAgentResponseSchema],
    summary="取消正在运行的分析引擎",
)
async def cancel_agent(data: CancelAgentRequestSchema):
    ref = AnalysisInvocationRef(agent_id=data.agent_id, session_id=data.session_id, run_id=data.run_id)
    cancelled = await AnalysisInvocationService.cancel(ref, data.reason)
    return ApiResponseSchema.success(
        data=CancelAgentResponseSchema(agent_id=data.agent_id, cancelled=cancelled),
        message="取消请求已发送" if cancelled else "该 Agent 当前没有正在运行的任务",
    )


@router.get("/runs/{run_id}")
async def analysis_run(
    run_id: str, agent_id: str, session_id: str, include_receipts: bool = False,
    receipt_page: Annotated[int, Query(ge=1, le=10000)] = 1,
    operation_id: Annotated[str | None, Query(min_length=1, max_length=512)] = None,
):
    """按会话和运行查询结果，可附带分页的业务操作摘要，不返回写入参数和租约。"""
    ref = AnalysisInvocationRef(run_id=run_id, session_id=session_id, agent_id=agent_id)
    outcome = await AnalysisInvocationService.get_outcome(ref)
    if outcome is None:
        return ApiResponseSchema.error(status_codes.NOT_FOUND_AGENT, "运行不存在")
    result = {"run_id": run_id, **outcome.model_dump()}
    if include_receipts or operation_id:
        query = {"run_id": run_id, "agent_id": agent_id, "session_id": session_id}
        if operation_id:
            query["operation_id"] = operation_id
        fields = {key: 1 for key in ("operation_id", "tool_name", "status", "outcome", "revision",
                                     "started_at", "finished_at", "reconciled_at")}
        rows = await get_mongodb().nanobot_tool_executions.find(query, {"_id": 0, **fields}).sort(
            [("started_at", 1), ("_id", 1)]
        ).skip((receipt_page - 1) * 50).limit(51).to_list(None)
        result.update(receipts=rows[:50], more_receipts=len(rows) > 50)
    return ApiResponseSchema.success(result)


@router.post("/pause")
async def pause_run(data: AnalysisInvocationRef):
    """只在具备可恢复检查点时接受暂停。"""
    if not data.run_id or not await AnalysisInvocationService.cancel(data, "pause"):
        return ApiResponseSchema.error(status_codes.CONFLICT_STATE, "当前运行不可暂停")
    return ApiResponseSchema.success({"run_id": data.run_id, "requested": True})


@router.post("/resume")
async def resume_run(data: AnalysisInvocationRef):
    """按原 Run 和代次恢复，不生成新的会话输入。"""
    from app.service.analyst.access import authorize_run, session_filter
    from app.service.analyst.hitl import HitlService
    from app.service.analyst.runtime_store import AnalystRuntimeStore
    from app.models.agent.nanobot import NanobotSessionModel

    session = await NanobotSessionModel.find_one(
        {"_id": data.session_id, "agent_id": data.agent_id, "active_run_id": data.run_id, **session_filter()}
    )
    run = await AnalystRuntimeStore.get(data.run_id) if data.run_id and session else None
    if (not run or run.status.value != "paused" or run.session_id != data.session_id
            or run.agent_id != data.agent_id or run.generation != session.run_generation):
        return ApiResponseSchema.error(status_codes.CONFLICT_STATE, "运行不可恢复")
    await authorize_run(run.initiator_user_id, run.session_id, run.workspace_id)
    if not await HitlService.requeue(run):
        return ApiResponseSchema.error(status_codes.CONFLICT_STATE, "运行状态已改变")
    return ApiResponseSchema.success({"run_id": run.id, "status": "queued"})
