"""手动驱动真实 Worker 的审批、故障隔离、预算与幂等验收。"""

import asyncio
from datetime import datetime, timedelta

import pytest

from app.schemas.agent.nanobot_agent import AgentServiceError
from app.service.analyst.hitl import HitlService
from app.service.analyst.runtime_store import AnalystRuntimeStore as Store
from app.service.analyst.runtime_worker import AnalystRuntimeWorker
from app.service.analyst.service import AnalystService
from app.service.nanobot.providers.base import LLMResponse, ToolCallRequest


def create_request(number):
    """生成固定且可跨进程重放的证据链请求。"""
    return LLMResponse("", tool_calls=[ToolCallRequest(f"tc{number}", "evidence_create", {
        "title": f"证据{number}", "request_id": f"request{number}", "reason": "验收", "template": "trace"
    })], finish_reason="tool_calls", usage={"prompt_tokens": 10, "completion_tokens": 3})


async def execute_next():
    """每次执行使用新的 Worker 和租约，验证进程内没有恢复依赖。"""
    worker = AnalystRuntimeWorker()
    run = await Store.claim_next(worker.worker_id)
    assert run
    await worker._execute_run(run)
    return await Store.get(run.id)


@pytest.mark.asyncio
async def test_two_approvals_resume_exactly_once(database, runtime):
    """同一代次连续两次挂起，重放决定不能导致重复计费或重复写入。"""
    responses, calls = runtime
    responses.extend([create_request(1), create_request(2), "已完成调查"])
    ref = await AnalystService.start_agent("agent", "验收", initiator_user_id="user")
    run = await execute_next()
    for n in range(2):
        assert run.status.value == "awaiting_approval", (run.status, run.error_message)
        assert run.active and not run.lease_token and not run.worker_id
        assert run.generation == 1 and run.failure_count == 0 and run.resume_count == n
        assert await database.nanobot_tool_executions.count_documents({"status": "claimed"}) == 0
        assert run.session_id not in AnalystService._running_tasks
        assert not await Store.expire_stale()
        assert await Store.claim_next("other") is None
        pending_id = run.pending_approval["approval_request_id"]
        args = ("agent", run.session_id, pending_id, [{"action": "approve"}], "reviewer")
        await HitlService.submit_decisions(*args)
        await HitlService.submit_decisions(*args)
        with pytest.raises(AgentServiceError):
            await HitlService.submit_decisions(*args[:3], [{"action": "reject"}], "reviewer")
        next_run = await execute_next()
        assert next_run.id == run.id and next_run.session_id == run.session_id
        run = next_run
    assert run.status.value == "completed", (run.status, run.error_message)
    assert run.result["task_outcome"] == "succeeded"
    assert run.resume_count == 2 and run.budget["used"]["model_calls"] == len(calls) == 3
    assert run.budget["used"]["tool_calls"] == 2
    assert run.budget["used"]["tokens"] == 34
    assert await database.nanobot_session_messages.count_documents({"role": "user"}) == 1
    assert await database.nanobot_approvals.count_documents({"resolver_user_id": "reviewer"}) == 2
    assert await database.nanobot_tool_executions.count_documents({"status": "succeeded"}) == 2
    assert await database.evidence_agent_requests.count_documents({}) == 2
    assert await database.studio_calls.count_documents({"run": run.id}) == 3
    assert not responses and ref


