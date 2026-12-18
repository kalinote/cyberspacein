"""持久事件的顺序与身份。Redis 只唤醒读取方，事件正文只来自受控存储。"""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import uuid4

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.models.agent.sse_event import NanobotAgentSseEventModel, NanobotAgentSseEventStateModel
from app.service.analyst.snapshot import digest

PRIVATE_EVENTS = frozenset({"debug_prompt", "reasoning", "reasoning_stream", "reasoning_stream_end"})


def public_event(event: str, data: dict) -> dict:
    """兼容旧事件时移除内部推理、调试提示词和工具调用原始参数。"""
    if event != "step":
        return data
    result = dict(data)
    for row in (result, result.get("step")):
        if not isinstance(row, dict):
            continue
        for key in ("reasoning", "reasoning_content", "thinking_blocks", "debug_prompt", "messages", "prompt"):
            row.pop(key, None)
        if isinstance(row.get("tool_calls"), list):
            row["tool_calls"] = [
                {key: call[key] for key in ("name", "id", "tool_call_id") if key in call}
                for call in row["tool_calls"] if isinstance(call, dict)
            ]
    return result


def event_identity(agent_id: str, session_id: str, event: str, data: dict) -> str:
    """业务事件幂等，正文片段即使文本完全相同也保留不同位置。"""
    run = data.get("run_id")
    if event == "approval_required" and data.get("approval_request_id"):
        key = [data["approval_request_id"], data.get("resolution")]
    elif event == "report" and data.get("report_id"):
        key = [data["report_id"], data.get("status")]
    elif event == "task_submitted" and data.get("submission_id"):
        key = [data["submission_id"]]
    elif run and event == "step":
        key = [run, data.get("iteration"), data.get("phase")]
    elif run and event == "status":
        key = [run, data.get("status"), data.get("resume_count", 0), data.get("queued", False)]
    elif run and event in {"result", "user_message"}:
        key = [run]
    else:
        return uuid4().hex
    return digest([agent_id, session_id, event, key])


async def drain_event(state: dict) -> int:
    """任何实例都能补齐已分配序号但尚未插入的事件，然后释放下一序号。"""
    pending = state["pending"]
    seq = state["last_seq"]
    events = NanobotAgentSseEventModel.get_motor_collection()
    if pending["created_at"] > datetime.now() - timedelta(days=1):
        try:
            await events.insert_one({**pending, "seq": seq})
        except DuplicateKeyError:
            saved = await events.find_one({"event_id": pending["event_id"]}, {"seq": 1})
            if not saved:
                raise
            seq = saved["seq"]
    await NanobotAgentSseEventStateModel.get_motor_collection().update_one(
        {"_id": state["_id"], "last_seq": state["last_seq"], "pending.event_id": pending["event_id"]},
        {"$unset": {"pending": ""}},
    )
    return seq


async def append_event(agent_id: str, session_id: str, event: str, data: dict, compressed: bool) -> int:
    """同一会话按序提交。竞争者先补交前一条，进程退出不会留下无法确认的游标空窗。

    Args:
        agent_id: 引擎标识。
        session_id: 会话标识。
        event: 已脱敏的事件名。
        data: 可见事件载荷。
        compressed: 是否为合并后的正文。

    Returns:
        持久事件的稳定序号，重放相同业务事件时返回原序号。
    """
    identity = event_identity(agent_id, session_id, event, data)
    if len(identity) == 64:
        saved = await NanobotAgentSseEventModel.get_motor_collection().find_one(
            {"event_id": identity}, {"seq": 1}
        )
        if saved:
            return saved["seq"]
    states = NanobotAgentSseEventStateModel.get_motor_collection()
    key = f"{agent_id}:{session_id}"
    now = datetime.now()
    pending = {"event_id": identity, "agent_id": agent_id, "session_id": session_id, "event": event,
               "data": data, "compressed": compressed, "created_at": now}
    for _ in range(20):
        try:
            state = await states.find_one_and_update(
                {"_id": key, "pending": {"$exists": False}},
                {"$inc": {"last_seq": 1}, "$set": {"updated_at": now, "pending": pending}},
                upsert=True, return_document=ReturnDocument.AFTER,
            )
        except DuplicateKeyError:
            state = await states.find_one({"_id": key, "pending": {"$exists": True}})
            if state:
                seq = await drain_event(state)
                if state["pending"]["event_id"] == identity:
                    return seq
            continue
        return await drain_event(state)
    raise RuntimeError("会话事件繁忙，等待运行对账")
