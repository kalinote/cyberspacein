"""正式任务、报告并发审核和来源失效验收。"""

import asyncio
from copy import deepcopy

import pytest
from pydantic import ValidationError

from app.core.exceptions import BadRequestException, ForbiddenException, NotFoundException
from app.schemas.agent.investigation import ReportPayload, ReviewDecision, SourceRef
from app.service.analysis_invocation import AnalysisInvocationRequest, AnalysisInvocationService
from app.service.analyst.access import AnalysisScope, scope
from app.service.analyst.reports import decide_report, inspect_report
from app.service.analyst.sources import verify_report
from app.service.nanobot.providers.base import LLMResponse, ToolCallRequest
from test_worker import execute_next


@pytest.fixture
def analyst():
    """明确绑定测试身份，退出后不影响其他运行。"""
    actor = AnalysisScope("user", frozenset({"*"}))
    token = scope.set(actor)
    try:
        yield actor
    finally:
        scope.reset(token)


def request(number, **kwargs):
    """构造初始调查或显式重跑请求。"""
    attrs = dict(agent_id="agent", request_id=f"req-{number}", mode="formal", user_prompt="核实记录")
    if "task_id" not in kwargs:
        attrs["task"] = dict(title="进度核验", goal="核验开始时间", scope="公开资料", expected="逐条核实")
    return AnalysisInvocationRequest(**{**attrs, **kwargs})


def submission(number, payload, purpose="final"):
    """使用真实工具协议重放模型的成果提交。"""
    return LLMResponse("", tool_calls=[ToolCallRequest(f"submit-{number}", "submit_task_result", {
        "purpose": purpose, "success": True, "short_summary": "阶段摘要", "payload": payload,
    })], finish_reason="tool_calls", usage={"prompt_tokens": 8, "completion_tokens": 4})


async def test_formal_dispatch_and_concurrent_publish(database, runtime, sample, analyst):
    """D01、D03、D04 验证去重、两条阶段记录、纠错、双人审核、重跑与旧版只读。"""
    responses, calls = runtime
    partial = {"type": "finding", "version": 1, "finding": "查得公告"}
    responses.extend([submission(1, partial, "intermediate"), submission(2, partial, "intermediate"),
                      submission(3, {"type": "report"}), submission(4, sample), "已生成报告"])
    req = request(1)
    first, duplicate = await asyncio.gather(AnalysisInvocationService.submit(req), AnalysisInvocationService.submit(req))
    assert first == duplicate and first.task_id
    assert await database.analysis_tasks.count_documents({}) == 1
    assert await database.nanobot_sessions.count_documents({}) == await database.nanobot_runs.count_documents({}) == 1
    with pytest.raises(BadRequestException):
        await AnalysisInvocationService.submit(request(1, user_prompt="篡改提交"))
    run = await execute_next()
    assert run.status.value == "completed", (run.error_message, run.result, str(calls[-1])[-400:])
    assert "缺少字段" in str(calls[-2]) and len(calls) == 5
    session = await database.nanobot_sessions.find_one({"_id": first.session_id})
    assert [s["purpose"] for s in session["task_submissions"]] == ["intermediate", "intermediate", "final"]
    report_id = run.result["last_submission"]["report_id"]
    report = await inspect_report(report_id)
    assert report["revision"] == 1 and report["run_id"] == run.id and not report["checks"]
    await decide_report(report_id, ReviewDecision(action="submit", expected_revision=1))
    with pytest.raises(BadRequestException):
        await decide_report(report_id, ReviewDecision(action="publish", expected_revision=1))

    async def publish(user):
        """在不同的请求身份下同时提交同一版本。"""
        token = scope.set(AnalysisScope(user, frozenset({"*"})))
        try:
            return await decide_report(report_id, ReviewDecision(action="publish", expected_revision=1,
                                                                 confirmed_facts=["f1"]))
        finally:
            scope.reset(token)

    results = await asyncio.gather(publish("user"), publish("reviewer"), return_exceptions=True)
    assert sum(isinstance(r, BadRequestException) for r in results) == 1
    published = await inspect_report(report_id)
    assert published["status"] == "published" and len(published["reviews"]) == 2
    assert (await publish(published["published_by"]))["status"] == "published"
    second = await AnalysisInvocationService.submit(request(2, task_id=first.task_id, previous_run_id=run.id))
    assert first.session_id != second.session_id and first.task_id == second.task_id
    responses.extend([submission(1, {**sample, "summary": "更新结论"}), "第二版"])
    updated = await execute_next()
    assert updated.previous_run_id == run.id
    new_id = updated.result["last_submission"]["report_id"]
    assert (await inspect_report(new_id))["revision"] == 2
    await decide_report(new_id, ReviewDecision(action="submit", expected_revision=2))
    await decide_report(new_id, ReviewDecision(action="return", expected_revision=2, note="核实日期"))
    assert (await inspect_report(new_id))["reviews"][-1]["note"] == "核实日期"
    assert (await inspect_report(report_id))["payload"] == published["payload"]
    assert (await database.analysis_tasks.find_one({}))["published_report_id"] == report_id


