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
from app.service.action.message_progress import (
    REASONS, confirmed_progress, member_start, progress_view, receipt_sample, recheck_cursor, recheck_offer,
)
from app.service.files.telegram_links import source_binding
from app.service.message_moderation import suppress_pending
from app.service.message_history import capture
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
        if cfg.get("refresh_pins"):
            scope.append("pins")
    elif mode == "recheck":
        scope.extend([cfg.get("recheck_ids", []), cfg.get("recheck_recent"), cfg.get("start_time"), cfg.get("end_time")])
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
            or cursor.keys() - {"low", "high", "before", "done", "offset", "coverage", "scan", "fingerprint",
                                "refreshed_at", "reason", "checked", "previous", "roster_version"}
            or len(json.dumps(cursor)) > 1024):
        raise BadRequestException("消息页结构或预算无效")
    for key in ("low", "high", "before", "offset", "checked", "roster_version"):
        if key in cursor and (type(cursor[key]) is not int or not 0 <= cursor[key] < 2**63):
            raise BadRequestException("同步边界无效")
    for key in ("scan", "fingerprint", "coverage", "refreshed_at", "reason", "previous"):
        if key in cursor and not isinstance(cursor[key], str):
            raise BadRequestException("同步范围无效")
    if "done" in cursor and type(cursor["done"]) is not bool:
        raise BadRequestException("同步状态无效")
    if mode == "members" and (
        cursor.get("coverage") not in {"running", "partial", "complete", "restricted", "failed"}
        or cursor.get("reason") and cursor["reason"] not in REASONS
        or not cursor.get("scan") or "offset" not in cursor
        or bool(cursor["offset"]) != (cursor["coverage"] == "running")
    ):
        raise BadRequestException("成员名单轮次或覆盖状态无效")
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
            if doc.get("pins_complete") and not (mode == "refresh" and cfg.get("refresh_pins")):
                raise BadRequestException("未启用完整置顶核验")
            if (any(not re.fullmatch(f"telegram:{cid}:[1-9][0-9]{{0,9}}", str(key))
                    for key in doc.get("pinned_message_ids", [])) or len(doc.get("pinned_message_ids", [])) > 10):
                raise BadRequestException("置顶消息不属于当前会话")
            source = f"telegram:conversation:{cid}"
        elif kind == "message" and doc.get("record_type") == "message" and mode in {"history", "incremental", "recheck"}:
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
                if doc.get("role") not in {None, "owner", "admin", "member", "restricted"} or (
                    cfg["member_filter"] == "admins" and doc.get("role") not in {"owner", "admin"}
                ):
                    raise BadRequestException("成员角色超出范围")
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
    docs = [p["payload"] for p in parts]
    speakers = {d.get("sender_id") for d in docs if d.get("record_type") == "message" and d.get("sender_type") in {"user", "bot"}}
    known = ({p["payload"]["user_id"] for p in parts if p["kind"] == "membership"} if mode == "members"
             else set(cfg.get("user_ids", [])) if mode == "refresh" else speakers)
    if any(p["kind"] == "user" and p["payload"]["user_id"] not in known for p in parts):
        raise BadRequestException("用户资料缺少本页的可见依据")
    if messages > cfg["max_messages"] or members > cfg["max_members"]:
        raise BadRequestException("消息或成员数量超过冻结的预算")
    return result


async def _merge_external(db, part: dict, cfg: dict, *, cursor=None, binding="", active=None) -> None:
    """按证据来源合并资料，角色、轮次和个人档案分开保存。

    Args:
        db: 当前 CSI 数据库。
        part: 已验证的用户或成员分项。
        cfg: 受权节点的冻结配置。
        cursor: 当前待确认名单页的轮次。
        binding: 当前会话及采集身份的摘要。
        active: 实际发言时间，没有发言证据时为空。
    """
    doc = part["payload"]
    person = part["kind"] == "user"
    key = {"platform": "Telegram", "user_id": doc["user_id"]}
    scoped = {**key, "conversation_id": cfg["conversation_id"]}
    stamp = datetime.fromisoformat(doc["crawled_at"].replace("Z", "+00:00")).astimezone(timezone.utc).isoformat()
    if person:
        fields = {"entity_type", "uuid", "username", "display_name", "is_bot", "verified", "avatar",
                  "status", "spider_name", "data_version"}
        destinations = [(db.external_users, key)]
        # 仅成员/指定刷新中核实的资料支持按会话展示。发言者的快照从获准消息本身读取。
        if binding and cfg["telegram_mode"] in {"members", "refresh"}:
            destinations.append((db.message_user_sources, scoped))
    else:
        fields = {"role", "status", "joined_at", "left_at"}
        destinations = [(db.conversation_members, scoped)]
    for table, match in destinations:
        for _ in range(6):
            old = await table.find_one(match) or {}
            local = person and "conversation_id" in match
            if local and old and old.get("binding") != binding:
                raise ForbiddenException("当前用户资料的会话来源已变化")
            patch = {k: doc[k] for k in fields if doc.get(k) is not None}
            patch.update(crawled_at=stamp, last_seen_at=stamp, source_id=doc["source_id"])
            if old.get("last_seen_at", "") > stamp:
                patch = {}
            elif person:
                if local:
                    patch.update(binding=binding, evidence=cfg["telegram_mode"])
                if doc.get("status") == "deleted":
                    patch.update(avatar=None, username=None, display_name=None)
                merged = {**old, **patch}
                patch["profile_hash"] = _digest({k: merged[k] for k in fields if k in merged})
            else:
                if patch.get("status") == "active" and old.get("status") in {"left", "banned"}:
                    patch.update(left_at=None, joined_at=doc.get("joined_at"), role=doc.get("role"))
                elif patch.get("status") in {"left", "banned"}:
                    patch.update(left_at=doc.get("left_at"), role=doc.get("role"))
                if (cursor or {}).get("scan"):
                    patch[f"scans.{cfg['member_filter']}"] = cursor["scan"]
            update = {"$min": {"first_seen_at": stamp}, "$inc": {"_sync_revision": 1}}
            if patch:
                update["$set"] = patch
            if person and active:
                update["$max"] = {"last_active_at": active}
            try:
                result = await table.update_one(
                    {**match, "_sync_revision": old.get("_sync_revision", {"$exists": False})}, update, upsert=not old,
                )
            except DuplicateKeyError:
                continue
            if result.matched_count or result.upserted_id is not None:
                break
        else:
            raise BadRequestException("用户或成员资料已变化，请重放本批次")


