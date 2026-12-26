"""仅在明确会话和期限内保留被实质编辑替代的旧消息，历史不参与全局检索。"""

import re
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from elasticsearch import NotFoundError
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from pymongo import UpdateOne

from app.core.exceptions import BadRequestException, NotFoundException
from app.core.safe_mode import safe_mode
from app.db.elasticsearch import get_es
from app.db.mongodb import get_mongodb
from app.service.auth.service import has_backend_permissions
from app.service.files.policy import digest
from app.service.files.telegram_links import source_binding
from app.service.message import MEDIA, MISSING, content_version, resolve


class HistorySettings(BaseSettings):
    """历史仅在保留天数和会话白名单同时配置后开启。"""

    model_config = SettingsConfigDict(env_file=".env", env_prefix="MESSAGE_HISTORY_", extra="ignore")
    days: int = Field(0, ge=0, le=3650)
    chats: str = ""


@lru_cache(maxsize=1)
def retention() -> dict[str, int]:
    """拒绝通配符与无效范围，禁止因为启用历史而默认归档所有会话。"""
    cfg = HistorySettings()
    ids = {part.strip() for part in cfg.chats.split(",") if part.strip()}
    if not cfg.days:
        return {}
    if not ids or any(not re.fullmatch(r"-[1-9][0-9]{0,18}", value) for value in ids):
        raise ValueError("启用消息历史需明确指定会话 ID")
    return dict.fromkeys(ids, cfg.days)


async def ensure_history(db):
    """使用 MongoDB 到期索引清理旧版本，接口仍会即时排除过期记录。"""
    if retention():
        await db.message_history.create_index("expires_at", expireAfterSeconds=0)
        await db.message_history.create_index([("uuid", 1), ("clock", -1)])


async def capture(db, origin, pending, keys, *, commit=False):
    """准备阶段保存不可见的旧版本，ES 确认实质替换后才开放读取。

    Args:
        db: 与消息进度相同的数据库。
        origin: 已重新核验来源账号的会话绑定。
        pending: 本次有待确认的消息页。
        keys: 本批次提交的分项。
        commit: 为真时复核实际落库的内容并幂等确认。
    """
    cid = origin["_id"].split(":", 1)[1]
    days = retention().get(cid)
    binding = source_binding(origin)
    if not days or not binding:
        return
    docs = {}
    for key in set(keys).difference(pending["acks"]):
        entry = pending["parts"].get(key)
        row = entry and entry["payload"]
        if (row and row.get("record_type") == "message" and row.get("conversation_id") == cid
                and row.get("edit_at") and row.get("content_hash")):
            docs[row["uuid"]] = row
    if not docs:
        return
    now = datetime.now(timezone.utc)
    es = get_es()
    try:
        result = await es.mget(index="message", ids=list(docs), source_includes=[
            "uuid", "source_id", "conversation_id", "deleted", "status", "nsfw", "version_conflict",
            "content_hash", "content_clock", "publish_at", "edit_at", "clean_content", "media_resources", "message_type",
        ])
    except NotFoundError:
        if commit or await es.indices.exists_alias(name="message"):
            raise
        return
    if len(result["docs"]) != len(docs) or any("error" in item for item in result["docs"]):
        raise BadRequestException("消息历史来源暂时不可读，请按原页续跑")
    writes = []
    for hit in result["docs"]:
        saved = hit.get("_source") or {}
        if not saved or saved.get("deleted") or saved.get("status") == "deleted" or saved.get("version_conflict"):
            continue
        uid = hit["_id"]
        incoming = docs[uid]
        if (saved.get("uuid") != uid or saved.get("conversation_id") != cid
                or saved.get("source_id") != incoming["source_id"] or not saved.get("content_hash")):
            continue
        target = int(datetime.fromisoformat(incoming["edit_at"].replace("Z", "+00:00")).timestamp() * 1_000_000)
        stamp = saved.get("content_clock")
        if not isinstance(stamp, int):
            continue
        identity = {"uuid": uid, "binding": binding, "next_clock": target,
                    "next_hash": incoming["content_hash"]}
        if commit:
            if stamp == target and saved["content_hash"] == incoming["content_hash"]:
                writes.append(UpdateOne({**identity, "confirmed": False}, {"$set": {"confirmed": True}}))
        elif target > stamp and incoming["content_hash"] != saved["content_hash"]:
            # 历史只保留原文与附件描述，不保留文件句柄、对象地址、原始响应或派生文件。
            media = [{k: item[k] for k in ("type", "file_name", "mime_type", "size") if k in item}
                     for item in saved.get("media_resources") or []]
            previous = {**identity, "page": pending["id"], "conversation_id": cid, "clock": stamp, "confirmed": False,
                        "content_version": content_version(saved), "nsfw": saved.get("nsfw"),
                        "version_at": saved.get("edit_at") or saved["publish_at"], "replaced_at": incoming["edit_at"],
                        "message_type": saved.get("message_type"), "clean_content": saved.get("clean_content", ""),
                        "media_resources": media, "saved_at": now, "expires_at": now + timedelta(days=days)}
            version_id = digest([uid, binding, stamp, previous["content_version"], target, incoming["content_hash"]])
            writes.append(UpdateOne({"_id": version_id}, {"$setOnInsert": previous}, upsert=True))
    if writes:
        await db.message_history.bulk_write(writes, ordered=False)
        deleted = await db.message_withdrawals.distinct("_id", {"_id": {"$in": list(docs)}})
        if deleted:
            await db.message_history.delete_many({"uuid": {"$in": deleted}})


async def history_page(user, uuid, page):
    """只展示同一来源内、尚未到期的真实修订，媒体权限独立校验。

    Args:
        user: 有时间线读取权限的当前访问者。
        uuid: 需要定位的现存消息。
        page: 从一开始的修订页码。
    """
    row = await resolve(user, uuid, roles=["message"])
    cid = row["conversation_id"]
    days = retention().get(cid)
    result = {"enabled": bool(days), "retention_days": days, "items": [], "more": False}
    if not days:
        return result
    db = get_mongodb()
    origin = await db.message_sources.find_one({"_id": "telegram:" + cid})
    binding = source_binding(origin or {})
    if not binding or await db.message_withdrawals.find_one({"_id": uuid}):
        raise NotFoundException(MISSING)
    now = datetime.now(timezone.utc)
    filters = {"uuid": uuid, "binding": binding, "conversation_id": cid, "confirmed": True,
               "expires_at": {"$gt": now}, "saved_at": {"$gt": now - timedelta(days=days)}}
    if safe_mode.get():
        filters["nsfw"] = False
    projection = dict.fromkeys(("content_version", "version_at", "replaced_at", "clean_content", "message_type"), 1)
    projection["_id"] = 0
    if await has_backend_permissions(user, [MEDIA]):
        projection["media_resources"] = 1
    rows = await db.message_history.find(filters, projection).sort("clock", -1).skip((page - 1) * 20).limit(21).to_list(21)
    result.update(items=rows[:20], more=len(rows) > 20)
    return result