async def test_report_summary_through_publication(database, runtime, sample, analyst):
    """流程文案不进入正式摘要，历史报告只在展示时清理，保留审核原文。"""
    from app.api.v1.endpoints.agent.investigation import get_report

    responses, calls = runtime
    stale = sample["summary"] + "报告待人工审核。"
    final = submission(2, {**sample, "summary": stale})
    final.tool_calls[0].arguments["short_summary"] = "五月启动，待人工审核。"
    responses.extend([submission(1, {**sample, "summary": "报告待人工审核。"}), final, "完成"])
    await AnalysisInvocationService.submit(request(1))
    run = await execute_next()
    assert "填写调查发现" in str(calls[1])
    assert await database.analysis_reports.count_documents({}) == 1
    result = run.result["last_submission"]
    assert result["short_summary"] == "五月启动。" and result["payload"]["summary"] == sample["summary"]
    report_id = result["report_id"]
    draft = await inspect_report(report_id)
    assert draft["payload"]["summary"] == sample["summary"]
    for action, status in (("submit", "submitted"), ("publish", "published")):
        await decide_report(report_id, ReviewDecision(action=action, expected_revision=1,
                                                      confirmed_facts=["f1"] if action == "publish" else []))
        shown = (await get_report(report_id)).data
        assert shown["status"] == status and shown["payload"] == draft["payload"]

    # 模拟旧版留存数据，读取时不得改写已签核版本。
    await database.analysis_reports.update_one({"_id": report_id}, {"$set": {"payload.summary": stale}})
    assert (await get_report(report_id)).data["payload"] == draft["payload"]
    assert (await inspect_report(report_id))["payload"]["summary"] == stale


async def test_summary_isolation_across_users_and_tasks(database, runtime, sample, monkeypatch):
    """两名用户在同一工作区开展三项调查，分别验证会话压缩成功与失败。

    仅强制触发摘要估算阈值。摘要请求、消息持久化、历史裁剪和后续
    提示词均经真实执行路径，三个不同标记只允许在各自的会话出现。
    """
    from app.service.nanobot.agent.memory import Consolidator
    from app.service.nanobot.bootstrap import ensure_builtin_agent_prompts

    await ensure_builtin_agent_prompts()
    responses, calls = runtime
    markers = ("甲组首项专属", "乙组独立专属", "甲组次项专属")
    for i, (uid, marker) in enumerate(zip(("user", "reviewer", "user"), markers, strict=True)):
        actor_token = scope.set(AnalysisScope(uid, frozenset({"*"})))
        start = len(calls)
        try:
            responses.extend([submission(1, sample), "第一轮完成", submission(2, sample), "第二轮完成",
                              "(nothing)" if i == 1 else f"{marker}摘要", submission(3, sample), "第三轮完成"])
            ref = await AnalysisInvocationService.submit(request(f"{i}-1", user_prompt=marker))
            assert (await execute_next()).status.value == "completed"
            for turn in (2, 3):
                await AnalysisInvocationService.submit(request(
                    f"{i}-{turn}", session_id=ref.session_id, task_id=ref.task_id, user_prompt=f"继续第{turn}轮",
                ))
                with monkeypatch.context() as patch:
                    if turn == 3:
                        patch.setattr(Consolidator, "estimate_session_prompt_tokens",
                                      lambda self, session, **kw: (1 if session.last_consolidated else 10**7, "测试"))
                    result = await execute_next()
                    assert result.status.value == "completed", result.error_message
            row = await database.nanobot_sessions.find_one({"_id": ref.session_id})
            history = await database.nanobot_session_messages.find({"session_id": ref.session_id}).to_list(None)
            assert marker in str(history) and len(calls) - start == 7
            assert all(other not in str(calls[start:]) for other in markers if other != marker)
            assert marker in str(calls[start + 4]) and result.budget["used"]["model_calls"] == 3
            if i == 1:
                assert row["last_consolidated_seq"] == 0 and row["metadata"]["summary_incomplete"]
                assert not row["metadata"].get("_last_summary") and marker in str(calls[-1])
            else:
                summary = row["metadata"]["_last_summary"]
                assert row["last_consolidated_seq"] > 0 and summary["session_id"] == ref.session_id
                assert summary["text"] == f"{marker}摘要" and summary["text"] in str(calls[-1])
        finally:
            scope.reset(actor_token)
    assert await database.nanobot_history.count_documents({}) == 0
    assert await database.analysis_tasks.count_documents({}) == 3 and not responses


