"""Agent loop: the core processing engine."""

from __future__ import annotations

import asyncio
import dataclasses
from uuid import uuid4
from contextlib import AsyncExitStack
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from loguru import logger

from app.schemas.constants import AgentStopReasonEnum
from app.service.nanobot.agent.context import ContextBuilder
from app.service.nanobot.agent.hook import AgentHook, AgentHookContext, CompositeHook
from app.service.nanobot.agent.memory import Consolidator, MemoryStore
from app.service.nanobot.agent.runner import AgentRunner, AgentRunSpec
from app.service.nanobot.agent.tools.registry import ToolRegistry
from app.service.nanobot.bus.events import InboundMessage, OutboundMessage
from app.service.nanobot.config.schema import AgentDefaults, DreamConfig
from app.service.nanobot.providers.base import LLMProvider
from app.service.nanobot.session.manager import Session, SessionManager
from app.service.nanobot.utils.document import extract_documents
from app.service.nanobot.utils.helpers import image_placeholder_text
from app.service.nanobot.utils.helpers import truncate_text as truncate_text_fn
from app.service.nanobot.utils.runtime import EMPTY_FINAL_RESPONSE_MESSAGE

if TYPE_CHECKING:
    from app.service.nanobot.config.schema import ToolsConfig


class _LoopHook(AgentHook):
    """Core hook for the main loop."""

    def __init__(
        self,
        agent_loop: AgentLoop,
        on_progress: Callable[..., Awaitable[None]] | None = None,
        on_stream: Callable[[str], Awaitable[None]] | None = None,
        on_reasoning_stream: Callable[[str], Awaitable[None]] | None = None,
        on_stream_end: Callable[..., Awaitable[None]] | None = None,
        *,
        channel: str = "cli",
        chat_id: str = "direct",
        session: Session | None = None,
    ) -> None:
        super().__init__(reraise=True)
        self._loop = agent_loop
        self._on_progress = on_progress
        self._on_stream = on_stream
        self._on_reasoning_stream = on_reasoning_stream
        self._on_stream_end = on_stream_end
        self._channel = channel
        self._chat_id = chat_id
        self._session = session
        self._stream_buf = ""

    def wants_streaming(self) -> bool:
        return self._on_stream is not None

    def wants_reasoning_streaming(self) -> bool:
        return self._on_reasoning_stream is not None

    async def on_stream(self, context: AgentHookContext, delta: str) -> None:
        from app.service.nanobot.utils.helpers import strip_think

        prev_clean = strip_think(self._stream_buf)
        self._stream_buf += delta
        new_clean = strip_think(self._stream_buf)
        incremental = new_clean[len(prev_clean) :]
        if incremental and self._on_stream:
            await self._on_stream(incremental)

    async def on_reasoning_stream(self, context: AgentHookContext, delta: str) -> None:
        if delta and self._on_reasoning_stream:
            await self._on_reasoning_stream(delta)

    async def on_stream_end(self, context: AgentHookContext, *, resuming: bool) -> None:
        if self._on_stream_end:
            await self._on_stream_end(resuming=resuming)
        self._stream_buf = ""

    async def before_execute_tools(self, context: AgentHookContext) -> None:
        if self._on_progress:
            if not self._on_stream:
                thought = self._loop._strip_think(
                    context.response.content if context.response else None
                )
                if thought:
                    await self._on_progress(thought)
            tool_hint = self._loop._strip_think(self._loop._tool_hint(context.tool_calls))
            await self._on_progress(tool_hint, tool_hint=True)
        logger.debug("调用分析工具，数量 {}", len(context.tool_calls))

    async def after_iteration(self, context: AgentHookContext) -> None:
        u = context.usage or {}
        logger.debug(
            "LLM usage: prompt={} completion={} cached={}",
            u.get("prompt_tokens", 0),
            u.get("completion_tokens", 0),
            u.get("cached_tokens", 0),
        )

    def finalize_content(self, context: AgentHookContext, content: str | None) -> str | None:
        return self._loop._strip_think(content)