@pytest.mark.asyncio
async def test_manual_rejection_and_revocation(database, runtime):
    """混合拒绝不能写入，等待中禁用发起人也不能借用审批人身份。"""
    responses, calls = runtime
    responses.extend([create_request(1), "模型声称成功", create_request(2)])
    await AnalystService.start_agent("agent", "拒绝测试", initiator_user_id="user", auto_approve=True)
    run = await execute_next()
    assert run.status.value == "awaiting_approval"
    await HitlService.submit_decisions("agent", run.session_id, run.pending_approval["approval_request_id"],
                                       [{"action": "approve"}, {"action": "reject"}], "reviewer")
    run = await execute_next()
    assert run.status.value == "failed" and not run.result["success"]
    await AnalystService.start_agent("agent", "撤权测试", initiator_user_id="user")
    run = await execute_next()
    await HitlService.submit_decisions("agent", run.session_id, run.pending_approval["approval_request_id"],
                                       [{"action": "approve"}], "reviewer")
    from app.models.auth.user import UserModel

    await UserModel.get_motor_collection().update_one({"_id": "user"}, {"$set": {"enabled": False}})
    run = await execute_next()
    assert run.status.value == "failed"
    assert await database.nanobot_tool_executions.count_documents({}) == 0
    assert await database.evidence_agent_requests.count_documents({"status": {"$ne": "rejected"}}) == 0
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_rejected_target_cannot_be_resubmitted_after_resume(database, runtime):
    """拒绝之后允许处理其他目标，切换 Worker 后换编号和改参数不能再申请原操作。"""
    responses, calls = runtime
    retry = create_request(3)
    retry.tool_calls[0].arguments.update(title="证据1", reason="换理由", template="blank")
    responses.extend([create_request(1), create_request(2), retry, "已完成"])
    await AnalystService.start_agent("agent", "拒绝后重新提交", initiator_user_id="user")
    run = await execute_next()
    for action in ("reject", "approve"):
        assert run.status.value == "awaiting_approval"
        await HitlService.submit_decisions("agent", run.session_id, run.pending_approval["approval_request_id"],
                                           [{"action": action}], "reviewer")
        run = await execute_next()
    assert run.status.value == "failed" and not run.result["success"]
    assert len(calls) == 4 and "本轮已拒绝" in str(calls[-1])
    assert len(run.checkpoint["rejected_targets"]) == 1
    assert await database.nanobot_approvals.count_documents({"run_id": run.id}) == 2
    assert await database.nanobot_tool_executions.count_documents({"status": "succeeded"}) == 1
    assert not await database.evidence_agent_requests.find_one({"request_id": "request3"})


@pytest.mark.asyncio
async def test_concurrent_claim_and_budget(database, runtime):
    """两个 Worker 仅一个领到运行，恢复后不能重置预算。"""
    responses, calls = runtime
    responses.extend([create_request(1), "不应调用"])
    await database.nanobot_workspaces.update_one({"_id": "space"}, {"$set": {"budget_limits": {"model_calls": 1}}})
    await AnalystService.start_agent("agent", "预算", initiator_user_id="user")
    workers = [AnalystRuntimeWorker(), AnalystRuntimeWorker()]
    runs = await asyncio.gather(*(Store.claim_next(w.worker_id) for w in workers))
    assert sum(bool(r) for r in runs) == 1
    i = 0 if runs[0] else 1
    await workers[i]._execute_run(runs[i])
    run = await Store.get(runs[i].id)
    assert run.status.value == "awaiting_approval"
    await database.nanobot_runs.update_one({"_id": run.id}, {
        "$set": {"waiting_since": datetime.now() - timedelta(minutes=3)}
    })
    await HitlService.submit_decisions("agent", run.session_id, run.pending_approval["approval_request_id"],
                                       [{"action": "approve"}], "reviewer")
    run = await execute_next()
    assert run.result["stop_reason"] == "budget_exhausted"
    assert run.status.value == "failed" and run.waiting_seconds >= 180
    assert run.budget["used"]["model_calls"] == len(calls) == 1


