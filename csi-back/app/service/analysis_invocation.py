from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field
from app.schemas.agent.agent import AnalysisInvocationRef
from app.schemas.agent.investigation import RequestMode
from app.service.analyst.investigation import filter_task_links, find_dispatch, prepare_investigation
from pymongo.errors import DuplicateKeyError

from app.models.agent.configs import AgentPromptTemplateModel
from app.models.agent.nanobot import NanobotAgentModel, NanobotSessionModel
from app.models.agent.runtime import NanobotRunModel
from app.schemas.agent.nanobot_agent import AgentServiceError
from app.service.analyst.access import can_read_material, session_filter, workspace_filter
from app.service.analyst.service import AnalystService
from app.utils.jinja_injection import merge_rendered_user_prompts, render_user_prompt
import app.utils.status_codes as status_codes


class AnalysisInvocationRequest(RequestMode):
    """分析调用门面请求。"""

    agent_id: str
    user_prompt: str | None = None
    injection_param: dict[str, Any] = Field(default_factory=dict)
    merge_user_prompts: bool = False
    auto_approve: bool = False
    approval_policy: Literal["manual", "auto_readonly", "auto_all"] | None = None
    initiator_user_id: str | None = None
    session_id: str | None = None


class AnalysisInvocationOutcome(BaseModel):
    """分析运行持久化结果。"""

    status: Literal[
        "queued",
        "running",
        "awaiting_approval",
        "completed",
        "failed",
        "cancelled",
        "paused",
        "interrupted",
    ]
    task_id: str | None = None
    generation: int = 0
    previous_run_id: str | None = None
    snapshot: dict = Field(default_factory=dict)
    budget: dict = Field(default_factory=dict)
    result: dict[str, Any] | None = None
    error_message: str | None = None
    pending_approval: dict[str, Any] | None = None