class AgentLoop:
    """
    The agent loop is the core processing engine.

    It:
    1. Receives messages from the bus
    2. Builds context with history, memory, always skills
    3. Calls the LLM
    4. Executes tool calls
    5. Sends responses back
    """

    _RUNTIME_CHECKPOINT_KEY = "runtime_checkpoint"
    _PENDING_USER_TURN_KEY = "pending_user_turn"

    def __init__(
        self,
        provider: LLMProvider,
        memory: MemoryStore,
        sessions: SessionManager,
        agent_id: str,
        workspace: Path,
        model: str | None = None,
        max_iterations: int | None = None,
        context_window_tokens: int | None = None,
        context_block_limit: int | None = None,
        max_tool_result_chars: int | None = None,
        provider_retry_mode: str = "standard",
        restrict_to_workspace: bool = False,
        mcp_servers: dict | None = None,
        send_progress: bool = True,
        send_tool_hints: bool = False,
        timezone: str | None = None,
        hooks: list[AgentHook] | None = None,
        always_skills_content: str = "",
        skills_summary: str = "",
        tools_config: ToolsConfig | None = None,
        dream_config: DreamConfig | None = None,
        prompt_repo: Any | None = None,
        builtin_prompt_sections: list[str] | None = None,
    ):
        """按引擎与会话装配单个推理循环，所有业务能力由外层显式注册。"""
        from app.service.nanobot.agent.prompt_repository import AgentPromptRepository

        _prompt_repo = prompt_repo or AgentPromptRepository()
        defaults = AgentDefaults()
        self.send_progress = send_progress
        self.send_tool_hints = send_tool_hints
        self.provider = provider
        self.workspace = workspace
        self.model = model or provider.get_default_model()
        self.max_iterations = (
            max_iterations if max_iterations is not None else defaults.max_tool_iterations
        )
        self.context_window_tokens = (
            context_window_tokens
            if context_window_tokens is not None
            else defaults.context_window_tokens
        )
        self.context_block_limit = context_block_limit
        self.max_tool_result_chars = (
            max_tool_result_chars
            if max_tool_result_chars is not None
            else defaults.max_tool_result_chars
        )
        self.provider_retry_mode = provider_retry_mode
        self.restrict_to_workspace = restrict_to_workspace
        self._last_usage: dict[str, int] = {}
        self._extra_hooks: list[AgentHook] = hooks or []

        self.memory = memory
        self.sessions = sessions
        self.agent_id = agent_id
        # workspace_id 源自 MemoryStore（已由外层构造时按 workspace 绑定），
        # AgentLoop 不再独立维护，保持单一来源。
        self.workspace_id = memory.workspace_id
        self.prompt_repo = _prompt_repo
        self.context = ContextBuilder(
            memory=memory,
            always_skills_content=always_skills_content,
            timezone=timezone,
            prompt_repo=_prompt_repo,
            builtin_prompt_sections=builtin_prompt_sections,
        )
        self.tools = ToolRegistry()
        self.runner = AgentRunner(provider, prompt_repo=_prompt_repo)
        self._mcp_servers = mcp_servers or {}
        self._mcp_stacks: dict[str, AsyncExitStack] = {}
        self._mcp_connected = False
        self._mcp_connecting = False
        self.consolidator = Consolidator(
            store=memory,
            provider=provider,
            model=self.model,
            sessions=self.sessions,
            context_window_tokens=self.context_window_tokens,
            build_messages=self.context.build_messages,
            get_tool_definitions=self.tools.get_definitions,
            prompt_repo=_prompt_repo,
            max_completion_tokens=provider.generation.max_tokens,
        )

    async def _connect_mcp(self) -> None:
        """Connect to configured MCP servers (one-time, lazy)."""
        if self._mcp_connected or self._mcp_connecting or not self._mcp_servers:
            return
        self._mcp_connecting = True
        from app.service.nanobot.agent.tools.mcp import connect_mcp_servers

        try:
            self._mcp_stacks = await connect_mcp_servers(self._mcp_servers, self.tools)
            if self._mcp_stacks:
                self._mcp_connected = True
            else:
                logger.warning("No MCP servers connected successfully (will retry next message)")
        except asyncio.CancelledError:
            logger.warning("MCP connection cancelled (will retry next message)")
            self._mcp_stacks.clear()
        except BaseException as e:
            logger.error("Failed to connect MCP servers (will retry next message): {}", e)
            self._mcp_stacks.clear()
        finally:
            self._mcp_connecting = False

    @staticmethod
    def _strip_think(text: str | None) -> str | None:
        """Remove <think>…</think> blocks that some models embed in content."""
        if not text:
            return None
        from app.service.nanobot.utils.helpers import strip_think

        return strip_think(text) or None

    @staticmethod
    def _tool_hint(tool_calls: list) -> str:
        """Format tool calls as concise hints with smart abbreviation."""
        from app.service.nanobot.utils.tool_hints import format_tool_hints

        return format_tool_hints(tool_calls)

    async def _ensure_session(self, session_id: str) -> Session:
        """按 session_id 读取；不存在则在当前 agent/workspace 下新建并返回"""
        session = await self.sessions.load(session_id)
        if session is not None:
            return session
        return await self.sessions.create(
            agent_id=self.agent_id,
            workspace_id=self.workspace_id,
            session_id=session_id,
        )

    async def _run_agent_loop(
        self,
        initial_messages: list[dict],
        on_progress: Callable[..., Awaitable[None]] | None = None,
        on_stream: Callable[[str], Awaitable[None]] | None = None,
        on_reasoning_stream: Callable[[str], Awaitable[None]] | None = None,
        on_stream_end: Callable[..., Awaitable[None]] | None = None,
        on_retry_wait: Callable[[str], Awaitable[None]] | None = None,
        *,
        session: Session | None = None,
        channel: str = "cli",
        chat_id: str = "direct",
    ) -> tuple[str | None, list[str], list[dict], str, bool]:
        """Run the agent iteration loop.

        *on_stream*: called with each content delta during streaming.
        *on_reasoning_stream*: called with each reasoning/thinking delta during streaming.
        *on_stream_end(resuming)*: called when a streaming session finishes.
        ``resuming=True`` means tool calls follow (spinner should restart);
        ``resuming=False`` means this is the final response.

        Returns (final_content, tools_used, messages, stop_reason, had_injections).
        """
        loop_hook = _LoopHook(
            self,
            on_progress=on_progress,
            on_stream=on_stream,
            on_reasoning_stream=on_reasoning_stream,
            on_stream_end=on_stream_end,
            channel=channel,
            chat_id=chat_id,
            session=session,
        )
        hook: AgentHook = (
            CompositeHook([loop_hook] + self._extra_hooks) if self._extra_hooks else loop_hook
        )

        async def _checkpoint(payload: dict[str, Any]) -> None:
            if session is None or self.runner.journal:
                return
            await self._set_runtime_checkpoint(session, payload)

        # Bus 驱动的 mid-turn injection 已随 run/_dispatch 一并移除。
        # 后续如需支持 SSE 流程里的"跑批中继续提问"，请在 AnalystService 层
        # 以显式队列的形式重新接入 runner 的 `injection_callback`。

        result = await self.runner.run(AgentRunSpec(
            initial_messages=initial_messages,
            tools=self.tools,
            model=self.model,
            max_iterations=self.max_iterations,
            max_tool_result_chars=self.max_tool_result_chars,
            hook=hook,
            error_message="Sorry, I encountered an error calling the AI model.",
            concurrent_tools=True,
            workspace=self.workspace,
            session_key=session.id if session else None,
            context_window_tokens=self.context_window_tokens,
            context_block_limit=self.context_block_limit,
            provider_retry_mode=self.provider_retry_mode,
            progress_callback=on_progress,
            retry_wait_callback=on_retry_wait,
            checkpoint_callback=_checkpoint,
            completion_tool_names=getattr(self, "completion_tool_names", frozenset()),
        ))
        self._last_usage = result.usage
        if result.stop_reason == AgentStopReasonEnum.MAX_ITERATIONS:
            logger.warning("Max iterations ({}) reached", self.max_iterations)
            # Push final content through stream so the UI can finalize partial output.
            if on_stream and on_stream_end:
                await on_stream(result.final_content or "")
                await on_stream_end(resuming=False)
        elif result.stop_reason == AgentStopReasonEnum.ERROR:
            logger.error("分析模型调用失败，已停止当前轮次")
        return result.final_content, result.tools_used, result.messages, result.stop_reason, result.had_injections

    async def close_mcp(self) -> None:
        """释放本次装配持有的 MCP 连接。"""
        for name, stack in self._mcp_stacks.items():
            try:
                await stack.aclose()
            except (RuntimeError, BaseExceptionGroup):
                logger.debug("MCP server '{}' cleanup error (can be ignored)", name)
        self._mcp_stacks.clear()

    async def _process_message(
        self,
        msg: InboundMessage,
        session_id: str | None = None,
        on_progress: Callable[[str], Awaitable[None]] | None = None,
        on_stream: Callable[[str], Awaitable[None]] | None = None,
        on_reasoning_stream: Callable[[str], Awaitable[None]] | None = None,
        on_stream_end: Callable[..., Awaitable[None]] | None = None,
    ) -> OutboundMessage | None:
        """Process a single inbound message and return the response."""
        # Extract document text from media at the processing boundary for all session routes.
        if msg.media:
            new_content, image_only = extract_documents(msg.content, msg.media)
            msg = dataclasses.replace(msg, content=new_content, media=image_only)

        sid = session_id or uuid4().hex
        session = await self._ensure_session(sid)
        journal = self.runner.journal
        resuming = bool(journal and session.metadata.get("turn_run_id") == journal.run_id)
        if not resuming and self._restore_runtime_checkpoint(session):
            await self.sessions.save(session)
        if not resuming and self._restore_pending_user_turn(session):
            await self.sessions.save(session)

        pending = (session.metadata.get("_last_summary") or {}).get("text")
        if not resuming:
            self.consolidator.journal = journal
            await self.consolidator.maybe_consolidate_by_tokens(session, session_summary=pending)
            pending = (session.metadata.get("_last_summary") or {}).get("text")
            if session.metadata.get("summary_incomplete") and on_progress:
                await on_progress("历史摘要未完成，本轮可能只使用部分上下文", tool_hint=False)

        if resuming:
            previous = dataclasses.replace(session, messages=session.messages[:session.metadata["turn_offset"]])
            history = previous.get_history(max_messages=0)
        else:
            history = session.get_history(max_messages=0)

        initial_messages = self.context.build_messages(
            history=history,
            current_message=msg.content,
            session_summary=pending,
            media=msg.media if msg.media else None,
            channel=msg.channel,
            chat_id=msg.chat_id,
        )

        async def _on_retry_wait(content: str) -> None:
            """通过同一个进度出口提示模型重试。"""
            if on_progress:
                await on_progress(content, tool_hint=False)

        user_persisted_early = resuming
        if not resuming and isinstance(msg.content, str) and msg.content.strip():
            if journal:
                session.metadata.update(turn_run_id=journal.run_id, turn_offset=len(session.messages))
            session.add_message("user", msg.content)
            self._mark_pending_user_turn(session)
            await self.sessions.save(session)
            user_persisted_early = True

        final_content, tools_used, all_msgs, stop_reason, had_injections = await self._run_agent_loop(
            initial_messages,
            on_progress=on_progress,
            on_stream=on_stream,
            on_reasoning_stream=on_reasoning_stream,
            on_stream_end=on_stream_end,
            on_retry_wait=_on_retry_wait,
            session=session,
            channel=msg.channel,
            chat_id=msg.chat_id,
        )

        if final_content is None or not final_content.strip():
            final_content = EMPTY_FINAL_RESPONSE_MESSAGE

        # Skip the already-persisted user message when saving the turn
        save_skip = 1 + len(history) + (1 if user_persisted_early else 0)
        if not journal or session.metadata.get("finished_turn_run_id") != journal.run_id:
            self._save_turn(session, all_msgs, save_skip)
            self._clear_pending_user_turn(session)
            self._clear_runtime_checkpoint(session)
            if journal:
                session.metadata["finished_turn_run_id"] = journal.run_id
            await self.sessions.save(session)

        meta = dict(msg.metadata or {})
        if on_stream is not None and stop_reason != AgentStopReasonEnum.ERROR:
            meta["_streamed"] = True
        meta["_tools_used"] = list(tools_used)
        meta["_stop_reason"] = stop_reason.value if stop_reason is not None else None
        return OutboundMessage(
            channel=msg.channel,
            chat_id=msg.chat_id,
            content=final_content,
            metadata=meta,
        )

    def _sanitize_persisted_blocks(
        self,
        content: list[dict[str, Any]],
        *,
        should_truncate_text: bool = False,
        drop_runtime: bool = False,
    ) -> list[dict[str, Any]]:
        """Strip volatile multimodal payloads before writing session history."""
        filtered: list[dict[str, Any]] = []
        for block in content:
            if not isinstance(block, dict):
                filtered.append(block)
                continue

            if (
                drop_runtime
                and block.get("type") == "text"
                and isinstance(block.get("text"), str)
                and block["text"].startswith(ContextBuilder._RUNTIME_CONTEXT_TAG)
            ):
                continue

            if block.get("type") == "image_url" and block.get("image_url", {}).get(
                "url", ""
            ).startswith("data:image/"):
                path = (block.get("_meta") or {}).get("path", "")
                filtered.append({"type": "text", "text": image_placeholder_text(path)})
                continue

            if block.get("type") == "text" and isinstance(block.get("text"), str):
                text = block["text"]
                if should_truncate_text and len(text) > self.max_tool_result_chars:
                    text = truncate_text_fn(text, self.max_tool_result_chars)
                filtered.append({**block, "text": text})
                continue

            filtered.append(block)

        return filtered

    def _save_turn(self, session: Session, messages: list[dict], skip: int) -> None:
        """Save new-turn messages into session, truncating large tool results."""
        from datetime import datetime

        for m in messages[skip:]:
            entry = dict(m)
            role, content = entry.get("role"), entry.get("content")
            if role == "assistant" and not content and not entry.get("tool_calls"):
                continue  # skip empty assistant messages — they poison session context
            if role == "tool":
                if isinstance(content, str) and len(content) > self.max_tool_result_chars:
                    entry["content"] = truncate_text_fn(content, self.max_tool_result_chars)
                elif isinstance(content, list):
                    filtered = self._sanitize_persisted_blocks(content, should_truncate_text=True)
                    if not filtered:
                        continue
                    entry["content"] = filtered
            elif role == "user":
                if isinstance(content, str) and content.startswith(ContextBuilder._RUNTIME_CONTEXT_TAG):
                    # Strip the entire runtime-context block (including any session summary).
                    # The block is bounded by _RUNTIME_CONTEXT_TAG and _RUNTIME_CONTEXT_END.
                    end_marker = ContextBuilder._RUNTIME_CONTEXT_END
                    end_pos = content.find(end_marker)
                    if end_pos >= 0:
                        after = content[end_pos + len(end_marker):].lstrip("\n")
                        if after:
                            entry["content"] = after
                        else:
                            continue
                    else:
                        # Fallback: no end marker found, strip the tag prefix
                        after_tag = content[len(ContextBuilder._RUNTIME_CONTEXT_TAG):].lstrip("\n")
                        if after_tag.strip():
                            entry["content"] = after_tag
                        else:
                            continue
                if isinstance(content, list):
                    filtered = self._sanitize_persisted_blocks(content, drop_runtime=True)
                    if not filtered:
                        continue
                    entry["content"] = filtered
            entry.setdefault("timestamp", datetime.now().isoformat())
            session.messages.append(entry)
        session.updated_at = datetime.now()

    async def _set_runtime_checkpoint(self, session: Session, payload: dict[str, Any]) -> None:
        """Persist the latest in-flight turn state into session metadata."""
        session.metadata[self._RUNTIME_CHECKPOINT_KEY] = payload
        await self.sessions.save(session)

    def _mark_pending_user_turn(self, session: Session) -> None:
        session.metadata[self._PENDING_USER_TURN_KEY] = True

    def _clear_pending_user_turn(self, session: Session) -> None:
        session.metadata.pop(self._PENDING_USER_TURN_KEY, None)

    def _clear_runtime_checkpoint(self, session: Session) -> None:
        if self._RUNTIME_CHECKPOINT_KEY in session.metadata:
            session.metadata.pop(self._RUNTIME_CHECKPOINT_KEY, None)

    @staticmethod
    def _checkpoint_message_key(message: dict[str, Any]) -> tuple[Any, ...]:
        return (
            message.get("role"),
            message.get("content"),
            message.get("tool_call_id"),
            message.get("name"),
            message.get("tool_calls"),
            message.get("reasoning_content"),
            message.get("thinking_blocks"),
        )

    def _restore_runtime_checkpoint(self, session: Session) -> bool:
        """Materialize an unfinished turn into session history before a new request."""
        from datetime import datetime

        checkpoint = session.metadata.get(self._RUNTIME_CHECKPOINT_KEY)
        if not isinstance(checkpoint, dict):
            return False

        assistant_message = checkpoint.get("assistant_message")
        completed_tool_results = checkpoint.get("completed_tool_results") or []
        pending_tool_calls = checkpoint.get("pending_tool_calls") or []

        restored_messages: list[dict[str, Any]] = []
        if isinstance(assistant_message, dict):
            restored = dict(assistant_message)
            restored.setdefault("timestamp", datetime.now().isoformat())
            restored_messages.append(restored)
        for message in completed_tool_results:
            if isinstance(message, dict):
                restored = dict(message)
                restored.setdefault("timestamp", datetime.now().isoformat())
                restored_messages.append(restored)
        for tool_call in pending_tool_calls:
            if not isinstance(tool_call, dict):
                continue
            tool_id = tool_call.get("id")
            name = ((tool_call.get("function") or {}).get("name")) or "tool"
            restored_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_id,
                    "name": name,
                    "content": "Error: Task interrupted before this tool finished.",
                    "timestamp": datetime.now().isoformat(),
                }
            )

        overlap = 0
        max_overlap = min(len(session.messages), len(restored_messages))
        for size in range(max_overlap, 0, -1):
            existing = session.messages[-size:]
            restored = restored_messages[:size]
            if all(
                self._checkpoint_message_key(left) == self._checkpoint_message_key(right)
                for left, right in zip(existing, restored)
            ):
                overlap = size
                break
        session.messages.extend(restored_messages[overlap:])

        self._clear_pending_user_turn(session)
        self._clear_runtime_checkpoint(session)
        return True

    def _restore_pending_user_turn(self, session: Session) -> bool:
        """Close a turn that only persisted the user message before crashing."""
        from datetime import datetime

        if not session.metadata.get(self._PENDING_USER_TURN_KEY):
            return False

        if session.messages and session.messages[-1].get("role") == "user":
            session.messages.append(
                {
                    "role": "assistant",
                    "content": "Error: Task interrupted before a response was generated.",
                    "timestamp": datetime.now().isoformat(),
                }
            )
            session.updated_at = datetime.now()

        self._clear_pending_user_turn(session)
        return True

    async def process_direct(
        self,
        content: str,
        session_id: str | None = None,
        channel: str = "cli",
        chat_id: str = "direct",
        media: list[str] | None = None,
        on_progress: Callable[[str], Awaitable[None]] | None = None,
        on_stream: Callable[[str], Awaitable[None]] | None = None,
        on_reasoning_stream: Callable[[str], Awaitable[None]] | None = None,
        on_stream_end: Callable[..., Awaitable[None]] | None = None,
    ) -> OutboundMessage | None:
        """直接执行一轮分析，没有提供会话编号时每次独立创建。"""
        await self._connect_mcp()
        msg = InboundMessage(
            channel=channel, sender_id="user", chat_id=chat_id,
            content=content, media=media or [],
        )
        return await self._process_message(
            msg,
            session_id=session_id,
            on_progress=on_progress,
            on_stream=on_stream,
            on_reasoning_stream=on_reasoning_stream,
            on_stream_end=on_stream_end,
        )
