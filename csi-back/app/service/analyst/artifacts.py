"""私有长结果附件，只有当前会话和发起人才可读。"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from uuid import uuid4

from app.core.config import settings
from app.core.exceptions import ForbiddenException, NotFoundException
from app.db.mongodb import get_mongodb
from app.service.analyst import context
from app.service.analyst.access import MATERIAL_FIELDS, authorize_run, can_read_material, live_actor, session_filter
from app.service.nanobot.agent.tools.base import Tool, tool_parameters
from app.service.nanobot.agent.tools.result import ToolResult
from app.utils import cos


async def store_text(text: str, tool: str) -> dict:
    """先登记待上传对象，再按租约确认可读，失败时允许清理未完成对象。"""
    raw = text.encode()
    if len(raw) > settings.NANOBOT_ARTIFACT_MAX_BYTES:
        raise ValueError("结果超过单个附件容量")
    db = get_mongodb()
    run_id, session_id = context.get_current_run_id(), context.get_current_session_id()
    lease = context.get_current_run_lease_token()
    owner = context.get_current_initiator_user_id()
    session = await db.nanobot_sessions.find_one(
        {"_id": session_id, "active_run_id": run_id, "active_run_lease_token": lease},
        {"workspace_id": 1, "required_permissions": 1},
    )
    if not run_id or not lease or not owner or not session:
        raise ForbiddenException("附件关联的运行身份无效")
    artifact_id = uuid4().hex
    key = f"analysis/private/{artifact_id}"
    now = datetime.now()
    info = {"artifact_id": artifact_id, "format": "text/plain", "bytes": len(raw),
            "characters": len(text), "sha256": hashlib.sha256(raw).hexdigest()}
    await db.analysis_artifacts.insert_one({
        "_id": artifact_id, **info, "run_id": run_id, "session_id": session_id, "owner_user_id": owner,
        "workspace_id": session["workspace_id"], "required_permissions": session.get("required_permissions", []),
        "tool": tool, "key": key, "state": "uploading", "created_at": now,
        "expires_at": now + timedelta(hours=settings.NANOBOT_ARTIFACT_TTL_HOURS),
    })
    async with cos.get_cos_client() as client:
        await client.put_object(Bucket=settings.COS_BUCKET_NAME, Key=key, Body=raw,
                                ACL="private", ContentType="text/plain; charset=utf-8")
    from app.service.analyst.runtime_store import AnalystRuntimeStore

    if not await AnalystRuntimeStore.owns_active_lease(run_id, lease):
        raise ForbiddenException("运行租约失效")
    updated = await db.analysis_artifacts.update_one(
        {"_id": artifact_id, "state": "uploading"}, {"$set": {"state": "ready"}}
    )
    if not updated.matched_count:
        raise RuntimeError("附件未确认")
    return info


async def read_text(artifact_id: str, run_id: str, user_id: str, offset: int, limit: int, *, tool=False) -> dict:
    """按字符分页读取，复核运行归属、来源权限、保留策略及内容摘要。

    Args:
        artifact_id: 服务端随机生成的附件编号。
        run_id: 使用附件的运行编号。
        user_id: 来自可信身份的操作人。
        offset: 字符起点。
        limit: 本次字符数。
        tool: 是否由本次运行的模型请求。

    Returns:
        分页内容和下一段起点，不包含对象键或存储凭证。
    """
    db = get_mongodb()
    denied = ForbiddenException("附件不可用或已过期，请重新生成")
    if not run_id or not user_id or offset < 0 or not 1 <= limit <= 8192:
        raise denied
    doc = await db.analysis_artifacts.find_one({
        "_id": artifact_id, "run_id": run_id, "owner_user_id": user_id, "state": "ready",
        "$or": [{"expires_at": {"$gt": datetime.now()}}, {"retained_by.0": {"$exists": True}}],
    })
    if not doc:
        raise denied
    if tool:
        if doc["session_id"] != context.get_current_session_id() or run_id != context.get_current_run_id():
            raise denied
        actor = await authorize_run(user_id, doc["session_id"], doc["workspace_id"])
    else:
        actor = await live_actor(user_id)
        session = await db.nanobot_sessions.find_one(
            {"_id": doc["session_id"], **session_filter(actor=actor, require_read=True)}, MATERIAL_FIELDS
        )
        if not session or not await can_read_material(session, actor):
            raise denied
    if not actor.allows(*doc["required_permissions"]):
        raise denied
    if doc.get("retained_by"):
        from app.service.analyst.reports import inspect_report

        # 报告可能在附件生成后增加了来源，下载前也须检查最终的访问范围。
        for report_id in doc["retained_by"]:
            try:
                report = await inspect_report(report_id, actor=actor)
            except (NotFoundException, ForbiddenException) as exc:
                raise denied from exc
            if (report.get("restricted") or report.get("run_id") != run_id
                    or artifact_id not in report["payload"]["artifact_ids"]):
                raise denied
    raw = await cos.download_bytes(doc["key"])
    if hashlib.sha256(raw).hexdigest() != doc["sha256"]:
        raise denied
    text = raw.decode()
    end = min(len(text), offset + limit)
    return {"artifact_id": artifact_id, "offset": offset, "content": text[offset:end],
            "next_offset": end if end < len(text) else None, "sha256": doc["sha256"]}


async def expire_artifacts() -> None:
    """过期标记后再次核对保留引用，删除失败下一批重试。"""
    db = get_mongodb()
    criteria = {"expires_at": {"$lte": datetime.now()}, "retained_by.0": {"$exists": False}}
    async for doc in db.analysis_artifacts.find(
        {**criteria, "state": {"$in": ["uploading", "ready", "expired"]}}, {"key": 1}
    ).limit(50):
        match = {"_id": doc["_id"], **criteria}
        expired = await db.analysis_artifacts.update_one(match, {"$set": {"state": "expired"}})
        if not expired.matched_count or not await db.analysis_artifacts.find_one({**match, "state": "expired"}):
            continue
        if await cos.delete_file(doc["key"]):
            await db.analysis_artifacts.update_one(match, {"$set": {"state": "deleted"}})


@tool_parameters({
    "type": "object", "properties": {
        "artifact_id": {"type": "string"}, "offset": {"type": "integer", "minimum": 0},
        "limit": {"type": "integer", "minimum": 1, "maximum": 8192},
    }, "required": ["artifact_id"], "additionalProperties": False,
})
class ReadArtifactTool(Tool):
    """分段读取当前运行生成的私有附件。"""

    name = "read_artifact"
    description = "从本轮工具生成的附件中按字符读取一段，按 next_offset 继续。"
    read_only = True

    async def execute(self, artifact_id: str, offset: int = 0, limit: int = 4096) -> ToolResult:
        """不接受模型提供的身份、会话或运行信息。"""
        page = await read_text(artifact_id, context.get_current_run_id(),
                               context.get_current_initiator_user_id(), offset, limit, tool=True)
        return ToolResult("success", json.dumps(page, ensure_ascii=False))