async def test_evidence_integrity_and_revocation(database, runtime, sample, analyst):
    """E01、E02 按结论定位错误，删除或失效不可发布，撤销读权限不可访问原文。"""
    broken = deepcopy(sample)
    broken["conclusions"][0]["evidence"].clear()
    with pytest.raises(ValidationError, match="f1"):
        ReportPayload.model_validate(broken)
    broken = deepcopy(sample)
    broken["conclusions"][0]["evidence"][0]["quote"] = "四月"
    broken["conclusions"][1]["evidence"][0]["node_id"] = "missing"
    issues, _, _ = await verify_report(analyst, ReportPayload.model_validate(broken))
    assert [(i["conclusion_id"], i["code"]) for i in issues] == [("f1", "mismatch"), ("i1", "locator")]
    runtime[0].extend([submission(1, sample), "已生成报告"])
    await AnalysisInvocationService.submit(request(1))
    run = await execute_next()
    report_id = run.result["last_submission"]["report_id"]
    await database.wiki_pages.update_one({}, {"$inc": {"revision": 1}})
    report = await inspect_report(report_id)
    assert [(i["conclusion_id"], i["code"]) for i in report["checks"]] == [("f1", "changed")]
    with pytest.raises(BadRequestException):
        await decide_report(report_id, ReviewDecision(action="submit", expected_revision=1))
    await database.wiki_pages.delete_one({"_id": "page"})
    assert (await inspect_report(report_id))["checks"][0]["code"] == "deleted"
    reduced = AnalysisScope("user", frozenset({"operation:agent:session:read", "operation:agent:report:read"}),
                            ("space",))
    with pytest.raises(NotFoundException):
        await inspect_report(report_id, actor=reduced)
    with pytest.raises(ForbiddenException):
        await inspect_report(report_id, actor=AnalysisScope("user", frozenset()))


async def test_target_source_is_not_derived_from_template(database, runtime, analyst):
    """只认服务端验证的入口，模板参数不参与来源或身份判定。"""
    await database.intel_targets.insert_one({"_id": "target", "name": "调查对象", "deleted": False})
    req = request(8, injection_param={"action_id": "fake", "user_id": "reviewer"})
    req.task.source_kind = "target"
    req.task.source_ref = SourceRef(id="target")
    ref = await AnalysisInvocationService.submit(req)
    run = await database.nanobot_runs.find_one({"_id": ref.run_id})
    assert run["initiator_user_id"] == "user" and run["context"] == {"action_id": "fake"}
    assert run["source"]["kind"] == "target" and run["source"]["verified"] and run["source"]["id"] == "target"
    runtime[0].append("没有报告的自然语言")
    outcome = await execute_next()
    assert not outcome.result["success"] and outcome.result["task_outcome"] == "incomplete"


@pytest.fixture
async def published(database, runtime, sample, analyst):
    """固定一份经过真实任务投递及审核的报告。"""
    await database.intel_targets.insert_one({"_id": "subject", "name": "调查对象", "deleted": False})
    req = request(1)
    req.task.source_kind, req.task.source_ref = "target", SourceRef(id="subject")
    runtime[0].extend([submission(1, sample), "已生成报告"])
    await AnalysisInvocationService.submit(req)
    generated = await execute_next()
    assert generated.status.value == "completed", generated.error_message
    report_id = generated.result["last_submission"]["report_id"]
    await decide_report(report_id, ReviewDecision(action="submit", expected_revision=1))
    await decide_report(report_id, ReviewDecision(action="publish", expected_revision=1, confirmed_facts=["f1"]))
    return report_id


