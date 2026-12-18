"""使用临时用户、登录会话和真实路由，在隔离库验证可见范围与运行协议。"""

from datetime import datetime, timedelta
from secrets import token_urlsafe

import httpx
import pytest

from app.core.config import settings
from app.main import app
from app.models.auth.group import GroupModel
from app.models.auth.permission_code import PermissionCodeModel
from app.models.auth.user import UserModel
from app.service.analyst.access import EXECUTE, READ
from app.service.analyst.runtime_store import AnalystRuntimeStore
from app.service.auth.session import create_user_session
from app.utils import status_codes
from tests.analyst.acceptance.test_worker import create_request, execute_next


@pytest.fixture
async def accounts(database, runtime, monkeypatch):
    """随机签名密钥，仅向当前测试库发放有效会话。"""
    monkeypatch.setattr(settings, "AUTH_SECRET_KEY", token_urlsafe(48))
    view = [READ, "operation:evidence:chain:read", "operation:agent:report:read"]
    decide = ["operation:agent:approval:execute", "operation:agent:cancel:execute"]
    roles = {
        "operator": [*view, EXECUTE, "operation:evidence:chain:create", "operation:agent:report:create"],
        "reader": view, "approver": [*view, *decide], "other": [*view, *decide, EXECUTE],
    }
    for code in set().union(*roles.values()):
        await PermissionCodeModel(_id=code, perm_key=code, name=code, category="operation", source="standard",
                                  backend_enforced=True).insert()
    result = {}
    for name in [*roles, "user"]:
        if name in roles:
            await GroupModel(_id=name, group_name=name, display_name=name, permissions=roles[name]).insert()
            await UserModel(_id=name, username=name, display_name=name, password_hash="不可用", groups=[name]).insert()
        user = await UserModel.get(name)
        token, _ = await create_user_session(user, login_ip=None, user_agent="隔离验收")
        result[name] = {"Authorization": "Bearer " + token}
    await database.nanobot_workspaces.update_one({"_id": "space"}, {"$set": {
        "member_user_ids": ["operator", "reader", "approver"], "auto_approve_tools": ["evidence_create"],
    }})
    return result


@pytest.fixture
async def api(accounts):
    """只挂接 ASGI 路由，不启动系统后台任务或连接业务库。"""
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test" + settings.API_V1_STR) as client:
        yield client


