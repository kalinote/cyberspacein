"""submit_task_result 业务工具（分析会话固定注册）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pymongo import ReturnDocument
from pydantic import ValidationError

from app.core.exceptions import BadRequestException
from app.service.analyst.execution import current_invocation
from app.service.nanobot.agent.tools.result import ToolResult

from app.models.agent.nanobot import NanobotSessionModel
from app.schemas.agent.result import (
    SUBMIT_TASK_RESULT_TOOL_NAME,
    SubmitTaskResultParams,
    TaskSubmissionRecordSchema,
)
from app.utils.id_lib import generate_id
from app.service.analyst.context import (
    current_task_completion,
    get_current_agent_id,
    get_current_run_id,
    get_current_run_lease_token,
    get_current_session_id,
)
from app.service.analyst.tools._context import require_agent_id
from app.service.nanobot.agent.tools.base import Tool, tool_parameters


@tool_parameters({
    "type": "object",
    "properties": {
        "purpose": {"type": "string", "enum": ["intermediate", "final"], "description": "阶段发现或最终成果"},
        "success": {"type": "boolean", "description": "是否达成任务目标"},
        "failure_reason": {
            "type": ["string", "null"],
            "description": "失败原因；success 为 true 时用 null",
        },
        "short_summary": {"type": "string", "description": "简短摘要"},
        "payload": {
            "type": "object",
            "description": "完整结构化业务结果",
            "additionalProperties": True,
        },
    },
    "required": ["success", "short_summary"],
    "additionalProperties": False,
})
class SubmitTaskResultTool(Tool):
    """提交机读任务结果。"""

    formal = False

    @property
    def name(self) -> str:
        return SUBMIT_TASK_RESULT_TOOL_NAME

    @property
    def description(self) -> str:
        return (
            "记录一段可交付工作的机读结果（success、failure_reason、short_summary、payload）。"
            "在子任务完成、明确失败或需要固化业务结果时调用；简单问答或任务未完成时不必调用。"
        )

    @property
    def exclusive(self) -> bool:
        return self.formal

    async def execute(self, **kwargs: Any) -> str | ToolResult:
        require_agent_id()
        try:
            params = SubmitTaskResultParams.model_validate(kwargs)
        except ValidationError:
            return ToolResult("failed", message="请填写有效的提交内容和失败原因", error_code="invalid_submission")

        agent_id = get_current_agent_id() or ""
        session_id = get_current_session_id() or ""
        invocation = current_invocation.get()
        identity = invocation.operation_id if invocation else datetime.now().isoformat()
        submission_id = generate_id(f"submission:{session_id}:{identity}")
        record = TaskSubmissionRecordSchema.from_submit_params(submission_id, params)
        record.run_id = get_current_run_id()
        if self.formal and params.success:
            from app.service.analyst.reports import create_draft, report_summary

            if not params.short_summary.strip():
                return ToolResult("failed", message="请提供摘要", error_code="invalid_summary", retryable=True)
            if params.purpose == "intermediate":
                payload = params.payload
                if (payload.get("type") != "finding" or payload.get("version") != 1
                        or not isinstance(payload.get("finding"), str) or not payload["finding"].strip()):
                    return ToolResult("failed", message="阶段记录须提供 type=finding、version=1、finding 正文",
                                      error_code="invalid_finding", retryable=True)
            else:
                record.short_summary = report_summary(record.short_summary)
                summary = record.payload.get("summary")
                if isinstance(summary, str):
                    record.payload["summary"] = report_summary(summary)
                if not record.short_summary or record.payload.get("summary") == "":
                    return ToolResult("failed", message="请在 short_summary 和 summary 中填写调查发现，省略报告审核与发布进度",
                                      error_code="invalid_summary", retryable=True)
                try:
                    record.report_id = await create_draft(record.model_dump())
                except ValidationError as exc:
                    problems = []
                    for error in exc.errors(include_input=False, include_url=False)[:8]:
                        field = ".".join(map(str, error["loc"]))
                        detail = "缺少字段" if error["type"] == "missing" else error["msg"]
                        problems.append(f"{field} {detail}")
                    return ToolResult("failed", message="请修正报告字段 " + "，".join(problems),
                                      error_code="invalid_report", retryable=True)
                except BadRequestException as exc:
                    return ToolResult("failed", message=exc.message, error_code="invalid_reference", retryable=True)
        record_dict = record.model_dump()

        if session_id:
            query: dict = {"_id": session_id}
            run_id = get_current_run_id()
            if run_id:
                query["active_run_id"] = run_id
                query["active_run_lease_token"] = get_current_run_lease_token()
            updated = await NanobotSessionModel.get_motor_collection().find_one_and_update(
                query,
                {
                    "$push": {"task_submissions": record_dict},
                    "$set": {"updated_at": datetime.now()},
                },
                return_document=ReturnDocument.AFTER,
            )
            if updated is None:
                return "Error: 当前会话已结束或 Worker 已失去租约，结果未记录"
            submission_index = len(updated.get("task_submissions") or []) - 1
        else:
            submission_index = 0
        await project_submission(agent_id, session_id, submission_index, record_dict)
        return (
            "任务机读结果已记录。可继续对话、处理下一子任务，或用 Markdown 向用户说明。"
        )


async def project_submission(agent_id: str, session_id: str, index: int, record: dict) -> None:
    """在首次提交和回执重放时恢复本轮状态，同一提交号只展示一次。"""
    from app.service.analyst.service import AnalystService

    previous = current_task_completion.get()
    if not previous or previous.get("purpose") == "intermediate" or record["purpose"] == "final":
        current_task_completion.set(record)
    await AnalystService.broadcast_sse(
        agent_id,
        "task_submitted",
        {
            "agent_id": agent_id, "session_id": session_id, "submission_id": record["id"],
            "run_id": record.get("run_id"), "report_id": record.get("report_id"), "purpose": record["purpose"],
            "index": index, "success": record["success"], "short_summary": (record.get("short_summary") or "")[:500],
        },
    )
