"""执行结果必须与工具实际结果、任务终态一致。"""

from unittest.mock import AsyncMock

import pytest

from app.schemas.constants import AgentStopReasonEnum, NanobotSessionStatusEnum
from app.service.analyst.service import _resolve_run_outcome
from app.service.nanobot.agent.runner import AgentRunner, AgentRunSpec
from app.service.nanobot.agent.tools.registry import ToolRegistry
from app.service.nanobot.providers.base import ToolCallRequest


@pytest.mark.parametrize(
    ("name", "value", "expected"),
    [
        ("modify_entity", "[错误] 应用修改失败: 模拟写入失败", "failed"),
        ("modify_entity", "修改被拒绝：缺少依据", "rejected"),
        ("wiki_edit", "Error: 无权限", "failed"),
        ("evidence_save", '{"ok":false,"error":{"code":"approval_rejected"}}', "rejected"),
        ("evidence_read", '{"ok":false,"error":{"code":"invalid_input"}}', "failed"),
        ("get_entity", '{"title":"错误分析","ok":false}', "success"),
        ("web_fetch", '{"error":"访问失败"}', "failed"),
        ("get_entity", "正常正文中包含 Error: 示例", "success"),
    ],
)
async def test_runner_classifies_tool_receipt(name, value, expected):
    """覆盖旧文案和业务回执，避免对正常正文做关键字匹配。"""
    tools = ToolRegistry()
    tool = AsyncMock()
    tool.name = name
    tool.read_only = name in {"get_entity", "evidence_read", "web_fetch"}
    tool.execute.return_value = value
    tools.prepare_call = lambda *_: (tool, {}, None)
    spec = AgentRunSpec([], tools, "测试", 1, 1000)
    from app.service.analyst.execution import AnalystToolExecutor

    runner = AgentRunner(None)
    runner.tool_executor = AnalystToolExecutor()
    _, event, _ = await runner._run_tool(
        spec, ToolCallRequest("call", name, {}), {}
    )
    assert event["status"] == ("ok" if expected == "success" else "error")
    assert event["outcome"] == expected


@pytest.mark.parametrize(
    "stop",
    [AgentStopReasonEnum.MAX_ITERATIONS, AgentStopReasonEnum.EMPTY_FINAL_RESPONSE],
)
def test_incomplete_is_not_success(stop):
    """终止提示不能当作已交付成果。"""
    status, result, error = _resolve_run_outcome(
        content="尚未完成", tools_used=[], stop_reason=stop, completion=None
    )
    assert status == NanobotSessionStatusEnum.FAILED
    assert result["success"] is False and result["task_outcome"] == "incomplete"
    assert error and result["stop_reason"] == stop.value


@pytest.mark.parametrize("available", [True, False])
async def test_unprepared_write_prevents_claim_of_success(available):
    """业务写入在参数校验、授权筛选阶段被阻止，模型不能自行报告成功。"""
    from app.service.analyst.execution import AnalystToolExecutor

    tools = ToolRegistry()
    if available:
        tools.prepare_call = lambda *_: (None, {}, "参数无效")
    runner = AgentRunner(None)
    runner.tool_executor = AnalystToolExecutor()
    spec = AgentRunSpec([], tools, "测试", 1, 1000)
    _, event, _ = await runner._run_tool(spec, ToolCallRequest("call", "wiki_edit", {}), {})
    assert event["outcome"] == "failed" and runner.tool_executor.write_outcome == "failed"
    status, result, _ = _resolve_run_outcome(
        content="已完成修改", tools_used=["wiki_edit"], stop_reason=AgentStopReasonEnum.COMPLETED,
        completion=None, write_outcome=runner.tool_executor.write_outcome,
    )
    assert status == NanobotSessionStatusEnum.FAILED and not result["success"]
    runner.tool_executor.record_outcome("wiki_create", "unknown")
    runner.tool_executor.record_outcome("wiki_edit", "failed")
    assert runner.tool_executor.write_outcome == "unknown"