async def test_legacy_start_message_and_resource_scope(api, accounts, database, runtime):
    """旧请求不必携带任何新字段，只有显式成员可读，权限收窄后不返回内容或总数。"""
    responses, calls = runtime
    responses.extend(["首次回答", "续聊回答"])
    owner = {**accounts["operator"], "X-Safe-Mode": "1"}
    reader, other = accounts["reader"], accounts["other"]
    initial = {"agent_id": "agent", "user_prompt": "原有问答入口", "auto_approve": True,
               "injection_param": {"safe_mode": False, "initiator_user_id": "user", "workspace_id": "other", "id": "allowed"}}
    result = (await api.post("/agent/start", json=initial, headers=owner)).json()
    assert result["code"] == 0, result
    ref = result["data"]
    run = await AnalystRuntimeStore.get(ref["run_id"])
    assert run.initiator_user_id == "operator" and run.workspace_id == "space"
    assert run.safe_mode and run.context == {"id": "allowed"} and not run.auto_approve
    assert run.source == {"kind": "manual", "verified": True}
    assert ref["approval_policy"] == "manual"
    assert (await execute_next()).status.value == "completed"
    args = {"agent_id": "agent", "session_id": ref["session_id"]}
    path = "/agent/sessions/" + args["session_id"]
    assert (await api.get(path, headers=reader)).json()["data"]["result"]["user_markdown"] == "首次回答"
    assert (await api.get(path, headers=other)).json()["code"] == status_codes.NOT_FOUND_SESSION
    assert (await api.get("/agent/sessions", headers=other)).json()["data"]["total"] == 0
    assert (await api.get("/agent/sessions", headers=reader)).json()["data"]["total"] == 1
    assert (await api.post("/agent/start", json=initial, headers=other)).json()["code"] != 0
    follow = {**args, "user_prompt": "再问一次"}
    assert (await api.post("/agent/message", json=follow, headers=reader)).json()["code"] == status_codes.FORBIDDEN
    reply = (await api.post("/agent/message", json=follow, headers=accounts["operator"])).json()
    assert reply["code"] == 0 and reply["data"]["run_id"] != ref["run_id"]
    new = await execute_next()
    assert not new.safe_mode and new.generation == 2 and len(calls) == 2
    assert (await api.get(path, headers=owner)).json()["code"] == status_codes.NOT_FOUND_SESSION
    history = await api.get("/agent/runs/" + run.id, params=args, headers=reader)
    assert history.json()["data"]["result"]["user_markdown"] == "首次回答"
    assert "api_key" not in history.text and "lease_token" not in history.text
    await database.nanobot_tool_executions.insert_one({
        "run_id": run.id, **args, "operation_id": "test-op", "tool_name": "wiki_edit", "status": "unknown",
        "result": {"private": "回执私有内容"}, "lease_token": "凭据", "arguments_hash": "参数摘要",
    })
    receipts = {**args, "operation_id": "test-op"}
    view = await api.get("/agent/runs/" + run.id, params=receipts, headers=reader)
    assert view.json()["data"]["receipts"] == [
        {"operation_id": "test-op", "tool_name": "wiki_edit", "status": "unknown"}
    ]
    assert all(word not in view.text for word in ("回执私有内容", "凭据", "参数摘要"))
    assert (await api.get("/agent/runs/" + new.id, params=receipts, headers=reader)).json()["data"]["receipts"] == []
    assert not (await api.get("/agent/runs/" + run.id, params=receipts, headers=other)).json().get("data")
    params = {**args, "before_seq": 9999, "limit": 80}
    replay = await api.get("/agent/status", params=params, headers=reader)
    assert replay.headers.get("X-Analysis-Cursor") == "1"
    assert "event: replay_end" in replay.text and "续聊回答" in replay.text
    assert "debug_prompt" not in replay.text
    await database.nanobot_workspaces.update_one({"_id": "space"}, {"$pull": {"member_user_ids": "reader"}})
    denied = await api.get("/agent/status", params=params, headers=reader)
    assert denied.json()["code"] != 0 and "回答" not in denied.text
    assert (await api.get("/agent/sessions", headers=reader)).json()["data"]["total"] == 0
    invalid = await api.get("/agent/status", params=params,
                            headers={**accounts["operator"], "Last-Event-ID": "1xyz"})
    assert invalid.json()["code"] == status_codes.INVALID_ARGUMENT


async def test_decision_matrix_and_revoked_operator(api, accounts, database, runtime):
    """只读、异区和执行者都不能代批，已授权的决定不能替代被撤销的写权限。"""
    responses, _ = runtime
    responses.extend([create_request(1), "没有写入"])
    data = {"agent_id": "agent", "user_prompt": "执行写入", "auto_approve": True}
    ref = (await api.post("/agent/start", json=data, headers=accounts["operator"])).json()["data"]
    waiting = await execute_next()
    assert waiting.status.value == "awaiting_approval" and not waiting.auto_approve
    args = {"agent_id": "agent", "session_id": ref["session_id"], "run_id": ref["run_id"]}
    decide = {**args, "approval_request_id": waiting.pending_approval["approval_request_id"],
              "decisions": [{"action": "approve"}]}
    for role in ("operator", "reader", "other"):
        response = (await api.post("/agent/approve", json=decide, headers=accounts[role])).json()
        assert response["code"] != 0 and not response.get("data")
        cancel = (await api.post("/agent/cancel", json=args, headers=accounts[role])).json()
        assert cancel["code"] != 0 or not cancel["data"]["cancelled"]
    assert (await AnalystRuntimeStore.get(ref["run_id"])).status.value == "awaiting_approval"
    for _ in range(2):
        result = await api.post("/agent/approve", json=decide, headers=accounts["approver"])
        assert result.json()["code"] == 0, result.json()
    await database.auth_groups.update_one({"_id": "operator"}, {"$pull": {"permissions": "operation:evidence:chain:create"}})
    run = await execute_next()
    assert run.status.value == "failed" and run.resume_count == 1
    assert await database.nanobot_approvals.count_documents({"resolver_user_id": "approver"}) == 1
    assert not await database.nanobot_tool_executions.find_one({"status": "succeeded"})
    assert not await database.evidence_chains.find_one({})
    again = (await api.post("/agent/start", json=data, headers=accounts["operator"])).json()["data"]
    cancelled = (await api.post("/agent/cancel", json=again, headers=accounts["approver"])).json()
    assert cancelled["data"]["cancelled"] and not await AnalystRuntimeStore.claim_next("ignored")


