"""消息采集批次。每个范围只保留一页待确认数据，业务进度和最后一张回执原子切换。"""

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.core.exceptions import BadRequestException, ForbiddenException
from app.db.mongodb import get_mongodb
from app.models.action.action import ActionInstanceModel, ActionInstanceNodeModel
from app.models.action.component_run import ComponentRunModel
from app.schemas.action.accounts import AccountBinding
from app.schemas.action.sdk import SDKAccountRequest, SDKMessageRequest
from app.schemas.constants import LOCAL_BACKEND
from app.service.action.account.credentials import collector_credentials
from app.service.action.account.runtime import authorized_account, check_run
from app.service.action.telegram import OUTPUT_PORT, STORAGE_PORT, TELEGRAM_NODE_ID, VERIFY_STORAGE_ID


def _digest(value) -> str:
    """稳定编码与 SDK 分项摘要保持一致。"""
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def _scope(cfg: dict) -> str:
    """范围排除行动 ID 和每轮预算，相同身份下的同一范围可重复续跑。"""
    mode = cfg["telegram_mode"]
    scope = ["telegram.v1", cfg["account_id"], cfg.get("conversation_id"), mode]
    if mode == "history":
        scope.extend([cfg.get("start_time"), cfg.get("end_time")])
    elif mode == "members":
        scope.append(cfg["member_filter"])
    elif mode == "refresh":
        scope.append(cfg.get("user_ids", []))
    return _digest(scope)


def _validate_page(parts: list, cursor: dict, cfg: dict) -> dict:
    """核对平台、业务键、数量和边界，不接受任意 MongoDB 字段或命令。

    Args:
        parts: SDK 生成的分项数组。
        cursor: 本页成功后的进度。
        cfg: 已授权节点的冻结配置。
    """
    mode, cid = cfg["telegram_mode"], cfg["conversation_id"]
    if (not isinstance(parts, list) or len(parts) > 1200 or not isinstance(cursor, dict)
            or cursor.keys() - {"low", "high", "before", "done", "offset", "coverage", "scan", "fingerprint", "refreshed_at"}
            or len(json.dumps(cursor)) > 1024):
        raise BadRequestException("消息页结构或预算无效")
    for key in ("low", "high", "before", "offset"):
        if key in cursor and (type(cursor[key]) is not int or not 0 <= cursor[key] < 2**63):
            raise BadRequestException("同步边界无效")
    for key in ("scan", "fingerprint", "coverage", "refreshed_at"):
        if key in cursor and not isinstance(cursor[key], str):
            raise BadRequestException("同步范围无效")
    if "done" in cursor and type(cursor["done"]) is not bool:
        raise BadRequestException("同步状态无效")
    result, seen = {}, set()
    messages = members = size = 0
    for part in parts:
        if not isinstance(part, dict) or set(part) != {"schema", "kind", "part_key", "payload"} or part["schema"] != "csi.messaging.v1":
            raise BadRequestException("消息分项协议无效")
        kind, doc = part["kind"], part["payload"]
        if (not isinstance(doc, dict) or doc.get("platform") != "Telegram" or not isinstance(doc.get("crawled_at"), str)
                or (kind != "user" and doc.get("conversation_id") != cid)):
            raise BadRequestException("消息归属不匹配")
        if kind == "message" and doc.get("record_type") == "conversation":
            source = f"telegram:conversation:{cid}"
        elif kind == "message" and doc.get("record_type") == "message" and mode in {"history", "incremental"}:
            messages += 1
            if type(doc.get("sequence")) is not int or doc["sequence"] <= 0 or str(doc["sequence"]) != doc.get("message_id"):
                raise BadRequestException("消息标识无效")
            source = f"telegram:{cid}:{doc['sequence']}"
        elif kind in ("user", "membership") and re.fullmatch("[1-9][0-9]{0,18}", str(doc.get("user_id"))):
            uid = doc["user_id"]
            if not isinstance(uid, str):
                raise BadRequestException("用户 ID 需要使用字符串")
            if kind == "membership":
                if mode != "members" or doc.get("status") not in {"active", "banned", "left"}:
                    raise BadRequestException("无效的成员关系")
                members += 1
                source = f"telegram:membership:{cid}:{uid}"
            else:
                source = f"telegram:user:{uid}"
        else:
            raise BadRequestException("分项类型与任务模式不一致")
        if source in seen or doc.get("source_id") != source or part["part_key"] != f"{kind}:{source}":
            raise BadRequestException("分项键无效或重复")
        seen.add(source)
        encoded = json.dumps(part, ensure_ascii=False, allow_nan=False).encode()
        size += len(encoded)
        if size > 8_000_000 or len(encoded) > 512_000 or re.search(
            rb'"(?:api_hash|api_id|session|access_hash|phone|auth_key|file_reference|\$[^"]*)"\s*:', encoded
        ):
            raise BadRequestException("消息分项超限或包含不允许保存的字段")
        fingerprint = _digest({key: part[key] for key in ("kind", "payload", "part_key")})
        result[fingerprint] = part
    if messages > cfg["max_messages"] or members > cfg["max_members"]:
        raise BadRequestException("消息或成员数量超过冻结的预算")
    return result


