"""modify_entity 业务工具。"""

from __future__ import annotations

from typing import Any

from app.service.analyst.context import get_current_initiator_user_id
from app.service.analyst.execution import current_invocation
from app.service.analyst.utils import entity_modify
from app.service.nanobot.agent.tools.result import ToolResult

from app.schemas.constants import EntityType
from app.service.analyst.context import get_current_session_id
from app.service.analyst.tools._context import require_agent_id
from app.service.nanobot.agent.tools.base import Tool, tool_parameters




@tool_parameters({
    "type": "object",
    "properties": {
        "entity_type": {
            "type": "string",
            "enum": [e.value for e in EntityType],
            "description": "待修改的实体类型",
        },
        "entity_uuid": {
            "type": "string",
            "description": "待修改的实体 UUID",
            "minLength": 1,
        },
        "modifications": {
            "type": "array",
            "description": "要应用的字段修改列表",
            "items": {
                "type": "object",
                "properties": {
                    "field": {"type": "string", "enum": sorted(entity_modify.FIELDS | {"safe_raw_content"}), "description": "允许修改的字段路径"},
                    "action": {
                        "type": "string",
                        "enum": ["set", "append", "remove"],
                        "description": "set 设置数组或 null，append 追加字符串，remove 传入字符串移除元素，省略 value 删除字段。安全正文仅允许单独 set",
                    },
                    "value": {"description": "新值（action=set/append 时必填）"},
                },
                "required": ["field", "action"],
            },
            "minItems": 1,
        },
        "reason": {
            "type": "string",
            "description": "本次修改的说明，会展示给审批人",
            "minLength": 1,
        },
    },
    "required": ["entity_type", "entity_uuid", "modifications", "reason"],
    "additionalProperties": False,
})
class ModifyEntityTool(Tool):
    """对实体发起修改，经 HITL 人工审批后生效。握手见 `HitlService.request_approval`。"""

    @property
    def name(self) -> str:
        return "modify_entity"

    @property
    def description(self) -> str:
        return "对指定实体发起修改，会经过人工审批后再生效。"

    @property
    def exclusive(self) -> bool:
        return True

    async def execute(self, **kwargs: Any) -> ToolResult:
        """审批仅绑定本次服务端读取的版本、差异和具体操作。"""
        from app.schemas.agent.hitl import HitlSource
        from app.service.analyst.hitl import HitlService

        agent_id = require_agent_id()
        session_id = get_current_session_id()
        operator = get_current_initiator_user_id()
        invocation = current_invocation.get()
        if not session_id or not operator or not invocation:
            return ToolResult("failed", message="缺少已验证的执行上下文", error_code="no_context")
        try:
            payload = await entity_modify.preview_entity(**kwargs)
        except ValueError as exc:
            return ToolResult("failed", message=str(exc), error_code="invalid_preview")
        outcome = await HitlService.request_approval(
            agent_id, session_id, HitlSource.TOOL_MODIFY_ENTITY, payload
        )
        if outcome.rejections or not outcome.approved:
            return ToolResult(
                "rejected", message="修改被拒绝：" + ("；".join(outcome.rejections) or "未获得批准"),
                error_code="approval_rejected",
            )
        return await entity_modify.commit_entity(payload, operator, invocation.operation_id)
