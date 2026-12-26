"""本地消息治理。只操作 CSI 的已核实记录，不发起任何 Telegram 写入。"""

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.exceptions import BadRequestException, ForbiddenException, NotFoundException
from app.db.elasticsearch import get_es
from app.db.mongodb import get_mongodb
from app.service.auth.service import has_backend_permissions
from app.service.files.catalog import withdraw
from app.service.message import MANAGE, MISSING, find_rows, message_query, resolve


class MessageDecision(BaseModel):
    """管理员逐条确认当前可见版本，防止旧页面应用到编辑后的消息。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["withdraw", "announce", "unannounce"]
    message_id: str = Field(pattern=r"^[1-9][0-9]{0,9}$")
    version: str = Field(min_length=1, max_length=64)


async def suppress_pending(db, cid, page, parts):
    """撤回后清除暂存正文，摘要键继续参与原页回执，重放只下发剩余项。

    Args:
        db: CSI 数据库。
        cid: 已核实的会话。
        page: 不可跨版本复用的待确认页编号。
        parts: 当前页的受限分项。
    """
    targets = {key: part["payload"]["uuid"] for key, part in parts.items()
               if part and part["kind"] == "message" and part["payload"].get("record_type") == "message"}
    if not targets:
        return []
    removed = await db.message_withdrawals.distinct("_id", {"_id": {"$in": list(targets.values())}, "conversation_id": cid})
    hidden = [key for key, uuid in targets.items() if uuid in removed]
    if hidden:
        await db.message_sync.update_one({"conversation_id": cid, "pending.id": page}, {
            "$set": {f"pending.parts.{key}": None for key in hidden},
            "$addToSet": {"pending.acks": {"$each": hidden}},
        })
    return hidden


async def decide(user, uuid, choice):
    """明确认定公告或撤回当前版本，保留最小防重放标记。

    Args:
        user: 当前已授权操作人。
        uuid: 当前消息的 CSI 编号。
        choice: 明确的人工操作、原生编号和所见版本。
    """
    if not await has_backend_permissions(user, [MANAGE]):
        raise ForbiddenException("没有消息管理权限")
    item = await resolve(user, uuid, roles=["message"])
    cid = item["conversation_id"]
    if (choice.message_id != item["message_id"] or choice.version != (item.get("edit_at") or item["publish_at"])
            or not item.get("content_hash")):
        raise BadRequestException("消息已变化，请重新确认")
    source = {"_id": "telegram:" + cid}
    db, es = get_mongodb(), get_es()
    audit = {"at": datetime.now(timezone.utc), "operator": user.id}
    if choice.action != "withdraw":
        profile = await find_rows(message_query([cid], [{"term": {"pinned_message_ids": item["source_id"]}}],
                                                roles=["conversation"]))
        if not profile:
            raise NotFoundException(MISSING)
        if choice.action == "announce":
            await db.message_sources.update_one(source, {"$set": {"announcement": {
                **audit, "uuid": uuid, "hash": item["content_hash"],
            }}})
        else:
            await db.message_sources.update_one({**source, "announcement.uuid": uuid}, {"$unset": {"announcement": ""}})
        return
    result = await es.update(
        index="message", id=uuid, require_alias=True, refresh="wait_for", retry_on_conflict=2,
        script={"lang": "painless", "source": """
            if (ctx._source.deleted == true || ctx._source.content_hash != params.hash ||
                ctx._source.content_clock != params.clock || ctx._source.source_id != params.source) {
              ctx.op = 'noop'; return;
            }
            ctx._source.keySet().retainAll(params.keep);
            ctx._source.deleted = true;
            ctx._source.status = 'deleted';
        """, "params": {
            "hash": item["content_hash"], "clock": item["content_clock"], "source": item["source_id"],
            "keep": ["uuid", "source_id", "entity_type", "record_type", "platform", "spider_name", "conversation_id",
                     "message_id", "sequence", "highlight", "nsfw", "data_version"],
        }},
    )
    if result["result"] != "updated":
        raise BadRequestException("消息已变化，请重新确认")
    await db.message_withdrawals.update_one({"_id": uuid}, {"$setOnInsert": {**audit, "conversation_id": cid}}, upsert=True)
    # 使仍停在其他页的旧快照一并失效，避免结果总数继续包含已撤回的记录。
    await db.message_sources.update_one(source, {"$inc": {"visibility_revision": 1}})
    await db.message_history.delete_many({"uuid": uuid})
    await db.message_sources.update_one({**source, "announcement.uuid": uuid}, {"$unset": {"announcement": ""}})
    async for state in db.message_sync.find({"conversation_id": cid, "pending": {"$exists": True}}, {"pending": 1}):
        await suppress_pending(db, cid, state["pending"]["id"], state["pending"]["parts"])
    await db.annotations.update_many({"entity_type": "message", "meta.message_uuid": uuid},
                                     {"$set": {"target.text_offset.text": ""}})
    # 立即使旧引用和票据失效，不删除可能仍受其他授权引用的私有对象。
    async for head in db.file_sync_heads.find({"owner_type": "message", "owner_id": uuid, "set_id": {"$ne": None}}):
        receipt = {"_id": head["receipt"], "owner_key": head["_id"], "generation": head["generation"]}
        await withdraw(db, receipt, "message:" + uuid, restore=False)