async def test_scoped_metrics_queue_and_prices(api, accounts, database, runtime):
    """预警只包含可见队列，调用归档不重复计算，普通成员不能修改计价依据。"""
    responses, _ = runtime
    responses.append("完成")
    period = {"start": datetime.now() - timedelta(days=1), "end": datetime.now() + timedelta(days=1)}
    body = {"kind": "price", "key": "fixture", "input": 2, "output": 3, "cached": 1}
    assert (await api.post("/studio/pricing", json=body)).json()["code"] != 0
    reader = accounts["reader"]
    assert (await api.post("/studio/pricing", json=body, headers=reader)).json()["code"] == status_codes.FORBIDDEN
    assert (await api.post("/studio/pricing", json=body, headers=accounts["user"])).json()["code"] == 0
    ref = (await api.post("/agent/start", json={"agent_id": "agent"}, headers=accounts["operator"])).json()["data"]
    await database.nanobot_runs.update_one({"_id": ref["run_id"]}, {
        "$set": {"queued_at": datetime.now() - timedelta(hours=1)}
    })
    view = (await api.get("/studio/metrics", params=period, headers=reader)).json()["data"]
    assert view["queue"]["offline"] and view["queue"]["queued"] == 1
    assert view["summary"]["qa"]["runs"] == 1 and view["summary"]["qa"]["terminal"] == 0
    for headers in ({}, accounts["other"]):
        hidden = (await api.get("/studio/metrics", params=period, headers=headers)).json()["data"]
        assert not hidden["queue"]["queued"] and not hidden["config"] and not hidden["runs"]
        assert hidden["published"] == 0 and not hidden["models"]
    await database.analysis_workers.insert_one({"_id": "online", "protocol_version": 2, "heartbeat": datetime.now()})
    assert not (await api.get("/studio/metrics", params=period, headers=reader)).json()["data"]["queue"]["offline"]
    run = await execute_next()
    assert run.status.value == "completed"
    view = (await api.get("/studio/metrics", params=period, headers=reader)).json()["data"]
    assert view["summary"]["qa"]["assessed"] == view["summary"]["qa"]["succeeded"] == 1
    assert view["runs"][0]["model_inferred"] is False and view["runs"][0]["mode"] == "qa"
    await database.studio_totals.insert_one({"_id": run.id, "groups": view["runs"][0]["groups"]})
    current = (await api.get("/studio/metrics", params=period, headers=reader)).json()["data"]["runs"][0]
    assert sum(group["calls"] for group in current["groups"]) == 1


async def test_authorized_tool_manifest_before_discovery(api, accounts, database, runtime, monkeypatch):
    """没有外发权限时不建立 MCP 连接，工具快照也不出现未获授权的修改能力。"""
    from unittest.mock import AsyncMock
    from app.service.nanobot.agent.tools import mcp

    connect = AsyncMock(side_effect=AssertionError("不应建立外部连接"))
    monkeypatch.setattr(mcp, "connect_mcp_servers", connect)
    await database.nanobot_workspaces.update_one({}, {"$set": {"enabled_mcp_servers": {
        "outside": {"url": "http://127.0.0.1:1", "read_only_tools": ["mcp_outside_search"]},
    }}, "$addToSet": {"enabled_tools": "web_fetch"}})
    await database.nanobot_agents.update_one({}, {
        "$set": {"mcp_servers": ["outside"]}, "$addToSet": {"tools": "web_fetch"}
    })
    runtime[0].append("仅查阅授权材料")
    await api.post("/agent/start", json={"agent_id": "agent"}, headers=accounts["operator"])
    run = await execute_next()
    snapshot = await database.analysis_run_snapshots.find_one({"run_id": run.id})
    config = snapshot["content"]["agent"]
    assert not config["mcp_servers"] and not {"web_fetch", "modify_entity"}.intersection(config["tools"])
    assert "evidence_create" in config["tools"]
    connect.assert_not_awaited()
    assert run.snapshot["effective_tools_hash"] == run.checkpoint["effective_tools_hash"]


