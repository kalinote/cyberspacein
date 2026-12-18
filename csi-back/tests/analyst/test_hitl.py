"""HITL 模块（hitl.py）单元测试。"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable

import pytest

import app.service.analyst.hitl as hitl_module
from app.service.analyst.context import current_auto_approve_hitl
from app.schemas.agent.hitl import HitlSource, validate_source
from app.schemas.agent.nanobot_agent import AgentServiceError
from app.schemas.constants import NanobotSessionStatusEnum
from app.service.analyst.hitl import (
    HitlService,
    approval_resolution_label,
    parse_approval_decisions,
)
from app.utils import status_codes


@dataclass
class FakeSessionDoc:
    id: str
    agent_id: str = "a1"
    status: NanobotSessionStatusEnum = NanobotSessionStatusEnum.RUNNING
    active_run_id: str | None = None
    pending_approval: dict | None = None
    updated_at: datetime = field(default_factory=datetime.now)

    async def save(self) -> None:
        FakeNanobotSessionModel._docs[self.id] = self


class FakeNanobotSessionModel:
    _docs: dict[str, FakeSessionDoc] = {}

    @classmethod
    async def find_one(cls, query: dict[str, Any]) -> FakeSessionDoc | None:
        return cls._docs.get(query.get("_id"))


@pytest.fixture(autouse=True)
def _patch_session_model(monkeypatch: pytest.MonkeyPatch) -> Iterable[None]:
    FakeNanobotSessionModel._docs = {}
    monkeypatch.setattr(hitl_module, "NanobotSessionModel", FakeNanobotSessionModel)
    yield


def test_validate_source_ok() -> None:
    assert validate_source("tool:modify_entity") == "tool:modify_entity"


def test_validate_source_invalid() -> None:
    with pytest.raises(ValueError):
        validate_source("Tool:Modify")


def test_parse_approval_decisions_variants() -> None:
    approved, rejections = parse_approval_decisions(
        [{"action": "approve"}, {"approved": True}, {"action": "reject", "reason": "bad"}]
    )
    assert len(approved) == 2
    assert rejections == ["bad"]


def test_approval_resolution_label_mixed() -> None:
    assert approval_resolution_label([{}], ["x"]) == "mixed"
    assert approval_resolution_label([], ["x"]) == "rejected"
    assert approval_resolution_label([{}], []) == "approved"
    assert approval_resolution_label([], []) == "rejected"


@pytest.mark.asyncio
async def test_empty_decisions_cannot_authorize():
    """空决策不得产生可消费的授权。"""
    FakeNanobotSessionModel._docs["s1"] = FakeSessionDoc(id="s1")
    with pytest.raises(AgentServiceError):
        await HitlService.submit_decisions("a1", "s1", "req-1", [], "reviewer")


@pytest.mark.asyncio
async def test_submit_decisions_not_found() -> None:
    with pytest.raises(AgentServiceError) as e:
        await HitlService.submit_decisions("a1", "missing", "req-1", [])
    assert e.value.code == status_codes.NOT_FOUND_AGENT


@pytest.mark.asyncio
@pytest.mark.parametrize("auto", [False, True])
async def test_request_approval_requires_persistent_identity(auto):
    """仅设置布尔值永远不能越过持久化审批。"""
    token = current_auto_approve_hitl.set(auto)
    try:
        with pytest.raises(RuntimeError, match="持久化执行身份"):
            await HitlService.request_approval("a1", "s1", HitlSource.TOOL_MODIFY_ENTITY, {})
    finally:
        current_auto_approve_hitl.reset(token)