@pytest.mark.asyncio
async def test_legacy_commands_are_plain_messages(database, runtime):
    """四个历史命令保留为普通用户消息，不再清理会话或整理共享画像。"""
    responses, calls = runtime
    commands = ["/new", "/help", "/status", "/dream"]
    responses.extend(["普通回答"] * len(commands))
    await database.nanobot_workspaces.update_one({"_id": "space"}, {"$set": {"enabled_tools": []}})
    await database.nanobot_memory_docs.insert_one({
        "workspace_id": "space", "name": "USER", "type": "user", "content": "不可共享的其他用户标识",
    })
    first = await AnalystService.start_agent("agent", commands[0], initiator_user_id="user")
    for index, command in enumerate(commands):
        if index:
            await AnalystService.send_message("agent", first.session_id, command, initiator_user_id="user")
        run = await execute_next()
        assert run.status.value == "completed", run.error_message
        assert run.generation == index + 1
        assert command in str(calls[-1][-1])
    assert len(calls) == 4 and "不可共享的其他用户标识" not in str(calls)
    assert await database.nanobot_session_messages.count_documents({"role": "user"}) == 4
    assert await database.nanobot_history.count_documents({}) == 0


@pytest.mark.asyncio
async def test_private_artifact_lifetime_and_integrity(database, runtime, monkeypatch):
    """跨实例读取附件时核对哈希、用户、当前 Run 及过期状态。"""
    from contextlib import asynccontextmanager
    from hashlib import sha256
    from unittest.mock import AsyncMock

    from app.core.exceptions import ForbiddenException
    from app.service.analyst import artifacts, context
    from app.utils import cos

    client = AsyncMock()

    @asynccontextmanager
    async def storage():
        """只替换对象存储的网络边界。"""
        yield client

    monkeypatch.setattr(cos, "get_cos_client", storage)
    await AnalystService.start_agent("agent", "附件", initiator_user_id="user")
    run = await Store.claim_next("worker")
    await database.nanobot_sessions.update_one({"_id": run.session_id}, {
        "$set": {"active_run_lease_token": run.lease_token}
    })
    tokens = [(var, var.set(value)) for var, value in (
        (context.current_run_id, run.id), (context.current_initiator_user_id, "user"),
        (context.current_session_id, run.session_id), (context.current_run_lease_token, run.lease_token),
    )]
    text = "跨进程读取\n" * 10000
    try:
        meta = await artifacts.store_text(text, "use_skill")
    finally:
        for var, token in reversed(tokens):
            var.reset(token)
    raw = client.put_object.call_args.kwargs
    assert raw["ACL"] == "private" and "key" not in meta and "url" not in meta
    monkeypatch.setattr(cos, "download_bytes", AsyncMock(return_value=raw["Body"]))
    artifact = meta["artifact_id"]
    for owner, run_id in (("reviewer", run.id), ("user", "other")):
        with pytest.raises(ForbiddenException):
            await artifacts.read_text(artifact, run_id, owner, 0, 100)
    parts = []
    offset = 0
    while offset is not None:
        page = await artifacts.read_text(artifact, run.id, "user", offset, 8192)
        parts.append(page["content"])
        offset = page["next_offset"]
    assert sha256("".join(parts).encode()).hexdigest() == meta["sha256"]
    await database.analysis_artifacts.update_one({"_id": artifact}, {
        "$set": {"expires_at": datetime.now() - timedelta(hours=1)}
    })
    with pytest.raises(ForbiddenException):
        await artifacts.read_text(artifact, run.id, "user", 0, 100)
    monkeypatch.setattr(cos, "delete_file", AsyncMock(return_value=True))
    await artifacts.expire_artifacts()
    cos.delete_file.assert_awaited_once_with(raw["Key"])