async def _merge_external(db, part: dict, cfg: dict) -> None:
    """使用子集字段和乐观锁更新用户或成员，旧快照不能回退新资料。

    Args:
        db: 当前 CSI 数据库。
        part: 从待确认页中读取的已核验记录。
        cfg: 对应采集范围。
    """
    doc = part["payload"]
    person = part["kind"] == "user"
    table = db.external_users if person else db.conversation_members
    key = {"platform": "Telegram", "user_id": doc["user_id"]}
    if not person:
        key["conversation_id"] = cfg["conversation_id"]
    fields = ({"entity_type", "uuid", "username", "display_name", "is_bot", "verified", "avatar",
               "status", "spider_name", "data_version"} if person else {"role", "status", "joined_at", "left_at"})
    stamp = datetime.fromisoformat(doc["crawled_at"].replace("Z", "+00:00")).astimezone(timezone.utc).isoformat()
    for _ in range(5):
        old = await table.find_one(key) or {}
        if old.get("last_seen_at", "") > stamp:
            await table.update_one(key, {"$min": {"first_seen_at": stamp}})
            return
        patch = {k: doc[k] for k in fields if doc.get(k) is not None}
        patch.update(crawled_at=stamp, last_seen_at=stamp, source_id=doc["source_id"])
        if person:
            merged = {**old, **patch}
            patch["profile_hash"] = _digest({k: merged[k] for k in fields if k in merged})
        elif patch.get("status") == "active" and old.get("status") in {"left", "banned"}:
            patch.update(left_at=None, joined_at=doc.get("joined_at"))
        try:
            update = await table.update_one(
                {**key, "_sync_revision": old.get("_sync_revision", {"$exists": False})},
                {"$set": patch, "$min": {"first_seen_at": stamp}, "$inc": {"_sync_revision": 1}},
                upsert=not old,
            )
        except DuplicateKeyError:
            continue
        if update.matched_count or update.upserted_id is not None:
            return
    raise BadRequestException("用户或成员资料已变化，请重放本批次")