async def test_task_links_obey_later_session_permissions(api, accounts, database, runtime, sample):
    """任务创建后引用受限来源，原任务仍可见，但不得披露后续运行与发布标识。"""
    from test_investigation import submission
    from app.schemas.agent.investigation import ReviewDecision
    from app.service.analyst.access import AnalysisScope, scope
    from app.service.analyst.reports import decide_report

    runtime[0].extend([submission(1, sample), "报告已完成"])
    data = {"agent_id": "agent", "user_prompt": "核实", "mode": "formal", "request_id": "initial",
            "task": {"title": "调查", "goal": "核对", "scope": "活动", "expected": "启动时间"}}
    ref = (await api.post("/agent/start", json=data, headers=accounts["user"])).json()["data"]
    run = await execute_next()
    report_id = run.result["last_submission"]["report_id"]
    token = scope.set(AnalysisScope("user", frozenset({"*"})))
    try:
        await decide_report(report_id, ReviewDecision(action="submit", expected_revision=1))
        await decide_report(report_id, ReviewDecision(action="publish", expected_revision=1, confirmed_facts=["f1"]))
    finally:
        scope.reset(token)
    path = "/agent/tasks/" + ref["task_id"]
    for url in ("/agent/tasks", path):
        view = await api.get(url, headers=accounts["reader"])
        assert view.json()["code"] == 0 and "restricted" in view.text, view.text
        assert all(term not in view.text for term in (
            run.id, run.session_id, report_id, "published_revision", "progress_seq", "request_digest",
        ))
        authorized = await api.get(url, headers=accounts["user"])
        assert report_id in authorized.text and run.id in authorized.text
    assert (await api.get("/agent/tasks", headers=accounts["other"])).json()["data"]["total"] == 0
    assert not (await api.get("/agent/reports/" + report_id, headers=accounts["reader"])).json().get("data")
    await database.nanobot_sessions.insert_one({
        "_id": "open", "task_id": ref["task_id"], "owner_user_id": "user", "workspace_id": "space",
    })
    await database.nanobot_runs.insert_one({
        "_id": "newer", "task_id": ref["task_id"], "session_id": "open", "previous_run_id": run.id,
    })
    view = (await api.get(path, headers=accounts["reader"])).json()["data"]
    assert view["runs"] == [{"_id": "newer", "session_id": "open"}]


async def test_deleted_source_hides_session_replay_and_borrowed_history(api, accounts, database, runtime, sample):
    """删除来源后保留报告版本及问题编号，旧会话、运行和历史材料均不得绕过来源复核。"""
    from test_investigation import submission

    author = accounts["user"]
    marker = "需要保护的历史结论"
    runtime[0].extend([submission(1, sample), marker])
    spec = {"title": "来源复核", "goal": "核对", "scope": "活动", "expected": "启动时间"}
    data = {"agent_id": "agent", "user_prompt": "核实", "mode": "formal", "request_id": "original", "task": spec}
    ref = (await api.post("/agent/start", json=data, headers=author)).json()["data"]
    run = await execute_next()
    report_id = run.result["last_submission"]["report_id"]
    args = {"agent_id": "agent", "session_id": ref["session_id"]}
    detail = "/agent/sessions/" + ref["session_id"]
    assert marker in (await api.get(detail, headers=author)).text
    linked = {**data, "request_id": "linked", "task": {**spec, "context_session_id": ref["session_id"]}}
    borrowed = (await api.post("/agent/start", json=linked, headers=author)).json()["data"]
    pending = await database.nanobot_runs.find_one({"_id": borrowed["run_id"]})
    assert marker in pending["user_prompt"]
    old = await database.wiki_pages.find_one_and_delete({"_id": "page"})
    report = (await api.get("/agent/reports/" + report_id, headers=author)).json()["data"]
    assert report["restricted"] and "payload" not in report
    assert [(issue["conclusion_id"], issue["code"]) for issue in report["checks"]] == [("f1", "deleted")]
    listing = await api.get("/agent/sessions", headers=author)
    assert listing.json()["data"]["total"] == 2 and marker not in listing.text and "五月启动" not in listing.text
    for path, params in (
        (detail, {}), ("/agent/sessions/" + borrowed["session_id"], {}),
        ("/agent/runs/" + run.id, args), ("/agent/status", {**args, "before_seq": 500}),
    ):
        response = await api.get(path, params=params, headers=author)
        assert response.json()["code"] != 0 and marker not in response.text and "五月启动" not in response.text
    follow = await api.post("/agent/message", json={**args, "user_prompt": "继续"}, headers=author)
    assert follow.json()["code"] != 0
    again = await api.post("/agent/start", json={**linked, "request_id": "blocked"}, headers=author)
    assert again.json()["code"] != 0 and await database.nanobot_runs.count_documents({}) == 2
    assert (await execute_next()).status.value == "failed" and len(runtime[1]) == 2
    await database.wiki_pages.insert_one(old)
    assert marker in (await api.get(detail, headers=author)).text
    assert (await api.get("/agent/reports/" + report_id, headers=author)).json()["data"]["payload"]["summary"]