async def _confirm_page(db, cfg, state):
    """仅在整页都有回执后原子推进游标，允许最后一项已撤回或进程在封口前退出。

    Args:
        db: 当前授权数据库。
        cfg: 固定的同步范围。
        state: 已读取全部回执的暂存页。
    """
    pending = state["pending"]
    if set(pending["parts"]) != set(pending["acks"]):
        raise BadRequestException("消息页仍有未确认分项")
    owner = {"_id": state["_id"], "pending.id": pending["id"], "pending.action": pending["action"],
             "pending.source": pending["source"]}
    receipt = {k: pending[k] for k in ("id", "action", "source")}
    receipt["keys"] = list(pending["parts"])
    progress = await confirmed_progress(db, cfg, state, datetime.now(timezone.utc))
    result = await db.message_sync.update_one(owner, {
        "$set": {"last_receipt": receipt, **progress},
        "$push": receipt_sample(progress["committed_at"], pending["cursor"], pending),
        "$unset": {"pending": ""}, "$inc": {"revision": 1},
    })
    if not result.matched_count and not await db.message_sync.find_one({
        "_id": state["_id"], "last_receipt.id": pending["id"], "last_receipt.action": pending["action"],
    }, {"_id": 1}):
        raise ForbiddenException("消息页已由其他行动接管")
    if any(p and p["payload"].get("record_type") == "conversation" for p in pending["parts"].values()):
        await db.message_sources.update_one(
            {"_id": "telegram:" + cfg["conversation_id"], "account_id": cfg["account_id"], "user_id": state["user_id"],
             "profile_pending": {"$exists": True}}, {"$unset": {"profile_pending": ""}},
        )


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
    if (account.auth_version != cfg["_account_version"] or not account.enabled
            or (await collector_credentials(account, "telegram")).versions != cfg.get("_credential_versions")):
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
    origin = await db.message_sources.find_one({
        "_id": "telegram:" + cfg["conversation_id"], "account_id": cfg["account_id"], "user_id": state["user_id"],
    })
    if not origin:
        raise denied
    if request.operation == "prepare":
        await capture(db, origin, pending, keys)
        activity = {}
        for entry in pending["parts"].values():
            if not entry:
                continue
            doc = entry["payload"]
            if doc.get("sender_type") in {"user", "bot"} and (uid := doc.get("sender_id")) and doc.get("publish_at"):
                activity[uid] = max(activity.get(uid, ""), doc["publish_at"])
        for key in set(keys).difference(pending["acks"]):
            part = pending["parts"][key]
            if part["kind"] != "message":
                await _merge_external(db, part, cfg, cursor=pending["cursor"], binding=source_binding(origin),
                                      active=activity.get(part["payload"]["user_id"]))
        result = await db.message_sync.update_one(owner, {"$addToSet": {"pending.prepared": {"$each": keys}}})
        if not result.matched_count:
            raise denied
        return {"prepared": len(keys)}
    if not set(keys) <= set(pending.get("prepared", [])):
        raise denied
    await capture(db, origin, pending, keys, commit=True)
    saved = await db.message_sync.find_one_and_update(
        owner, {"$addToSet": {"pending.acks": {"$each": keys}}}, return_document=ReturnDocument.AFTER,
    )
    if not saved:
        raise denied
    remaining = len(pending["parts"]) - len(saved["pending"]["acks"])
    if not remaining:
        await _confirm_page(db, cfg, saved)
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
        lease = await db.message_accounts.find_one_and_update(owner, {
            "$unset": {"run": "", "attempt": "", "lease_until": "", "verified": "", "scope": "", "offer": ""},
        })
        if lease and lease.get("scope") and request.data:
            scope = lease["scope"]
            reason = request.data.get("reason")
            failure = {"feedback_failed": bool(request.data.get("feedback_failed"))}
            if isinstance(reason, str) and reason in REASONS:
                failure["failure"] = {"reason": reason, "at": datetime.now(timezone.utc), "action": context.action_id}
            await db.message_sync.update_one({"_id": scope, "last_action": context.action_id}, {"$set": failure})
        return {"closed": True}
    account, binding, cfg = await check_run(context, SDKAccountRequest(site="telegram", attempt=request.attempt))
    denied = ForbiddenException("Telegram 会话身份不匹配、账号正在使用或同步范围已变化")
    if (account.status != "ACTIVE" or account.session_integrity_error
            or (await collector_credentials(account, "telegram")).versions != cfg.get("_credential_versions")):
        raise denied
    identity = {"_id": binding.account_id, **owner}
    now = datetime.now(timezone.utc)
    verify = cfg["telegram_mode"] == "verify"
    media = cfg["telegram_mode"] == "media_backfill"
    scope = None if media else _scope(cfg)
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
                {"$set": {**owner, "lease_until": now + timedelta(seconds=480), "verified": False,
                          "scope": scope, "offer": None}},
                upsert=True, return_document=ReturnDocument.AFTER,
            )
        except DuplicateKeyError:
            raise denied from None
        if verify:
            return {"revision": 0}
        try:
            if media or cfg["telegram_mode"] == "recheck":
                if not await db.message_sources.find_one({
                    "_id": "telegram:" + cfg["conversation_id"], "account_id": binding.account_id,
                    "user_id": locked["user_id"],
                }, {"_id": 1}):
                    raise BadRequestException("请使用已绑定当前会话的原采集账号")
                if media:
                    return {"media": True}
            state = await db.message_sync.find_one_and_update(
                {"_id": scope, "user_id": locked["user_id"]},
                {"$setOnInsert": {"revision": 0, "cursor": {}, "conversation_id": cfg["conversation_id"],
                                  "account_id": binding.account_id, "mode": cfg["telegram_mode"]}},
                upsert=True, return_document=ReturnDocument.AFTER,
            )
            cursor = member_start(state, now) if cfg["telegram_mode"] == "members" else state["cursor"]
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
                await suppress_pending(db, cfg["conversation_id"], pending["id"], pending["parts"])
                resumed = await db.message_sync.find_one_and_update(
                    {"_id": scope, "pending.id": pending["id"], "pending.action": pending["action"]},
                    {"$set": {"pending.action": context.action_id, "pending.source": source}},
                    return_document=ReturnDocument.AFTER,
                )
                if not resumed:
                    raise denied
                pending = resumed["pending"]
                result["pending"] = [
                    {**part, "event_key": pending["id"] + ":" + key}
                    for key, part in pending["parts"].items() if part and key not in pending["acks"]
                ]
                if not result["pending"]:
                    await _confirm_page(db, cfg, resumed)
            elif cfg["telegram_mode"] == "recheck":
                offer = await recheck_offer(cfg, state)
                if not (await db.message_accounts.update_one(identity, {"$set": {"offer": offer}})).matched_count:
                    raise denied
                result["selection"] = offer["ids"]
            if state.get("last_run") and state["last_run"] != context.component_run_id:
                await db.component_runs.update_one({"_id": state["last_run"], "action_id": state["last_action"]}, {
                    "$set": {"telegram_sync": progress_view(state, state["last_action"], now)},
                })
            observed = {"last_action": context.action_id, "last_run": context.component_run_id,
                        "started_at": now, "feedback_failed": False}
            if cfg["telegram_mode"] == "members":
                observed["member_filter"] = cfg["member_filter"]
            await db.message_sync.update_one({"_id": scope}, {"$set": observed})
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
    if verify or media or not current:
        raise denied
    revision, cursor = request.data.get("revision"), request.data.get("cursor")
    if type(revision) is not int or revision < 0:
        raise denied
    parts = _validate_page(request.data.get("parts"), cursor, cfg)
    if cfg["telegram_mode"] == "recheck":
        cursor = recheck_cursor(current.get("offer"), revision, cursor, parts)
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
        update = {"$set": {"cursor": cursor, "committed_at": now, "last_success_at": now, "failure": None,
                           "last_receipt": {"id": page, "action": context.action_id, "source": source, "keys": []}},
                  "$push": receipt_sample(now, cursor), "$inc": {"revision": 1}}
    result = await db.message_sync.update_one(
        {"_id": scope, "revision": revision, "pending": {"$exists": False}}, update,
    )
    if not result.matched_count:
        pending = await db.message_sync.find_one({"_id": scope, "pending.id": page, "pending.action": context.action_id})
        if not pending or pending["pending"]["parts"] != parts:
            raise denied
    suppressed = await suppress_pending(db, cfg["conversation_id"], page, parts)
    if suppressed and len(suppressed) == len(parts):
        saved = await db.message_sync.find_one({"_id": scope, "pending.id": page, "pending.action": context.action_id})
        if saved:
            await _confirm_page(db, cfg, saved)
    return {"page": page, "expected": len(parts) - len(suppressed), "suppressed": suppressed}
