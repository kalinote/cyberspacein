"""验证不可用的回执、竞争决定和旧协议边界。"""

import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from app.schemas.agent.nanobot_agent import AgentServiceError
from app.service.analysis_invocation import AnalysisInvocationService
from app.service.analyst.hitl import HitlService
from app.service.analyst.runtime_store import AnalystRuntimeStore as Store
from app.service.analyst.runtime_worker import AnalystRuntimeWorker
from app.service.analyst.service import AnalystService
from app.service.analyst.tool_execution_store import AnalystToolExecutionStore
from app.service.nanobot.providers.base import LLMResponse, ToolCallRequest
from test_worker import create_request, execute_next


class SimulatedPowerLoss(BaseException):
    """绕过普通异常恢复，模拟持久化边界的突然停机。"""


@pytest.mark.parametrize("tool", ["evidence_create", "wiki_create", "submit_task_result"])
async def test_reconcile_after_business_write(database, runtime, monkeypatch, tool):
    """业务变更成功、执行记录未提交时，下一实例只能核实并复用，不能重发。"""
    responses, calls = runtime
    if tool == "wiki_create":
        await database.nanobot_workspaces.update_one({}, {"$addToSet": {"enabled_tools": tool}})
        await database.nanobot_agents.update_one({}, {"$addToSet": {"tools": tool}})
    params = {
        "wiki_create": {"title": "验收页面", "reason": "核对"},
        "submit_task_result": {"short_summary": "唯一结论", "success": True, "payload": {"key": 1}},
    }
    first = create_request(1) if tool == "evidence_create" else LLMResponse(
        "", tool_calls=[ToolCallRequest("tc1", tool, params[tool])], finish_reason="tool_calls"
    )
    responses.extend([first, "完成"])
    ref = await AnalystService.start_agent("agent", "核对", initiator_user_id="user")
    if tool != "submit_task_result":
        waiting = await execute_next()
        await HitlService.submit_decisions(
            "agent", ref.session_id, waiting.pending_approval["approval_request_id"], [{"action": "approve"}], "reviewer"
        )
    with monkeypatch.context() as patch:
        patch.setattr(AnalystToolExecutionStore, "succeed", AsyncMock(side_effect=SimulatedPowerLoss))
        with pytest.raises(SimulatedPowerLoss):
            await execute_next()
    assert await database.nanobot_tool_executions.count_documents({"status": "claimed"}) == 1
    if tool == "evidence_create":
        # 同时覆盖业务记录已保存、请求回执还未写回的中断点。
        await database.evidence_agent_requests.update_one({}, {"$set": {"status": "executing", "result": None}})
    await database.nanobot_runs.update_one({"_id": ref.run_id}, {"$set": {
        "lease_expires_at": datetime.now() - timedelta(seconds=1)
    }})
    await asyncio.gather(Store.expire_stale(), Store.expire_stale())
    assert await database.nanobot_tool_executions.count_documents({
        "status": "succeeded", "reconciled_at": {"$type": "date"}
    }) == 1
    run = await execute_next()
    assert run.id == ref.run_id and run.result["task_outcome"] == "succeeded", run.error_message
    assert len(calls) == 2 and run.budget["used"]["tool_calls"] == 1
    assert await database.nanobot_session_messages.count_documents({"role": "user"}) == 1
    if tool == "evidence_create":
        assert await database.evidence_chains.count_documents({}) == 1
        assert await database.evidence_agent_requests.count_documents({"result.reconciled": True}) == 1
    elif tool == "wiki_create":
        assert await database.wiki_pages.count_documents({}) == 1
        assert await database.wiki_page_revisions.count_documents({"operator": "agent:agent/user:user"}) == 1
    else:
        assert run.result["last_submission"]["short_summary"] == "唯一结论"
        session = await database.nanobot_sessions.find_one({"_id": ref.session_id})
        assert len(session["task_submissions"]) == 1


async def test_cancel_approval_and_follow_up_races(database, runtime):
    """取消与批准同时提交时不再派发，十条续聊只有一个新代次。"""
    responses, calls = runtime
    responses.extend([create_request(1), "新一轮"])
    ref = await AnalystService.start_agent("agent", "竞争", initiator_user_id="user")
    run = await execute_next()
    key = run.pending_approval["approval_request_id"]
    cancelled, approved = await asyncio.gather(
        AnalysisInvocationService.cancel(ref, "cancel"),
        HitlService.submit_decisions("agent", ref.session_id, key, [{"action": "approve"}], "reviewer"),
        return_exceptions=True,
    )
    assert cancelled is True and (approved is None or isinstance(approved, AgentServiceError))
    await AnalystRuntimeWorker()._reconcile_terminal_sessions()
    assert not await Store.claim_next("other")
    assert (await Store.get(ref.run_id)).status.value == "cancelled"
    assert await database.nanobot_approvals.count_documents({"status": "pending"}) == 0
    assert await database.nanobot_tool_executions.count_documents({}) == 0
    attempts = await asyncio.gather(*[
        AnalystService.send_message("agent", ref.session_id, f"第{i}条", initiator_user_id="user")
        for i in range(10)
    ], return_exceptions=True)
    assert sum(isinstance(x, AgentServiceError) for x in attempts) == 9, attempts
    assert await database.nanobot_runs.count_documents({"active": True}) == 1
    assert not await AnalysisInvocationService.cancel(ref, "cancel")
    next_run = await execute_next()
    assert next_run.generation == 2 and next_run.result["task_outcome"] == "succeeded"
    assert await database.evidence_chains.count_documents({}) == 0 and len(calls) == 2


async def test_legacy_read_only_and_untrusted_pending(database, runtime):
    """旧协议可读，缺少可信身份的旧写任务收敛为失败。新版挂起不属于旧版租约扫描范围。"""
    responses, calls = runtime
    responses.extend(["旧记录", create_request(1)])
    old = await AnalystService.start_agent("agent", "旧会话", initiator_user_id="user")
    await database.nanobot_runs.update_one({"_id": old.run_id}, {"$unset": {"protocol_version": 1}})
    first = await execute_next()
    assert first.protocol_version == 1 and first.status.value == "completed", first.error_message
    assert (await AnalysisInvocationService.get_outcome(old)).result["user_markdown"] == "旧记录"
    legacy = await AnalystService.start_agent("agent", "旧任务", initiator_user_id="user")
    await database.nanobot_runs.update_one({"_id": legacy.run_id}, {"$unset": {
        "protocol_version": 1, "safe_mode": 1, "initiator_user_id": 1,
    }})
    second = await execute_next()
    assert not second.active and second.status.value == "failed" and len(calls) == 1
    new = await AnalystService.start_agent("agent", "审批", initiator_user_id="user")
    waiting = await execute_next()
    assert waiting.status.value == "awaiting_approval"
    assert not await Store.expire_stale()
    assert await AnalysisInvocationService.cancel(new, "cancel")
    assert await database.nanobot_approvals.count_documents({"status": "pending"}) == 0
    assert await database.nanobot_runs.count_documents({"active": True}) == 0
    assert await database.nanobot_tool_executions.count_documents({}) == 0