@pytest.mark.asyncio
async def test_four_waiting_do_not_occupy_worker_slots(database, runtime, monkeypatch):
    """真实轮询并发四个挂起，确认第五个问答仍可执行。"""
    from app.core.config import settings

    responses, calls = runtime
    monkeypatch.setattr(settings, "NANOBOT_RUNTIME_WORKER_CONCURRENCY", 4)
    responses.extend([create_request(n) for n in range(4)] + ["第五个用户的回答"])
    worker = AnalystRuntimeWorker()
    for n in range(4):
        await AnalystService.start_agent("agent", f"调查{n}", initiator_user_id="user")
    await worker.start()
    try:
        async with asyncio.timeout(30):
            while await database.nanobot_runs.count_documents({"status": "awaiting_approval"}) != 4:
                await asyncio.sleep(0.05)
            while any(not task.done() for task in worker._executions.values()):
                await asyncio.sleep(0.05)
            assert not AnalystService._running_tasks
            assert await database.nanobot_runs.count_documents({"lease_token": None, "active": True}) == 4
            ref = await AnalystService.start_agent("agent", "第五个任务", initiator_user_id="user")
            while (run := await Store.get(ref.run_id)).active:
                await asyncio.sleep(0.05)
        assert run.status.value == "completed" and len(calls) == 5
        assert (run.started_at - run.queued_at).total_seconds() < 2 * settings.NANOBOT_RUNTIME_POLL_SECONDS + 1
    finally:
        await worker.stop()
    assert await database.nanobot_approvals.count_documents({"status": "pending"}) == 4
    assert await database.nanobot_runs.count_documents({"active": True, "status": "awaiting_approval"}) == 4


@pytest.mark.asyncio
async def test_reconcile_decision_before_requeue_and_terminal_notification(database, runtime, monkeypatch):
    """模拟写入审批、提交终态后进程分别退出，由其他实例补齐展示。"""
    from app.service.analyst.approval_store import AnalystApprovalStore
    from app.schemas.agent.runtime_state import NanobotRunStatusEnum

    responses, _ = runtime
    responses.extend([create_request(1)])
    ref = await AnalystService.start_agent("agent", "恢复投影", initiator_user_id="user")
    run = await execute_next()
    pending = run.pending_approval
    key = pending["approval_request_id"]
    await database.nanobot_approvals.delete_one({"_id": key})
    await database.nanobot_runs.update_one({"_id": run.id}, {"$set": {"projection_pending": True}})
    worker = AnalystRuntimeWorker()
    await worker._reap_expired_runs()
    assert (await AnalystApprovalStore.get(key)).status.value == "pending"
    await AnalystApprovalStore.resolve(
        approval_request_id=key, agent_id=ref.agent_id, session_id=ref.session_id, run_id=run.id,
        generation=run.generation, decisions=[{"action": "approve"}], resolution="approved", resolver_user_id="reviewer",
    )
    await worker._reap_expired_runs()
    assert (await Store.get(run.id)).status.value == "queued"
    claimed = await Store.claim_next("third")
    assert claimed.id == run.id
    assert await Store.finish(
        run_id=run.id, worker_id="third", lease_token=claimed.lease_token, status=NanobotRunStatusEnum.FAILED,
        error_message="模拟结束前中断",
    )
    await worker._reap_expired_runs()
    session = await database.nanobot_sessions.find_one({"_id": ref.session_id})
    assert not session["active_run_id"] and session["status"] == "failed"
    assert not (await Store.get(run.id)).projection_pending


@pytest.mark.asyncio
async def test_stale_worker_unknown_write_and_clean_retry(database, runtime):
    """安全检查点可恢复，已开始的业务写入失去回执后只能人工核对。"""
    from app.service.analyst.tool_execution_store import AnalystToolExecutionStore
    from app.schemas.agent.runtime_state import NanobotRunStatusEnum

    ref = await AnalystService.start_agent("agent", "恢复测试", initiator_user_id="user")
    first = await Store.claim_next("one")
    await database.nanobot_runs.update_one({"_id": ref.run_id}, {"$set": {
        "checkpoint.phase": "awaiting_tools", "lease_expires_at": datetime.now() - timedelta(seconds=1),
    }})
    assert not await Store.expire_stale()
    second = await Store.claim_next("two")
    assert second.id == first.id and second.lease_token != first.lease_token
    assert not await Store.finish(
        run_id=ref.run_id, worker_id="one", lease_token=first.lease_token, status=NanobotRunStatusEnum.COMPLETED
    )
    action, _ = await AnalystToolExecutionStore.claim(
        run_id=ref.run_id, session_id=ref.session_id, agent_id=ref.agent_id, tool_call_id="lost",
        tool_name="modify_entity", arguments_hash="digest", operation_id="op", lease_token=second.lease_token,
    )
    assert action == "execute"
    await database.nanobot_runs.update_one({"_id": ref.run_id}, {"$set": {
        "lease_expires_at": datetime.now() - timedelta(seconds=1),
    }})
    await AnalystRuntimeWorker()._reap_expired_runs()
    run = await Store.get(ref.run_id)
    assert run.result["task_outcome"] == "needs_review" and not run.active
    assert not await Store.claim_next("third")
    assert await database.nanobot_tool_executions.count_documents({"status": "unknown"}) == 1