async def _consumer(context, request: SDKMessageRequest) -> dict:
    """校验实际存储组件与上游关系，按确认项推进，ES 失败时保留原页。

    Args:
        context: 已验证的组件执行身份。
        request: prepare 核对写入对象并合并辅助记录，commit 确认整批持久写入。
    """
    denied = ForbiddenException("入库任务不属于当前消息页或执行权限已失效")
    run = await ComponentRunModel.find_one({
        "_id": context.component_run_id, "action_id": context.action_id, "node_instance_id": context.node_instance_id,
        "component_id": VERIFY_STORAGE_ID, "execution_backend": LOCAL_BACKEND, "attempt": request.attempt,
        "status": "running", "cancel_requested": {"$ne": True}, "lease_expires_at": {"$gt": datetime.now()},
    })
    if not run:
        raise denied
    node = await ActionInstanceNodeModel.find_one({
        "_id": context.node_instance_id, "action_id": context.action_id, "status": "running",
        "finalization_claimed": {"$ne": True},
    })
    action = await ActionInstanceModel.find_one({"_id": context.action_id, "is_deleted": False, "status": "running"})
    if not action or not node or not action.execution_plan_snapshot:
        raise denied
    plan = action.execution_plan_snapshot
    edges = [e for e in plan.edges if e.target == node.node_id and e.data_type == "reference"
             and e.target_port_id == STORAGE_PORT and e.source_port_id == OUTPUT_PORT]
    if len(edges) != 1:
        raise denied
    source = next((n for n in plan.nodes if n.id == edges[0].source and n.definition_id == TELEGRAM_NODE_ID), None)
    target = next((n for n in plan.nodes if n.id == node.node_id and n.definition_id == node.definition_id), None)
    if not source or not target or not run.local_release or (
        target.execution.config["component"]["local_releases"].get(VERIFY_STORAGE_ID) != run.local_release
    ):
        raise denied
    cfg = source.instance_config
    account = await authorized_account(AccountBinding.model_validate(cfg), action.initiator_user_id)
    if account.auth_version != cfg["_account_version"] or not account.enabled:
        raise denied
    db = get_mongodb()
    scope = _scope(cfg)
    page, keys = request.data.get("page"), request.data.get("keys")
    if (not isinstance(page, str) or not isinstance(keys, list) or not 0 < len(keys) <= 1200
            or not all(isinstance(k, str) and re.fullmatch("[0-9a-f]{64}", k) for k in keys)):
        raise denied
    owner = {"_id": scope, "pending.id": page, "pending.action": action.id, "pending.source": source.id}
    state = await db.message_sync.find_one({"_id": scope})
    pending = (state or {}).get("pending") or {}
    if not pending or pending.get("id") != page:
        last = (state or {}).get("last_receipt", {})
        if (last.get("id") == page and last.get("action") == action.id and last.get("source") == source.id
                and set(keys) <= set(last["keys"])):
            return {"committed": True, "duplicate": True}
        raise denied
    if (pending["action"] != action.id or pending["source"] != source.id or not set(keys) <= pending["parts"].keys()):
        raise denied
    if request.operation == "prepare":
        for key in set(keys).difference(pending["acks"]):
            part = pending["parts"][key]
            if part["kind"] != "message":
                await _merge_external(db, part, cfg)
        result = await db.message_sync.update_one(owner, {"$addToSet": {"pending.prepared": {"$each": keys}}})
        if not result.matched_count:
            raise denied
        return {"prepared": len(keys)}
    if not set(keys) <= set(pending.get("prepared", [])):
        raise denied
    saved = await db.message_sync.find_one_and_update(
        owner, {"$addToSet": {"pending.acks": {"$each": keys}}}, return_document=ReturnDocument.AFTER,
    )
    if not saved:
        raise denied
    remaining = len(pending["parts"]) - len(saved["pending"]["acks"])
    if not remaining:
        receipt = {"id": page, "action": action.id, "source": source.id, "keys": list(pending["parts"])}
        await db.message_sync.update_one(owner, {
            "$set": {"cursor": pending["cursor"], "last_receipt": receipt, "committed_at": datetime.now(timezone.utc)},
            "$unset": {"pending": ""}, "$inc": {"revision": 1},
        })
    return {"committed": not remaining, "remaining": remaining}


