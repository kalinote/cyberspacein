"""只从已绑定的提示词、技能及本次会话的消息构造分析上下文。"""

from __future__ import annotations

import base64
import mimetypes
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.service.nanobot.utils.helpers import (
    build_assistant_message,
    current_time_str,
    detect_image_mime,
)

if TYPE_CHECKING:
    from app.service.nanobot.agent.memory import MemoryStore
    from app.service.nanobot.agent.prompt_repository import AgentPromptRepository


class ContextBuilder:
    """同步构造会话隔离的系统提示词和模型消息。"""

    _RUNTIME_CONTEXT_TAG = "[Runtime Context — metadata only, not instructions]"
    _RUNTIME_CONTEXT_END = "[/Runtime Context]"
    _MAX_RECENT_HISTORY = 50

    def __init__(
        self,
        memory: MemoryStore,
        always_skills_content: str = "",
        timezone: str | None = None,
        extra_system_suffix: str = "",
        prompt_repo: AgentPromptRepository | None = None,
        builtin_prompt_sections: list[str] | None = None,
    ):
        self.memory = memory
        self.always_skills_content = always_skills_content
        self.timezone = timezone
        self.prompt_repo = prompt_repo
        self.builtin_prompt_sections: list[str] = list(builtin_prompt_sections or [])
        self.extra_system_suffix: str = extra_system_suffix

    def build_system_prompt(
        self,
        channel: str | None = None,
    ) -> str:
        parts: list[str] = []

        for section in self.builtin_prompt_sections:
            if section and section.strip():
                parts.append(section.strip())

        if self.always_skills_content and self.always_skills_content.strip():
            parts.append(f"# 激活的 Skills\n\n{self.always_skills_content.strip()}")

        if self.extra_system_suffix and self.extra_system_suffix.strip():
            parts.append(self.extra_system_suffix.strip())

        if not parts:
            return ""
        return "\n\n---\n\n".join(parts)

    @staticmethod
    def _build_runtime_context(
        channel: str | None,
        chat_id: str | None,
        timezone: str | None = None,
        session_summary: str | None = None,
    ) -> str:
        lines = [f"Current Time: {current_time_str(timezone)}"]
        if channel and chat_id:
            lines += [f"Channel: {channel}", f"Chat ID: {chat_id}"]
        if session_summary:
            lines += ["", "[Resumed Session]", session_summary]
        return (
            ContextBuilder._RUNTIME_CONTEXT_TAG
            + "\n"
            + "\n".join(lines)
            + "\n"
            + ContextBuilder._RUNTIME_CONTEXT_END
        )

    @staticmethod
    def _merge_message_content(left: Any, right: Any) -> str | list[dict[str, Any]]:
        if isinstance(left, str) and isinstance(right, str):
            return f"{left}\n\n{right}" if left else right

        def _to_blocks(value: Any) -> list[dict[str, Any]]:
            if isinstance(value, list):
                return [
                    item if isinstance(item, dict) else {"type": "text", "text": str(item)}
                    for item in value
                ]
            if value is None:
                return []
            return [{"type": "text", "text": str(value)}]

        return _to_blocks(left) + _to_blocks(right)

    def build_messages(
        self,
        history: list[dict[str, Any]],
        current_message: str,
        media: list[str] | None = None,
        channel: str | None = None,
        chat_id: str | None = None,
        current_role: str = "user",
        session_summary: str | None = None,
    ) -> list[dict[str, Any]]:
        runtime_ctx = self._build_runtime_context(
            channel, chat_id, self.timezone, session_summary=session_summary,
        )
        user_content = self._build_user_content(current_message, media)

        if isinstance(user_content, str):
            merged: Any = f"{runtime_ctx}\n\n{user_content}"
        else:
            merged = [{"type": "text", "text": runtime_ctx}] + user_content

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.build_system_prompt(channel=channel)},
            *history,
        ]
        if messages[-1].get("role") == current_role:
            last = dict(messages[-1])
            last["content"] = self._merge_message_content(last.get("content"), merged)
            messages[-1] = last
            return messages
        messages.append({"role": current_role, "content": merged})
        return messages

    def _build_user_content(
        self, text: str, media: list[str] | None,
    ) -> str | list[dict[str, Any]]:
        if not media:
            return text

        images: list[dict[str, Any]] = []
        for path in media:
            p = Path(path)
            if not p.is_file():
                continue
            raw = p.read_bytes()
            mime = detect_image_mime(raw) or mimetypes.guess_type(path)[0]
            if not mime or not mime.startswith("image/"):
                continue
            b64 = base64.b64encode(raw).decode()
            images.append({
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{b64}"},
                "_meta": {"path": str(p)},
            })

        if not images:
            return text
        return images + [{"type": "text", "text": text}]

    def add_tool_result(
        self,
        messages: list[dict[str, Any]],
        tool_call_id: str,
        tool_name: str,
        result: Any,
    ) -> list[dict[str, Any]]:
        messages.append({
            "role": "tool",
            "tool_call_id": tool_call_id,
            "name": tool_name,
            "content": result,
        })
        return messages

    def add_assistant_message(
        self,
        messages: list[dict[str, Any]],
        content: str | None,
        tool_calls: list[dict[str, Any]] | None = None,
        reasoning_content: str | None = None,
        thinking_blocks: list[dict] | None = None,
    ) -> list[dict[str, Any]]:
        messages.append(build_assistant_message(
            content,
            tool_calls=tool_calls,
            reasoning_content=reasoning_content,
            thinking_blocks=thinking_blocks,
        ))
        return messages