@pytest.mark.asyncio
async def test_pause_resume_and_old_generation_cannot_cancel(database, runtime):
    """暂停保留会话独占和预算，旧引用不能读取或停止下一轮。"""
    from app.service.analysis_invocation import AnalysisInvocationService

    responses, _ = runtime
    responses.extend(["第一代", "第二代"])
    ref = await AnalystService.start_agent("agent", "暂停", initiator_user_id="user")
    run = await Store.claim_next("one")
    assert not await AnalysisInvocationService.cancel(ref, "pause")
    await database.nanobot_runs.update_one({"_id": run.id}, {"$set": {
        "checkpoint.phase": "awaiting_tools", "budget.used.model_calls": 1,
    }})
    assert await AnalysisInvocationService.cancel(ref, "pause")
    paused = await Store.suspend(run.id, run.lease_token)
    assert paused.active and not paused.lease_token and not await Store.claim_next("other")
    await HitlService.project_waiting(paused)
    assert await HitlService.requeue(paused)
    assert not await HitlService.requeue(paused)
    finished = await execute_next()
    assert finished.id == ref.run_id and finished.budget["used"]["model_calls"] == 2
    next_ref = await AnalystService.send_message("agent", ref.session_id, "继续", initiator_user_id="user")
    assert not await AnalysisInvocationService.cancel(ref, "cancel")
    assert await AnalysisInvocationService.get_outcome(ref.model_copy(update={"run_id": "missing"})) is None
    assert (await AnalysisInvocationService.get_outcome(ref)).result["user_markdown"] == "第一代"
    assert (await execute_next()).id == next_ref.run_id


@pytest.mark.asyncio
async def test_auto_approval_is_audited_and_business_id_replayed(database, runtime):
    """自动批准必须有审计，同一请求改变模型调用编号也不会重复写入。"""
    responses, calls = runtime
    await database.nanobot_workspaces.update_one(
        {"_id": "space"}, {"$set": {"auto_approve_tools": ["evidence_create"]}}
    )
    duplicate = create_request(1)
    duplicate.tool_calls[0].id = "reissued"
    responses.extend([create_request(1), duplicate, "完成"])
    ref = await AnalystService.start_agent("agent", "自动执行", initiator_user_id="user", auto_approve=True)
    assert ref.approval_policy == "auto_all"
    run = await execute_next()
    assert run.status.value == "completed" and len(calls) == 3
    record = await database.nanobot_approvals.find_one({"run_id": run.id})
    assert record["automatic"] and record["resolver_user_id"] == "user" and record["preview_hash"]
    assert await database.nanobot_tool_executions.count_documents({"status": "succeeded"}) == 1
    assert await database.evidence_agent_requests.count_documents({}) == 1