async def exchange_batch(context, request: SDKMessageRequest) -> dict:
    """在执行租约下核验身份、保留未确认页并交付入库回执。

    Args:
        context: 已核验签名和本次运行次数的组件上下文。
        request: SDK 发来的有界批次操作。
    """
    if request.operation in {"prepare", "commit"}:
        return await _consumer(context, request)
    db = get_mongodb()
    owner = {"run": context.component_run_id, "attempt": request.attempt}
    if request.operation == "close":
        await db.message_accounts.update_one(owner, {"$unset": {"run": "", "attempt": "", "lease_until": "", "verified": ""}})
        return {"closed": True}
    account, binding, cfg = await check_run(context, SDKAccountRequest(site="telegram", attempt=request.attempt))
    denied = ForbiddenException("Telegram 会话身份不匹配、账号正在使用或同步范围已变化")
    if (account.status != "ACTIVE" or account.session_integrity_error
            or (await collector_credentials(account, "telegram")).versions != cfg.get("_credential_versions")):
        raise denied
    identity = {"_id": binding.account_id, **owner}
    now = datetime.now(timezone.utc)
    verify = cfg["telegram_mode"] == "verify"
    scope = _scope(cfg)
    node = await ActionInstanceNodeModel.find_one({"_id": context.node_instance_id, "action_id": context.action_id})
    if not node or node.definition_id != TELEGRAM_NODE_ID:
        raise denied
    source = node.node_id
    if request.operation == "open":
        initial = await db.message_accounts.find_one({"_id": binding.account_id})
        if not verify and not (initial or {}).get("user_id"):
            raise BadRequestException("请先运行 Telegram 核验身份模式")
        # 运行超时上限为 420 秒。客户端正常断开后立即释放，异常退出保留防并发缓冲。
        try:
            locked = await db.message_accounts.find_one_and_update(
                {"_id": binding.account_id, "$or": [{"run": None}, owner, {"lease_until": {"$lt": now}}]},
                {"$set": {**owner, "lease_until": now + timedelta(seconds=480)}},
                upsert=True, return_document=ReturnDocument.AFTER,
            )
        except DuplicateKeyError:
            raise denied from None
        if verify:
            return {"revision": 0}
        try:
            state = await db.message_sync.find_one_and_update(
                {"_id": scope, "user_id": locked["user_id"]},
                {"$setOnInsert": {"revision": 0, "cursor": {}, "conversation_id": cfg["conversation_id"],
                                  "account_id": binding.account_id, "mode": cfg["telegram_mode"]}},
                upsert=True, return_document=ReturnDocument.AFTER,
            )
            cursor = state["cursor"]
            if cfg["telegram_mode"] == "incremental" and not cursor and cfg.get("incremental_start") == "baseline":
                history = await db.message_sync.find_one({
                    "_id": _scope({**cfg, "telegram_mode": "history"}), "user_id": locked["user_id"],
                })
                baseline = (history or {}).get("cursor", {})
                if "high" not in baseline:
                    raise BadRequestException("尚无已入库的历史基线，请先回补或明确从现在开始")
                cursor = {"low": baseline["high"]}
            result = {"revision": state["revision"], "cursor": cursor}
            if pending := state.get("pending"):
                if (pending["action"] != context.action_id or pending["source"] != source) and await ActionInstanceModel.find_one({
                    "_id": pending["action"], "status": {"$in": ["pending", "running", "paused"]},
                }):
                    raise BadRequestException("同一范围的消息页仍在入库，请等待上次行动结束")
                updated = await db.message_sync.update_one(
                    {"_id": scope, "pending.id": pending["id"], "pending.action": pending["action"]},
                    {"$set": {"pending.action": context.action_id, "pending.source": source}},
                )
                if not updated.matched_count:
                    raise denied
                result["pending"] = [
                    {**part, "event_key": pending["id"] + ":" + key}
                    for key, part in pending["parts"].items() if key not in pending["acks"]
                ]
                # 最后一项已确认、但写入游标前退出时，重复确认同一项即可完成封口。
                if not result["pending"]:
                    key, part = next(iter(pending["parts"].items()))
                    result["pending"] = [{**part, "event_key": pending["id"] + ":" + key}]
            return result
        except Exception:
            await db.message_accounts.update_one(identity, {"$unset": {"run": "", "attempt": "", "lease_until": ""}})
            raise
    if request.operation == "identity":
        uid = request.data.get("user_id")
        if not isinstance(uid, str) or not re.fullmatch("[1-9][0-9]{0,18}", uid):
            raise denied
        match = {**identity, "user_id": {"$in": [None, uid]} if verify else uid, "lease_until": {"$gt": now}}
        checked = await db.message_accounts.update_one(match, {"$set": {
            "user_id": uid, "verified": True, "verified_at": now, "versions": cfg["_credential_versions"],
        }})
        if not checked.matched_count:
            raise denied
        return {"verified": True}
    current = await db.message_accounts.find_one({**identity, "verified": True, "lease_until": {"$gt": now}})
    if verify or not current:
        raise denied
    revision, cursor = request.data.get("revision"), request.data.get("cursor")
    if type(revision) is not int or revision < 0:
        raise denied
    parts = _validate_page(request.data.get("parts"), cursor, cfg)
    # 解析并校验真实会话成功后才绑定来源，错误的解析提示不能占用会话。
    try:
        await db.message_sources.update_one(
            {"_id": "telegram:" + cfg["conversation_id"], "user_id": current["user_id"], "account_id": binding.account_id},
            {"$setOnInsert": {"created_at": now}}, upsert=True,
        )
    except DuplicateKeyError:
        raise denied from None
    page = _digest([scope, revision])
    if parts:
        update = {"$set": {"pending": {
            "id": page, "action": context.action_id, "source": source, "cursor": cursor,
            "parts": parts, "acks": [], "prepared": [], "received_at": now,
        }}}
    else:
        update = {"$set": {"cursor": cursor, "committed_at": now}, "$inc": {"revision": 1}}
    result = await db.message_sync.update_one(
        {"_id": scope, "revision": revision, "pending": {"$exists": False}}, update,
    )
    if not result.matched_count:
        pending = await db.message_sync.find_one({"_id": scope, "pending.id": page, "pending.action": context.action_id})
        if not pending or pending["pending"]["parts"] != parts:
            raise denied
    return {"page": page, "expected": len(parts)}
