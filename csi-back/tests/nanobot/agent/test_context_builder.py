"""MIGRATION_PLAN §12.10：ContextBuilder + MemorySnapshot（纯 mock / 假 MemoryStore）。"""

from __future__ import annotations

from typing import Any

import app.service.nanobot.agent.context as context_module
from app.service.nanobot.agent.context import ContextBuilder


class FakeMemoryStore:
    def __init__(
        self,
        *,
        memory: str = "",
        soul: str = "",
        user: str = "",
        dream_cursor: int = 0,
        history: list[dict[str, Any]] | None = None,
    ) -> None:
        self._memory = memory
        self._soul = soul
        self._user = user
        self._dream = dream_cursor
        self._history = history or []

    async def read_memory(self) -> str:
        return self._memory

    async def read_soul(self) -> str:
        return self._soul

    async def read_user(self) -> str:
        return self._user

    async def get_last_dream_cursor(self) -> int:
        return self._dream

    async def read_unprocessed_history(self, since_cursor: int) -> list[dict[str, Any]]:
        return [e for e in self._history if e["cursor"] > since_cursor]


def _builder(mem: FakeMemoryStore, **kw: Any) -> ContextBuilder:
    return ContextBuilder(
        mem,
        always_skills_content=kw.get("always_skills_content", ""),
        timezone=kw.get("timezone"),
        extra_system_suffix=kw.get("extra_system_suffix", ""),
        prompt_repo=kw.get("prompt_repo"),
        builtin_prompt_sections=kw.get("builtin_prompt_sections", []),
    )


def test_shared_memory_is_never_loaded():
    """即使工作区留有旧记忆，也不能出现在当前会话输入。"""
    cb = _builder(FakeMemoryStore(memory="旧记忆", soul="旧角色", user="其他用户",
                                  history=[{"cursor": 3, "content": "其他任务"}]))
    messages = cb.build_messages([], "继续", session_summary="本会话摘要")
    raw = str(messages)
    assert "本会话摘要" in raw
    assert all(value not in raw for value in ("旧记忆", "旧角色", "其他用户", "其他任务"))


def test_empty_snapshot_prompt() -> None:
    cb = _builder(FakeMemoryStore())
    prompt = cb.build_system_prompt()

    assert prompt == ""
    assert "对话中请直接用文字回复" not in prompt
    assert "# Memory\n\n## Long-term Memory" not in prompt
    assert "# Recent History" not in prompt
    assert "## SOUL\n\n" not in prompt
    assert "## USER\n\n" not in prompt


def test_builtin_prompt_sections_order() -> None:
    cb = _builder(
        FakeMemoryStore(),
        builtin_prompt_sections=["第一段", "第二段"],
    )
    prompt = cb.build_system_prompt()
    assert prompt.index("第一段") < prompt.index("第二段")
    assert "---" in prompt


def test_build_messages_single_user_turn() -> None:
    cb = _builder(FakeMemoryStore())

    history = [{"role": "user", "content": "第一轮"}]
    out = cb.build_messages(history, "第二轮", channel=None, chat_id=None, current_role="user")

    assert len(out) == 2
    assert out[-1]["role"] == "user"
    last = out[-1]["content"]
    assert isinstance(last, str)
    assert "第一轮" in last
    assert "第二轮" in last


def test_build_messages_runtime_ctx_merged() -> None:
    cb = _builder(FakeMemoryStore(), timezone="UTC")

    history = [{"role": "assistant", "content": "ok"}]
    out = cb.build_messages(
        history,
        "问题",
        channel="telegram",
        chat_id="99",
        current_role="user",
    )

    assert len(out) == 3
    assert out[-1]["role"] == "user"
    body = out[-1]["content"]
    assert isinstance(body, str)
    assert context_module.ContextBuilder._RUNTIME_CONTEXT_TAG in body
    assert "Current Time:" in body
    assert "Channel: telegram" in body
    assert "Chat ID: 99" in body
    assert "问题" in body


def test_identity_no_workspace_path() -> None:
    cb = _builder(FakeMemoryStore())
    prompt = cb.build_system_prompt()

    assert "{{" not in prompt
    assert "}}" not in prompt
    assert "workspace_path" not in prompt.lower()


def test_always_skills_empty() -> None:
    cb = _builder(FakeMemoryStore(), always_skills_content="")
    prompt = cb.build_system_prompt()
    assert "# 激活的 Skills" not in prompt
    assert prompt == ""


def test_always_skills_injected() -> None:
    cb = _builder(FakeMemoryStore(), always_skills_content="### Skill: my\n\nbody")
    prompt = cb.build_system_prompt()
    assert "# 激活的 Skills" in prompt
    assert "body" in prompt


def test_skills_summary_not_auto_injected_without_builtin_selection() -> None:
    cb = _builder(
        FakeMemoryStore(),
        builtin_prompt_sections=[],
    )
    prompt = cb.build_system_prompt()
    assert "# 技能" not in prompt
    assert "demo" not in prompt