async def test_snapshot_survives_model_template_and_skill_edits(database, runtime):
    """审批恢复沿用旧版配置，新会话才采用新版，密钥永远不入快照。"""
    responses, calls = runtime
    responses.extend([create_request(1), LLMResponse("", tool_calls=[ToolCallRequest(
        "load", "use_skill", {"skill_id": "verify", "path": "references/check.md"}
    )], finish_reason="tool_calls"), "原版完成", "新版完成"])
    await database.nanobot_skills.insert_one({"_id": "verify", "name": "验证", "always": True})
    await database.nanobot_skill_files.insert_many([
        {"skill_id": "verify", "path": path, "file_type": "reference", "content": value}
        for path, value in [("SKILL.md", "旧版技能"), ("references/check.md", "旧版附件")]
    ])
    await database.agent_models.update_one({}, {"$set": {"api_key": "test-only-old-credential"}})
    await database.nanobot_agents.update_one({}, {"$set": {"skills": ["verify"]}, "$push": {"tools": "use_skill"}})
    await database.nanobot_workspaces.update_one({}, {
        "$set": {"enabled_skills": ["verify"]}, "$push": {"enabled_tools": "use_skill"}
    })
    await AnalystService.start_agent("agent", "快照测试", initiator_user_id="user")
    run = await execute_next()
    assert run.pending_approval, run.error_message
    snapshot = run.snapshot
    await database.agent_models.update_one({}, {"$set": {"model": "new-model", "api_key": "test-only-new-credential"}})
    await database.nanobot_skill_files.update_many({}, {"$set": {"content": "新版技能"}})
    await database.agent_prompt_templates.update_one({}, {"$set": {"system_prompt": "新版模板"}})
    await HitlService.submit_decisions("agent", run.session_id, run.pending_approval["approval_request_id"],
                                       [{"action": "approve"}], "reviewer")
    resumed = await execute_next()
    assert resumed.status.value == "completed", resumed.error_message
    assert resumed.snapshot == snapshot and snapshot["model"] == "fixture"
    assert "旧版技能" in str(calls[1]) and "新版模板" not in str(calls[1]) and "旧版附件" in str(calls[2])
    await AnalystService.start_agent("agent", "快照测试", initiator_user_id="user")
    fresh = await execute_next()
    assert fresh.snapshot["model"] == "new-model" and "新版模板" in str(calls[-1])
    assert fresh.snapshot["skills_hash"] != snapshot["skills_hash"] and "新版技能" in str(calls[-1])
    assert "credential" not in str(await database.analysis_run_snapshots.find({}).to_list(length=None))
    assert "credential" not in str([snapshot, fresh.snapshot])


async def test_snapshot_missing_blocks_resume(database, runtime):
    """快照丢失时不以当前配置执行未完成写入。"""
    responses, calls = runtime
    responses.append(create_request(1))
    await AnalystService.start_agent("agent", "快照损坏", initiator_user_id="user")
    run = await execute_next()
    await database.analysis_run_snapshots.delete_one({"_id": run.snapshot["ref"]})
    await HitlService.submit_decisions("agent", run.session_id, run.pending_approval["approval_request_id"],
                                       [{"action": "approve"}], "reviewer")
    resumed = await execute_next()
    assert resumed.status.value == "failed" and "快照" in resumed.error_message
    assert len(calls) == 1 and not await database.nanobot_tool_executions.count_documents({})