async def test_scoped_knowledge_and_progressive_review(database, runtime, published, analyst):
    """E04 只复用同目标同工作区的已审事实，巡检只标记变化的引用。"""
    from datetime import datetime, timedelta

    from app.service.analyst.knowledge import reviewed_facts
    from app.service.analyst.reports import recheck_reports

    facts, _ = await reviewed_facts(analyst, "space", "subject")
    assert [item["id"] for item in facts] == ["f1"] and facts[0]["report_id"] == published
    assert not (await reviewed_facts(analyst, "elsewhere", "subject"))[0]
    req = request(2)
    req.task.source_kind, req.task.source_ref = "target", SourceRef(id="subject")
    ref = await AnalysisInvocationService.submit(req)
    run = await database.nanobot_runs.find_one({"_id": ref.run_id})
    assert run["knowledge_refs"] == [published] and "五月启动" in run["user_prompt"]
    assert "筹备日" not in run["user_prompt"] and "也许" not in run["user_prompt"]
    await database.wiki_pages.update_one({"_id": "page"}, {"$inc": {"revision": 1}})
    await database.analysis_reports.update_one({}, {"$set": {"next_check_at": datetime.now() - timedelta(days=1)}})
    await recheck_reports()
    assert not (await reviewed_facts(analyst, "space", "subject"))[0]
    report = await database.analysis_reports.find_one({"_id": published})
    assert report["status"] == "published" and [issue["conclusion_id"] for issue in report["checks"]] == ["f1"]
    assert (await execute_next()).status.value == "failed" and len(runtime[1]) == 2


@pytest.mark.parametrize("kind", ["wiki", "evidence"])
async def test_explicit_transfer_exactly_once_and_revision_conflict(database, runtime, published, kind):
    """E03 同一写入重复发起仅新增一项，审批期间修订漂移不能覆盖。"""
    from app.schemas.agent.investigation import ReportTransfer
    from app.schemas.evidence import EvidenceGraph
    from app.service import evidence
    from app.service.analyst.hitl import HitlService
    from app.service.analyst.knowledge import propose_transfer
    from app.service.wiki.wiki_page_service import WikiPageService

    if kind == "wiki":
        key = (await WikiPageService.create_page(title="目标页面")).id
        collection = database.wiki_pages
        tool = "wiki_edit"
    else:
        key = (await evidence.write_chain(EvidenceGraph(title="目标链"), "user"))["id"]
        collection = database.evidence_chains
        tool = "evidence_save"
    await database.nanobot_agents.update_one({}, {"$push": {"tools": tool}})
    await database.nanobot_workspaces.update_one({}, {"$push": {"enabled_tools": tool}})
    data = ReportTransfer(kind=kind, target_id=key, expected_revision=1, conclusion_ids=["f1"])
    with pytest.raises(BadRequestException):
        await propose_transfer(published, data.model_copy(update={"conclusion_ids": ["h1"]}))
    for revision in (1, 2):
        data.expected_revision = revision
        first = await propose_transfer(published, data)
        assert first == await propose_transfer(published, data)
        waiting = await execute_next()
        assert waiting.status.value == "awaiting_approval", waiting.error_message
        if revision == 2:
            await collection.update_one({"_id": key}, {"$inc": {"revision": 1}})
        await HitlService.submit_decisions("agent", first.session_id, waiting.pending_approval["approval_request_id"],
                                           [{"action": "approve"}], "reviewer")
        outcome = await execute_next()
        assert outcome.result["payload"]["status"] == ("success" if revision == 1 else "conflict"), outcome.result
        assert first == await propose_transfer(published, data)
        row = await collection.find_one({"_id": key})
        assert row["revision"] == revision + 1
        items = row["content_tree"]["children"] if kind == "wiki" else row["nodes"]
        assert len(items) == 1 and "五月启动" in str(items[0])
        assert (await inspect_report(published))["status"] == "published"
    assert len(runtime[1]) == 2
    assert await database.nanobot_tool_executions.count_documents({"tool_name": tool, "status": "succeeded"}) == 1


@pytest.mark.parametrize("kind", ["article", "forum"])
async def test_entity_entry_and_source_overlay(database, isolated_index, runtime, analyst, monkeypatch, kind):
    """正式任务保存文章或论坛真实版本，安全正文发生编辑后引用失效。"""
    from app.service.analyst import sources

    client, index = isolated_index
    await client.index(index=index, id="item", document={"safe_raw_content": "原始内容", "nsfw": False})

    class IsolatedSource:
        async def get(self, *, index: str, **kwargs):
            """仅从本次验收创建的临时索引取数。"""
            assert index == kind
            return await client.get(index=isolated_index[1], **kwargs)

    monkeypatch.setattr(sources, "get_es", IsolatedSource)
    req = request(1)
    req.task.source_kind, req.task.source_ref = "entity", SourceRef(id="item", entity_type=kind)
    ref = await AnalysisInvocationService.submit(req)
    task = await database.analysis_tasks.find_one({"_id": ref.task_id})
    assert task["source"]["entity_type"] == kind
    before = task["source"]["version"]
    await database.safe_content_edits.insert_one({"_id": f"{kind}:item", "version": "new", "content": "人工校订"})
    version, row = await sources.read_source(analyst, kind, "item")
    assert version != before and row["safe_raw_content"] == "人工校订"


