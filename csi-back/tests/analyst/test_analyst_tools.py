"""MIGRATION_PLAN §12.15：业务工具（tools.py）。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from types import SimpleNamespace
from typing import Any, Iterable
from unittest.mock import AsyncMock

import pytest

import app.service.analyst.context as ctx
import app.service.analyst.hitl as hitl_module
import app.service.analyst.service as service_module
import app.service.analyst.tools as tools_module
import app.service.analyst.tools.submit_task_result as submit_task_result_module
import app.service.analyst.tools.write_todos as write_todos_module
from app.schemas.agent.hitl import HitlSource
from app.schemas.constants import EntityType, NanobotSessionStatusEnum
from app.service.analyst.hitl import HitlOutcome
from app.service.analyst.reports import report_summary


@dataclass
class FakeSessionDoc:
    id: str
    agent_id: str = "a1"
    status: NanobotSessionStatusEnum = NanobotSessionStatusEnum.RUNNING
    pending_approval: dict | None = None
    todos: list[dict] = field(default_factory=list)
    updated_at: datetime = field(default_factory=datetime.now)

    async def save(self) -> None:
        FakeNanobotSessionModel._docs[self.id] = self


class FakeNanobotSessionModel:
    _docs: dict[str, FakeSessionDoc] = {}

    @classmethod
    async def find_one(cls, query: dict[str, Any]) -> FakeSessionDoc | None:
        return cls._docs.get(query.get("_id"))

    @classmethod
    def get_motor_collection(cls) -> Any:
        class _Collection:
            async def update_one(
                self, query: dict[str, Any], update: dict[str, Any]
            ) -> Any:
                doc = cls._docs.get(query.get("_id"))
                if doc is None:
                    return SimpleNamespace(matched_count=0)
                for field_name, value in update.get("$set", {}).items():
                    setattr(doc, field_name, value)
                return SimpleNamespace(matched_count=1)

        return _Collection()


@pytest.fixture(autouse=True)
def _patch_session_model(monkeypatch: pytest.MonkeyPatch) -> Iterable[None]:
    FakeNanobotSessionModel._docs = {}
    monkeypatch.setattr(write_todos_module, "NanobotSessionModel", FakeNanobotSessionModel)
    monkeypatch.setattr(submit_task_result_module, "NanobotSessionModel", FakeNanobotSessionModel)
    yield


def _set_agent_ctx(agent_id: str = "a1", session_id: str = "s1") -> tuple[Any, Any]:
    t1 = ctx.current_agent_id.set(agent_id)
    t2 = ctx.current_session_id.set(session_id)
    return t1, t2


def _reset_agent_ctx(tokens: tuple[Any, Any]) -> None:
    t1, t2 = tokens
    ctx.current_session_id.reset(t2)
    ctx.current_agent_id.reset(t1)


@pytest.mark.parametrize(("raw", "expected"), [
    ("节点与原文未变，报告待人工审核。", "节点与原文未变。"),
    ("初版已作废，待人工审核。", "初版已作废。"),
    ("本报告已送审。开放日为五月十九日。", "开放日为五月十九日。"),
    ("日期有变。报告状态：已发布", "日期有变。"),
    ("报告待人工审核。", ""),
    ("公告已发布，申请仍待人工审核。", "公告已发布，申请仍待人工审核。"),
    ("原文为“已提交，报告待人工审核。”", "原文为“已提交，报告待人工审核。”"),
    ("审计报告已发布。该报告待人工审核。", "审计报告已发布。该报告待人工审核。"),
])
def test_report_summary(raw, expected):
    """只清理独立的报告流程短句，重复读取时结果稳定。"""
    assert report_summary(raw) == report_summary(expected) == expected


def test_tool_schemas_valid() -> None:
    for name, cls in tools_module.BUSINESS_TOOL_CLASSES.items():
        tool = cls()
        schema = tool.to_schema()
        json.dumps(schema, ensure_ascii=False)
        assert schema["type"] == "function"
        assert schema["function"]["name"] == tool.name == name


def test_build_business_tools_whitelist(monkeypatch: pytest.MonkeyPatch) -> None:
    warns: list[str] = []
    import app.service.analyst.tools.registry as registry_module

    monkeypatch.setattr(registry_module.logger, "warning", lambda msg: warns.append(str(msg)))
    tools = tools_module.build_business_tools(["notify_user", "write_todos", "unknown"])
    assert [t.name for t in tools] == ["notify_user", "write_todos"]
    assert warns and "unknown" in warns[0]


@pytest.mark.asyncio
async def test_get_current_time_returns_iso() -> None:
    out = await tools_module.GetCurrentTimeTool().execute()
    datetime.fromisoformat(out)


@pytest.mark.asyncio
async def test_get_entity_missing_type() -> None:
    out = await tools_module.GetEntityTool().execute(entity_type="x", entity_uuid="1")
    assert "不支持的实体类型" in out


@pytest.mark.asyncio
async def test_get_entity_es_not_initialized(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.db.elasticsearch.get_es", lambda: None)
    out = await tools_module.GetEntityTool().execute(entity_type=EntityType.ARTICLE.value, entity_uuid="1")
    assert "Elasticsearch 未初始化" in out


@pytest.mark.asyncio
async def test_get_entity_success(monkeypatch: pytest.MonkeyPatch) -> None:
    class _ES:
        async def get(self, **kw):
            assert kw["index"] == "article" and kw["id"] == "1"
            assert "_source_includes" not in kw
            return {"_source": {"k": "v"}}

    monkeypatch.setattr("app.db.elasticsearch.get_es", lambda: _ES())
    out = await tools_module.GetEntityTool().execute(entity_type=EntityType.ARTICLE.value, entity_uuid="1")
    assert json.loads(out) == {"k": "v"}


@pytest.mark.asyncio
async def test_get_entity_with_fields_passes_source_includes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    class _ES:
        async def get(self, **kw):
            captured.clear()
            captured.update(kw)
            return {"_source": {"clean_content": "正文"}}

    monkeypatch.setattr("app.db.elasticsearch.get_es", lambda: _ES())
    out = await tools_module.GetEntityTool().execute(
        entity_type=EntityType.ARTICLE.value,
        entity_uuid="1",
        fields=["clean_content", "title"],
    )
    assert captured["_source_includes"] == ["clean_content", "title"]
    assert json.loads(out) == {"clean_content": "正文"}


@pytest.mark.asyncio
async def test_get_entity_es_exception_returns_error_str(monkeypatch: pytest.MonkeyPatch) -> None:
    class _ES:
        async def get(self, *, index: str, id: str):
            raise RuntimeError("boom")

    monkeypatch.setattr("app.db.elasticsearch.get_es", lambda: _ES())
    out = await tools_module.GetEntityTool().execute(entity_type=EntityType.ARTICLE.value, entity_uuid="1")
    assert out.startswith("[错误] 查询实体失败:")


@pytest.mark.asyncio
async def test_get_entity_oversize_returns_field_lengths(monkeypatch: pytest.MonkeyPatch) -> None:
    big_content = "x" * 17000

    class _ES:
        async def get(self, **kw):
            return {"_source": {"raw_content": big_content, "title": "短标题"}}

    monkeypatch.setattr("app.db.elasticsearch.get_es", lambda: _ES())
    out = await tools_module.GetEntityTool().execute(
        entity_type=EntityType.ARTICLE.value,
        entity_uuid="1",
    )
    assert out.startswith("[错误]")
    assert "超过工具结果上限" in out
    assert "raw_content: 原 17000" in out
    assert "title: 原" in out


@pytest.mark.asyncio
async def test_get_entity_limits_reduces_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    big_content = "a" * 17000

    class _ES:
        async def get(self, **kw):
            return {"_source": {"raw_content": big_content, "title": "t"}}

    monkeypatch.setattr("app.db.elasticsearch.get_es", lambda: _ES())
    out = await tools_module.GetEntityTool().execute(
        entity_type=EntityType.ARTICLE.value,
        entity_uuid="1",
        limits={"raw_content": {"offset": 0, "limit": 100}},
    )
    data = json.loads(out)
    assert data["raw_content"] == "a" * 100
    assert data["title"] == "t"


@pytest.mark.asyncio
async def test_get_entity_limits_still_oversize_reports_both_lengths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    big_content = "b" * 17000

    class _ES:
        async def get(self, **kw):
            return {"_source": {"raw_content": big_content}}

    monkeypatch.setattr("app.db.elasticsearch.get_es", lambda: _ES())
    out = await tools_module.GetEntityTool().execute(
        entity_type=EntityType.ARTICLE.value,
        entity_uuid="1",
        limits={"raw_content": {"offset": 0, "limit": 17000}},
    )
    assert out.startswith("[错误]")
    assert "raw_content: 原 17000，截取后 17000" in out


@pytest.mark.asyncio
async def test_get_entity_limits_extra_key_no_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class _ES:
        async def get(self, **kw):
            return {"_source": {"title": "完整标题"}}

    monkeypatch.setattr("app.db.elasticsearch.get_es", lambda: _ES())
    out = await tools_module.GetEntityTool().execute(
        entity_type=EntityType.ARTICLE.value,
        entity_uuid="1",
        limits={"not_in_source": {"offset": 0, "limit": 10}},
    )
    assert json.loads(out) == {"title": "完整标题"}


@pytest.mark.asyncio
async def test_tool_requires_context_var() -> None:
    with pytest.raises(RuntimeError):
        await tools_module.WriteTodosTool().execute(todos=[])


@pytest.mark.asyncio
async def test_write_todos_updates_db_and_broadcasts(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeNanobotSessionModel._docs["s1"] = FakeSessionDoc(id="s1", agent_id="a1")
    tokens = _set_agent_ctx()
    calls: list[tuple[str, str, Any]] = []

    async def _broadcast(agent_id: str, event: str, data: Any, *, persist: bool = True) -> None:
        calls.append((agent_id, event, data))

    monkeypatch.setattr(service_module.AnalystService, "broadcast_sse", _broadcast)
    try:
        out = await tools_module.WriteTodosTool().execute(
            todos=[{"content": "x", "status": "pending"}]
        )
    finally:
        _reset_agent_ctx(tokens)

    assert "已更新待办 1 条" in out
    assert FakeNanobotSessionModel._docs["s1"].todos[0]["content"] == "x"
    assert calls and calls[0][1] == "todos"
    assert calls[0][2]["todos"][0]["status"] == "pending"


@pytest.mark.asyncio
async def test_write_todos_normalizes_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeNanobotSessionModel._docs["s1"] = FakeSessionDoc(id="s1", agent_id="a1")
    tokens = _set_agent_ctx()
    monkeypatch.setattr(service_module.AnalystService, "broadcast_sse", AsyncMock())
    try:
        await tools_module.WriteTodosTool().execute(
            todos=[{"id": 1, "content": "  hello  ", "status": "completed", "x": "y"}]
        )
    finally:
        _reset_agent_ctx(tokens)
    todo = FakeNanobotSessionModel._docs["s1"].todos[0]
    assert set(todo.keys()) == {"id", "content", "status", "updated_at"}
    assert todo["id"] == "1"
    assert todo["content"] == "hello"


@pytest.mark.asyncio
async def test_write_todos_session_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    tokens = _set_agent_ctx(agent_id="a1", session_id="missing")
    monkeypatch.setattr(service_module.AnalystService, "broadcast_sse", AsyncMock())
    try:
        out = await tools_module.WriteTodosTool().execute(todos=[])
    finally:
        _reset_agent_ctx(tokens)
    assert "当前会话不存在" in out


@pytest.mark.asyncio
async def test_notify_user_broadcasts(monkeypatch: pytest.MonkeyPatch) -> None:
    tokens = _set_agent_ctx()
    calls: list[tuple[str, str, Any]] = []

    async def _broadcast(agent_id: str, event: str, data: Any, *, persist: bool = True) -> None:
        calls.append((agent_id, event, data))

    monkeypatch.setattr(service_module.AnalystService, "broadcast_sse", _broadcast)
    try:
        out = await tools_module.NotifyUserTool().execute(message="hi", level="warning")
    finally:
        _reset_agent_ctx(tokens)
    assert out == "通知已发送"
    assert calls and calls[0][1] == "notification"
    assert calls[0][2]["level"] == "warning"
    assert calls[0][2]["message"] == "hi"


@pytest.mark.asyncio
async def test_notify_user_empty_message(monkeypatch: pytest.MonkeyPatch) -> None:
    tokens = _set_agent_ctx()
    monkeypatch.setattr(service_module.AnalystService, "broadcast_sse", AsyncMock())
    try:
        out = await tools_module.NotifyUserTool().execute(message="   ")
    finally:
        _reset_agent_ctx(tokens)
    assert "message 不能为空" in out


def _hitl_outcome(
    *,
    approved: list[dict] | None = None,
    rejections: list[str] | None = None,
    resolution: str = "approved",
) -> HitlOutcome:
    approved = approved if approved is not None else [{"action": "approve"}]
    rejections = rejections if rejections is not None else []
    return HitlOutcome(
        approved=approved,
        rejections=rejections,
        resolution=resolution,
        approval_request_id="req-1",
        raw={"decisions": approved + [{"reason": r} for r in rejections]},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["approve", "reject", "empty", "failed", "mixed", "conflict"])
async def test_modify_entity_preview_and_outcome(monkeypatch, decision):
    """仅整批批准后才提交与预览完全相同的内容，保留业务失败。"""
    from app.service.analyst.execution import Invocation, current_invocation
    from app.service.analyst.utils import entity_modify
    from app.service.nanobot.agent.tools.result import ToolResult

    tokens = _set_agent_ctx()
    invocation = Invocation("modify_entity", {}, "call", "run", "lease", "op", "digest")
    execution = current_invocation.set(invocation)
    actor = ctx.current_initiator_user_id.set("user")
    params = dict(entity_type="article", entity_uuid="u1", reason="修订",
                  modifications=[{"field": "tags", "action": "set", "value": ["甲"]}])
    preview = {**params, "seq_no": 3, "primary_term": 1, "diff": [{"before": [], "after": ["甲"]}]}
    monkeypatch.setattr(entity_modify, "preview_entity", AsyncMock(return_value=preview))
    approved = [] if decision in {"reject", "empty"} else [{"action": "approve"}]
    rejections = ["依据不足"] if decision in {"reject", "mixed"} else []
    approve = AsyncMock(return_value=_hitl_outcome(
        approved=approved, rejections=rejections, resolution=decision
    ))
    monkeypatch.setattr(hitl_module.HitlService, "request_approval", approve)
    receipt = ToolResult(decision if decision in {"failed", "conflict"} else "success")
    commit = AsyncMock(return_value=receipt)
    monkeypatch.setattr(entity_modify, "commit_entity", commit)
    try:
        out = await tools_module.ModifyEntityTool().execute(**params)
    finally:
        ctx.current_initiator_user_id.reset(actor)
        current_invocation.reset(execution)
        _reset_agent_ctx(tokens)
    approve.assert_awaited_once_with("a1", "s1", HitlSource.TOOL_MODIFY_ENTITY, preview)
    if decision in {"reject", "empty", "mixed"}:
        assert out.status == "rejected"
        commit.assert_not_awaited()
    else:
        assert out == receipt
        commit.assert_awaited_once_with(preview, "user", "op")


@pytest.mark.asyncio
async def test_modify_entity_missing_trusted_context():
    """禁止在没有运行上下文时直接调用实体写工具。"""
    tokens = _set_agent_ctx()
    try:
        result = await tools_module.ModifyEntityTool().execute()
        assert result.error_code == "no_context"
    finally:
        _reset_agent_ctx(tokens)