@pytest.mark.asyncio
async def test_decision_notification_survives_lost_publish_after_resume(database, runtime, monkeypatch):
    """审批落库后通知中断，重新排队与其他实例补发互不依赖。"""
    responses, _ = runtime
    responses.extend([create_request(7), "完成"])
    await AnalystService.start_agent("agent", "补发测试", initiator_user_id="user")
    run = await execute_next()
    key = run.pending_approval["approval_request_id"]
    original = AnalystService.broadcast_sse

    async def interrupt(agent_id, event, data, **kwargs):
        """仅模拟决议通知写入失败。"""
        if event == "approval_required" and data.get("resolution"):
            return False
        return await original(agent_id, event, data, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(AnalystService, "broadcast_sse", interrupt)
        await HitlService.submit_decisions("agent", run.session_id, key, [{"action": "approve"}], "reviewer")
    assert (await Store.get(run.id)).status.value == "queued"
    assert (await database.nanobot_approvals.find_one({"_id": key}))["notification_pending"]
    await asyncio.gather(*(AnalystRuntimeWorker()._reap_expired_runs() for _ in range(2)))
    assert not (await database.nanobot_approvals.find_one({"_id": key}))["notification_pending"]
    assert await database.nanobot_agent_sse_events.count_documents({
        "data.approval_request_id": key, "data.resolution": "approved",
    }) == 1
    assert (await execute_next()).status.value == "completed"


@pytest.mark.parametrize(("budget", "with_price"), [
    ({"tokens": 1}, False), ({"cost_micros": 100}, False), ({"cost_micros": 1}, True),
])
async def test_budget_reserves_before_provider(database, runtime, budget, with_price):
    """余额不足或没有单价时不向模型发送请求。"""
    responses, calls = runtime
    responses.append("不应发出")
    if with_price:
        await database.studio_config.insert_one({"_id": "price:fixture", "input": 2, "output": 3, "cached": 1})
    await AnalystService.start_agent("agent", "预算", initiator_user_id="user", dispatch={"budget_limits": budget})
    run = await execute_next()
    assert run.status.value == "failed" and run.result["stop_reason"] == "budget_exhausted"
    assert run.result["task_outcome"] == "incomplete" and not calls


async def test_settle_known_cost_and_keep_reserve_for_missing_usage(database, runtime):
    """每百万 Token 的配置单价换算为微单位，计费不完整时保留预留值。"""
    responses, _ = runtime
    await database.studio_config.insert_one({"_id": "price:fixture", "input": 2, "output": 3, "cached": 1})
    for usage in ({"prompt_tokens": 5, "completion_tokens": 3, "cached_tokens": 2}, {}, {"prompt_tokens": 2}):
        responses.append(LLMResponse("回答", usage=usage))
        await AnalystService.start_agent("agent", "预算", initiator_user_id="user",
                                         dispatch={"budget_limits": {"cost_micros": 10000000}})
        run = await execute_next()
        assert run.status.value == "completed"
        used = run.budget["used"]
        if "completion_tokens" in usage:
            assert used["cost_micros"] == 17 and used["tokens"] == 8
            assert not run.budget.get("billing_uncertain")
        else:
            assert used["cost_micros"] > 17 and used["tokens"] > 8 and run.budget["billing_uncertain"]


@pytest.mark.parametrize(("limit", "names"), [
    ({"tool_calls": 1}, ["get_current_time", "get_current_time"]),
    ({"external_calls": 1}, ["web_fetch", "web_fetch"]),
    ({"failures": 1}, ["not_enabled"]),
])
async def test_tool_and_failure_budget(database, runtime, limit, names):
    """并发批次只能按预留额度发出，只读失败不能无限重试。"""
    responses, calls = runtime
    responses.append(LLMResponse("", tool_calls=[
        ToolCallRequest(f"t{index}", name, {}) for index, name in enumerate(names)
    ], finish_reason="tool_calls", usage={"prompt_tokens": 5, "completion_tokens": 3}))
    await AnalystService.start_agent("agent", "预算", initiator_user_id="user", dispatch={"budget_limits": limit})
    run = await execute_next()
    assert run.status.value == "failed" and run.result["stop_reason"] == "budget_exhausted"
    assert run.budget["used"][next(iter(limit))] == 1 and len(calls) == 1
    assert await database.nanobot_run_steps.count_documents({"run_id": run.id, "kind": "tools"}) == 1
    assert not run.budget["reserved"]


@pytest.mark.parametrize("kind", ["seconds", "failures", "model_calls"])
async def test_timeout_and_internal_retry_budget(database, runtime, monkeypatch, kind):
    """超时取消和供应商内部重试都不能绕过上限。"""
    from app.service.analyst.service import OpenAICompatProvider

    invoked = []

    async def simulated(provider, **kwargs):
        """模拟单次请求超时或准备在供应商内部重试。"""
        invoked.append(kind)
        if kind == "seconds":
            await asyncio.sleep(10)
        else:
            await provider.before_retry()
        raise AssertionError("不应放行下次调用")

    monkeypatch.setattr(OpenAICompatProvider, "chat_stream_with_retry", simulated)
    # 冷启动也计入运行时长，留出装配空间，确保测试确实在供应商请求中触发超时。
    cap = 4 if kind == "seconds" else 1
    await AnalystService.start_agent("agent", "预算", initiator_user_id="user", dispatch={"budget_limits": {kind: cap}})
    run = await execute_next()
    assert run.status.value == "failed" and run.result["stop_reason"] == "budget_exhausted"
    assert len(invoked) == 1 and run.budget["used"]["model_calls"] == 1
    assert run.budget["billing_uncertain"]
    if kind == "seconds":
        assert cap <= run.budget["used"]["seconds"] < 10


async def test_timeout_not_reset_after_worker_loss(database, runtime):
    """执行中的时间预留在失租时补记，下一实例不能重新获得完整额度。"""
    responses, calls = runtime
    responses.append("不会调用")
    ref = await AnalystService.start_agent("agent", "预算", initiator_user_id="user",
                                           dispatch={"budget_limits": {"seconds": 5}})
    run = await Store.claim_next("first")
    now = datetime.now()
    await database.nanobot_runs.update_one({"_id": run.id}, {"$set": {
        "last_claimed_at": now - timedelta(seconds=12), "lease_expires_at": now - timedelta(seconds=1),
        "checkpoint.phase": "awaiting_tools", "checkpoint.budget_at": now - timedelta(seconds=7),
        "budget.used.seconds": 1, "budget.used.model_calls": 1, "budget.reserved.m0": {"tokens": 8},
    }})
    await Store.expire_stale()
    lost = await Store.get(ref.run_id)
    assert lost.budget["used"]["seconds"] >= 6 and lost.budget["billing_uncertain"]
    run = await execute_next()
    assert run.result["stop_reason"] == "budget_exhausted" and not calls
    assert run.queue_seconds >= 0 and run.failure_count == 1


async def test_assembly_error_has_private_structured_result(database, runtime, monkeypatch):
    """模型装配异常不能向会话输出内部参数，且本轮计入失败。"""
    from unittest.mock import AsyncMock

    await AnalystService.start_agent("agent", "异常测试", initiator_user_id="user")
    monkeypatch.setattr(AnalystService, "_assemble_bot", AsyncMock(side_effect=RuntimeError("内部凭据样例")))
    run = await execute_next()
    session = await database.nanobot_sessions.find_one({"_id": run.session_id})
    assert run.status.value == "failed" and not run.result["success"]
    assert run.result["result_version"] == 2 and run.result["task_outcome"] == "failed"
    assert run.result["failure_reason"] == run.error_message and run.budget["used"]["seconds"] > 0
    assert "内部凭据样例" not in str(session) and "内部凭据样例" not in str(run.result)


async def test_provider_error_never_replayed_as_content(database, runtime):
    """拒绝响应中的原始接入参数、推理和工具调用不能写入检查点或展示层。"""
    private = "仅内部可见的错误样例"
    runtime[0].append(LLMResponse(
        content=private, error_code=private, error_type=private, finish_reason="error",
        error_status_code=403, reasoning_content=private, tool_calls=[ToolCallRequest("one", "wiki_edit", {"raw": private})],
    ))
    await AnalystService.start_agent("agent", "服务异常", initiator_user_id="user")
    run = await execute_next()
    assert run.status.value == "failed" and run.result["task_outcome"] == "failed"
    assert "403" in run.error_message and private not in str(run.result)
    for collection in ("nanobot_sessions", "nanobot_run_steps", "nanobot_agent_sse_events", "nanobot_session_messages"):
        assert private not in str(await database[collection].find({}).to_list(None)), collection
    assert not await database.nanobot_approvals.find_one({})
