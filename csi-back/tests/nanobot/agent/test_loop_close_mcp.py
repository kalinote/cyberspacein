"""直接调用不留后台整理任务，关闭时释放所有 MCP 客户端。"""

from unittest.mock import AsyncMock

import pytest

from app.service.nanobot.agent.loop import AgentLoop


@pytest.mark.asyncio
async def test_close_mcp_drains_each_connection():
    """一个连接关闭失败时仍应释放其他连接，重复关闭无副作用。"""
    loop = object.__new__(AgentLoop)
    first = AsyncMock()
    first.aclose.side_effect = RuntimeError("连接已失效")
    second = AsyncMock()
    loop._mcp_stacks = {"first": first, "second": second}
    await loop.close_mcp()
    await loop.close_mcp()
    first.aclose.assert_awaited_once()
    second.aclose.assert_awaited_once()
    assert not loop._mcp_stacks
    assert not hasattr(loop, "_schedule_background")