async def test_task_progress_order_and_readonly_retry(database, runtime, sample, analyst):
    """排队、审批、恢复和完成按顺序投影，过期状态不能覆盖草稿或已发布版本。"""
    from app.service.analyst.hitl import HitlService
    from app.service.analyst.investigation import project_task
    from test_worker import create_request

    runtime[0].extend([create_request(8), submission(2, sample), "已取得结果"])
    req = request(9, approval_policy="auto_readonly")
    ref = await AnalysisInvocationService.submit(req)
    retry = await AnalysisInvocationService.submit(req)
    assert ref == retry and ref.approval_policy == "auto_readonly"

    async def progress():
        """读取本次调查在详情页和列表共用的任务进度。"""
        row = await database.analysis_tasks.find_one({"_id": ref.task_id})
        return row["progress"]

    assert await progress() == "queued"
    waiting = await execute_next()
    assert await progress() == "awaiting_approval"
    old = waiting.model_dump(mode="python", by_alias=True)
    await HitlService.submit_decisions(
        ref.agent_id, ref.session_id, waiting.pending_approval["approval_request_id"], [{"action": "approve"}], "user",
    )
    await project_task(old)
    assert await progress() == "queued"
    final = await execute_next()
    assert final.result["task_outcome"] == "succeeded"
    await project_task(old)
    assert await progress() == "draft"


@pytest.mark.parametrize("limited", [True, False])
async def test_intermediate_without_final_is_partial(database, runtime, analyst, limited):
    """阶段发现可以在超限和正常结束时查看，不能作为最终报告发布。"""
    finding = {"type": "finding", "version": 1, "finding": "阶段成果"}
    runtime[0].extend([submission(1, finding, "intermediate"), "已全部完成"])
    req = request(1, budget_limits={"model_calls": 1} if limited else {})
    await AnalysisInvocationService.submit(req)
    run = await execute_next()
    assert run.status.value == "failed" and run.result["task_outcome"] == "partial", run.result
    assert not run.result["success"] and run.result["payload"] == finding
    assert run.result["last_submission"]["run_id"] == run.id
    assert (run.result["stop_reason"] == "budget_exhausted") == limited
    assert await database.analysis_reports.count_documents({}) == 0


async def test_report_retention_rechecks_sources_before_download(database, runtime, sample, analyst, monkeypatch):
    """报告保留附件跨过临时过期时间，来源不可见时禁止凭旧编号取回正文。"""
    from datetime import datetime, timedelta
    from hashlib import sha256
    from unittest.mock import AsyncMock

    from app.service.analyst import artifacts, sources
    from app.utils import cos

    ref = await AnalysisInvocationService.submit(request(1))
    content = "报告附件样本".encode()
    download = AsyncMock(return_value=content)
    monkeypatch.setattr(cos, "download_bytes", download)
    monkeypatch.setattr(cos, "delete_file", AsyncMock(side_effect=AssertionError("保留的附件不应被清理")))
    await database.analysis_artifacts.insert_one({
        "_id": "attachment", "session_id": ref.session_id, "run_id": ref.run_id, "workspace_id": "space",
        "owner_user_id": "user", "required_permissions": [], "state": "ready", "key": "mock-object",
        "expires_at": datetime.now() + timedelta(hours=1), "sha256": sha256(content).hexdigest(),
    })
    runtime[0].extend([submission(1, {**sample, "artifact_ids": ["attachment"]}), "完成报告"])
    run = await execute_next()
    report_id = run.result["last_submission"]["report_id"]
    await database.analysis_artifacts.update_one({}, {"$set": {"expires_at": datetime.now() - timedelta(hours=1)}})
    await artifacts.expire_artifacts()
    assert (await database.analysis_artifacts.find_one({}))["retained_by"] == [report_id]
    assert (await artifacts.read_text("attachment", ref.run_id, "user", 0, 100))["content"] == content.decode()
    await database.wiki_pages.delete_one({"_id": "page"})
    with pytest.raises(ForbiddenException):
        await artifacts.read_text("attachment", ref.run_id, "user", 0, 100)
    monkeypatch.setattr(sources, "read_source", AsyncMock(side_effect=ForbiddenException("已撤权")))
    report = await inspect_report(report_id)
    assert report["restricted"] and "payload" not in report
    with pytest.raises(ForbiddenException):
        await artifacts.read_text("attachment", ref.run_id, "user", 0, 100)
    download.assert_awaited_once_with("mock-object")
    cos.delete_file.assert_not_awaited()
