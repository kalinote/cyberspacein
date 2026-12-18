"""MIGRATION_PLAN §12.13：/agent/start /agent/approve 路由契约测试（不连 DB）。"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import app.utils.status_codes as status_codes
from app.api.v1.endpoints import agent as agent_ep
import app.api.v1.endpoints.agent.runtime as runtime_ep
from app.schemas.agent.nanobot_agent import AgentServiceError
from app.service import analysis_invocation


@pytest.fixture(autouse=True)
def _mock_session_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """阻止路由契约测试访问真实 Beanie 会话集合。"""

    async def _find_one(_query: dict):
        return None

    monkeypatch.setattr(
        analysis_invocation.NanobotSessionModel,
        "find_one",
        _find_one,
    )


def _app() -> TestClient:
    app = FastAPI()
    app.include_router(agent_ep.router, prefix="/api/v1")
    return TestClient(app)


def test_route_start_success(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _app()

    async def _start_agent(*, agent_id: str, user_prompt: str, context: dict, auto_approve: bool = False, initiator_user_id: str | None = None):
        assert agent_id == "a1"
        assert user_prompt == "hi"
        assert context["k"] == "v"
        assert auto_approve is False
        from app.schemas.agent.agent import AnalysisInvocationRef

        return AnalysisInvocationRef(agent_id=agent_id, session_id="s1", run_id="run1")

    monkeypatch.setattr(runtime_ep.AnalystService, "start_agent", _start_agent)
    r = client.post(
        "/api/v1/agent/start",
        json={"agent_id": "a1", "user_prompt": "hi", "injection_param": {"k": "v"}},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == 0
    assert body["data"]["agent_id"] == "a1"
    assert body["data"]["session_id"] == "s1"


def test_route_start_merge_user_prompts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _app()

    class _FakeAgent:
        prompt_template_id = "tpl1"

    class _FakeTemplate:
        user_prompt = "模板任务 {{ k }}"

    async def _agent_find_one(query: dict):
        assert query == {"_id": "a1"}
        return _FakeAgent()

    async def _tpl_find_one(query: dict):
        assert query == {"_id": "tpl1"}
        return _FakeTemplate()

    async def _start_agent(*, agent_id: str, user_prompt: str, context: dict, auto_approve: bool = False, initiator_user_id: str | None = None):
        assert agent_id == "a1"
        assert context["k"] == "v"
        assert user_prompt == "模板任务 v\n\n补充说明 v"
        from app.schemas.agent.agent import AnalysisInvocationRef

        return AnalysisInvocationRef(agent_id=agent_id, session_id="s-merge", run_id="run1")

    monkeypatch.setattr(runtime_ep.NanobotAgentModel, "find_one", _agent_find_one)
    monkeypatch.setattr(runtime_ep.AgentPromptTemplateModel, "find_one", _tpl_find_one)
    monkeypatch.setattr(runtime_ep.AnalystService, "start_agent", _start_agent)
    r = client.post(
        "/api/v1/agent/start",
        json={
            "agent_id": "a1",
            "user_prompt": "补充说明 {{ k }}",
            "injection_param": {"k": "v"},
            "merge_user_prompts": True,
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == 0
    assert body["data"]["session_id"] == "s-merge"


def test_route_start_merge_user_prompts_requires_user_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _app()
    r = client.post(
        "/api/v1/agent/start",
        json={
            "agent_id": "a1",
            "user_prompt": "   ",
            "injection_param": {},
            "merge_user_prompts": True,
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == status_codes.INVALID_ARGUMENT
    assert "merge_user_prompts" in body["message"]


def test_route_start_prompt_can_be_empty_and_fallback_and_inject(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _app()

    class _FakeAgent:
        prompt_template_id = "tpl1"

    class _FakeTemplate:
        user_prompt = "你好 {{ k }} {{ missing }}"

    async def _agent_find_one(query: dict):
        assert query == {"_id": "a1"}
        return _FakeAgent()

    async def _tpl_find_one(query: dict):
        assert query == {"_id": "tpl1"}
        return _FakeTemplate()

    async def _start_agent(*, agent_id: str, user_prompt: str, context: dict, auto_approve: bool = False, initiator_user_id: str | None = None):
        assert agent_id == "a1"
        assert context["k"] == "v"
        assert user_prompt == "你好 v !字段丢失或不存在!"
        from app.schemas.agent.agent import AnalysisInvocationRef

        return AnalysisInvocationRef(agent_id=agent_id, session_id="s2", run_id="run1")

    monkeypatch.setattr(runtime_ep.NanobotAgentModel, "find_one", _agent_find_one)
    monkeypatch.setattr(runtime_ep.AgentPromptTemplateModel, "find_one", _tpl_find_one)
    monkeypatch.setattr(runtime_ep.AnalystService, "start_agent", _start_agent)
    r = client.post(
        "/api/v1/agent/start",
        json={"agent_id": "a1", "user_prompt": "   ", "injection_param": {"k": "v"}},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == 0
    assert body["data"]["agent_id"] == "a1"
    assert body["data"]["session_id"] == "s2"


def test_route_approve_success(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _app()

    async def _submit(agent_id: str, session_id: str, approval_request_id: str, decisions: list[dict], resolver_user_id: str | None = None):
        assert agent_id == "a1"
        assert session_id == "s1"
        assert approval_request_id == "req-1"
        assert decisions == [{"id": "x", "approve": True}]

    monkeypatch.setattr(runtime_ep.AnalystService, "submit_approval", _submit)
    r = client.post(
        "/api/v1/agent/approve",
        json={
            "agent_id": "a1",
            "session_id": "s1",
            "approval_request_id": "req-1",
            "decisions": [{"id": "x", "approve": True}],
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == 0


def test_route_start_passes_auto_approve(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _app()

    async def _start_agent(*, agent_id: str, user_prompt: str, context: dict, auto_approve: bool = False, initiator_user_id: str | None = None):
        assert agent_id == "a1"
        assert user_prompt == "hi"
        assert auto_approve is True
        from app.schemas.agent.agent import AnalysisInvocationRef

        return AnalysisInvocationRef(agent_id=agent_id, session_id="s1", run_id="run1")

    monkeypatch.setattr(runtime_ep.AnalystService, "start_agent", _start_agent)
    r = client.post(
        "/api/v1/agent/start",
        json={
            "agent_id": "a1",
            "user_prompt": "hi",
            "injection_param": {},
            "auto_approve": True,
        },
    )
    assert r.status_code == 200
    assert r.json()["code"] == 0


def test_route_message_passes_auto_approve(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _app()

    async def _send_message(
        *,
        agent_id: str,
        session_id: str,
        user_prompt: str,
        context: dict,
        auto_approve: bool = False,
        initiator_user_id: str | None = None,
    ):
        assert agent_id == "a1"
        assert session_id == "s1"
        assert user_prompt == "续聊"
        assert auto_approve is True
        from app.schemas.agent.agent import AnalysisInvocationRef

        return AnalysisInvocationRef(agent_id=agent_id, session_id="s1", run_id="run1")

    monkeypatch.setattr(runtime_ep.AnalystService, "send_message", _send_message)
    r = client.post(
        "/api/v1/agent/message",
        json={
            "agent_id": "a1",
            "session_id": "s1",
            "user_prompt": "续聊",
            "injection_param": {},
            "auto_approve": True,
        },
    )
    assert r.status_code == 200
    assert r.json()["code"] == 0


def test_route_start_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _app()

    async def _start_agent(*, agent_id: str, user_prompt: str, context: dict, auto_approve: bool = False, initiator_user_id: str | None = None):
        raise AgentServiceError(status_codes.NOT_FOUND_AGENT, "Agent 不存在")

    monkeypatch.setattr(runtime_ep.AnalystService, "start_agent", _start_agent)
    r = client.post(
        "/api/v1/agent/start",
        json={"agent_id": "missing", "user_prompt": "hi", "injection_param": {}},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == status_codes.NOT_FOUND_AGENT


def test_route_approve_unknown_agent_404(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _app()

    async def _submit(agent_id: str, session_id: str, approval_request_id: str, decisions: list[dict], resolver_user_id: str | None = None):
        raise AgentServiceError(status_codes.NOT_FOUND_AGENT, "Agent 不存在")

    monkeypatch.setattr(runtime_ep.AnalystService, "submit_approval", _submit)
    r = client.post(
        "/api/v1/agent/approve",
        json={"agent_id": "missing", "session_id": "s0", "approval_request_id": "req-0", "decisions": []},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == status_codes.NOT_FOUND_AGENT