class AnalysisInvocationService:
    """供 Agent API 使用的分析应用层门面。"""

    @staticmethod
    async def submit(
        request: AnalysisInvocationRequest,
    ) -> AnalysisInvocationRef:
        """准备提示词并持久化投递分析Run。"""
        injection_param = {
            key: value for key, value in request.injection_param.items()
            if key not in {"user_id", "initiator_user_id", "workspace_id", "permissions", "safe_mode",
                           "run_id", "session_id", "task_id", "approval_policy", "auto_approve", "source"}
        }
        if request.session_id is not None and (
            not request.session_id.strip() or not (request.user_prompt or "").strip()
        ):
            raise AgentServiceError(status_codes.INVALID_ARGUMENT, "续聊需要会话编号和非空用户消息")
        request_user_prompt = str(request.user_prompt or "").strip()
        if request.merge_user_prompts:
            if not request_user_prompt:
                raise AgentServiceError(
                    status_codes.INVALID_ARGUMENT,
                    "merge_user_prompts 启用时 user_prompt 不能为空",
                )
            template_prompt = await AnalysisInvocationService._template_prompt(
                request.agent_id
            )
            rendered_template = render_user_prompt(
                template_prompt,
                injection_param,
            ).strip()
            rendered_request = render_user_prompt(
                request_user_prompt,
                injection_param,
            ).strip()
            if not rendered_template:
                raise AgentServiceError(
                    status_codes.INVALID_ARGUMENT,
                    "提示词模板 user_prompt 渲染后为空",
                )
            if not rendered_request:
                raise AgentServiceError(
                    status_codes.INVALID_ARGUMENT,
                    "用户提示词渲染后为空",
                )
            final_user_prompt = merge_rendered_user_prompts(
                rendered_template,
                rendered_request,
            )
        else:
            raw_user_prompt = request_user_prompt or await (
                AnalysisInvocationService._template_prompt(request.agent_id)
            )
            final_user_prompt = render_user_prompt(
                raw_user_prompt,
                injection_param,
            ).strip()
            if not final_user_prompt:
                raise AgentServiceError(
                    status_codes.INVALID_ARGUMENT,
                    "用户提示词为空，且模板渲染后仍为空",
                )

        start_kwargs = {
            "agent_id": request.agent_id,
            "user_prompt": final_user_prompt,
            "context": injection_param,
            "auto_approve": (
                request.approval_policy == "auto_all" if request.approval_policy else request.auto_approve
            ),
            "initiator_user_id": request.initiator_user_id,
        }
        from app.service.analyst.access import scope

        if (request.mode == "formal" or request.task_id or request.task or request.previous_run_id
                or request.request_id or request.budget_limits or scope.get()):
            previous = await prepare_investigation(request, start_kwargs)
            if previous:
                return previous
        if request.approval_policy == "auto_readonly":
            start_kwargs.setdefault("dispatch", {})["approval_policy"] = "auto_readonly"
        try:
            if request.session_id:
                ref = await AnalystService.send_message(session_id=request.session_id, **start_kwargs)
            else:
                ref = await AnalystService.start_agent(**start_kwargs)
        except (DuplicateKeyError, AgentServiceError):
            previous = await find_dispatch(start_kwargs.get("dispatch", {}), wait=True)
            if previous:
                return previous
            raise
        return ref

    @staticmethod
    async def get_outcome(
        ref: AnalysisInvocationRef,
    ) -> AnalysisInvocationOutcome | None:
        """读取持久化Run状态用于事件漏失后的对账。"""
        session = await NanobotSessionModel.find_one(
            {"_id": ref.session_id, "agent_id": ref.agent_id, **session_filter(require_read=True)}
        )
        if session is None or not await can_read_material(session):
            return None
        query = {"session_id": ref.session_id, "agent_id": ref.agent_id}
        if ref.run_id:
            run = await NanobotRunModel.find_one({"_id": ref.run_id, **query})
        else:
            run = await NanobotRunModel.find(query).sort("-generation").first_or_none()
        if run is None:
            return None
        links = {"previous_run_id": getattr(run, "previous_run_id", None)}
        if links["previous_run_id"]:
            await filter_task_links([], [links])
        return AnalysisInvocationOutcome(
            status=run.status.value,
            task_id=getattr(run, "task_id", None), generation=getattr(run, "generation", 0),
            previous_run_id=links.get("previous_run_id"),
            snapshot=getattr(run, "snapshot", {}), budget=getattr(run, "budget", {}),
            result=run.result,
            error_message=run.error_message,
            pending_approval=(
                session.pending_approval
                if session.active_run_id == run.id and isinstance(session.pending_approval, dict)
                else None
            ),
        )

    @staticmethod
    async def cancel(ref: AnalysisInvocationRef, reason: str) -> bool:
        """持久化取消分析Run。"""
        return await AnalystService.cancel_agent(
            ref.agent_id,
            ref.session_id,
            reason=reason, expected_run_id=ref.run_id,
        )

    @staticmethod
    async def _template_prompt(agent_id: str) -> str:
        """读取Agent绑定的默认用户提示词。"""
        agent = await NanobotAgentModel.find_one({"_id": agent_id, **workspace_filter("workspace_id")})
        if not agent:
            raise AgentServiceError(
                status_codes.NOT_FOUND_AGENT,
                f"Agent 不存在: {agent_id}",
            )
        template = await AgentPromptTemplateModel.find_one(
            {"_id": agent.prompt_template_id}
        )
        if not template:
            raise AgentServiceError(
                status_codes.NOT_FOUND_TEMPLATE,
                f"Agent 绑定的提示词模板不存在: {agent.prompt_template_id}",
            )
        prompt = str(template.user_prompt or "").strip()
        if not prompt:
            raise AgentServiceError(
                status_codes.INVALID_ARGUMENT,
                "该 Agent 的提示词模板默认 user_prompt 为空",
                data={"prompt_template_id": agent.prompt_template_id},
            )
        return prompt
