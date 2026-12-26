"""Telegram 的确认边界、名单轮次和复查窗口。所有计数均以持久回执为准。"""

from datetime import timedelta, timezone

from app.core.exceptions import BadRequestException
from app.db.elasticsearch import get_es

REASONS = {
    "restricted", "hidden", "repeated", "permission", "network", "proxy", "limited", "rpc", "identity",
    "expired", "banned", "captcha", "risk", "denied", "interrupted", "feedback", "unresolved", "incomplete",
}


async def recheck_offer(cfg, state):
    """用排他序号分页，范围缩小到当前会话已入库且未撤回的消息。

    Args:
        cfg: 当前冻结的复查范围和独立预算。
        state: 仅该范围的上次提交状态。
    """
    prev = state["cursor"]
    start = not prev or prev.get("done", False)
    cid = cfg["conversation_id"]
    complete = 0 if start else prev["checked"]
    budget = min(cfg["max_messages"], (cfg.get("recheck_recent") or 2**63) - complete)
    filters = [{"term": {k: v}} for k, v in (
        ("spider_name", "telegram"), ("record_type", "message"), ("conversation_id", cid),
    )]
    if cfg.get("recheck_ids"):
        filters.append({"terms": {"message_id": cfg["recheck_ids"]}})
    if cfg.get("start_time") is not None:
        filters.append({"range": {"publish_at": {"gte": cfg["start_time"], "lt": cfg["end_time"], "format": "epoch_second"}}})
    if not start:
        filters.append({"range": {"sequence": {"lt": prev["before"]}}})
    query = {"bool": {"filter": filters, "must_not": [{"term": {"deleted": True}}, {"term": {"status": "deleted"}}]}}
    response = await get_es().search(
        index="message", query=query, size=budget + 1, sort=[{"sequence": "desc"}], allow_partial_search_results=False,
        source=["source_id", "sequence", "message_id"],
    )
    if response.get("timed_out") or response.get("_shards", {}).get("failed"):
        raise BadRequestException("复查窗口查询未完整返回，保留原进度")
    ids = []
    for hit in response["hits"]["hits"]:
        row = hit["_source"]
        mid = row.get("sequence")
        if (type(mid) is not int or not 0 < mid <= 2147483647 or row.get("message_id") != str(mid)
                or row.get("source_id") != f"telegram:{cid}:{mid}" or ids and mid >= ids[-1]):
            raise BadRequestException("已入库的消息编号或顺序异常")
        ids.append(mid)
    return {
        "ids": ids[:budget], "revision": state["revision"], "round": state["revision"] + 1 if start else prev["round"],
        "checked": complete, "gaps": 0 if start else prev["gaps"],
        "high": (ids[0] if ids else 0) if start else prev["high"],
        "last": len(ids) <= budget or complete + budget == cfg.get("recheck_recent"),
    }


def recheck_cursor(offer, revision, cursor, parts):
    """只提交连续核对的已分配前缀，平台未返回单列为缺口，禁止推断删除。

    Args:
        offer: 建立会话租约时记录的目标。
        revision: 提交前版本号。
        cursor: 采集器实际尝试的条数。
        parts: 已核对业务键的消息页。
    """
    count = cursor.get("checked")
    if (not offer or offer["revision"] != revision or set(cursor) != {"checked"} or type(count) is not int
            or not int(bool(offer["ids"])) <= count <= len(offer["ids"])):
        raise BadRequestException("复查窗口已变化或本轮没有进展")
    ids = offer["ids"][:count]
    found = {p["payload"]["sequence"] for p in parts.values() if p["payload"].get("record_type") == "message"}
    if not found.issubset(ids):
        raise BadRequestException("复查返回了未授权的消息")
    return {
        "round": offer["round"], "high": offer["high"], "before": ids[-1] if ids else 0,
        "checked": offer["checked"] + count, "gaps": offer["gaps"] + count - len(found),
        "done": offer["last"] and count == len(offer["ids"]),
    }


def member_start(state, now):
    """中断后短期内续读。长时间未确认、受限和无进展的页重新起轮。"""
    cursor = state["cursor"]
    when = state.get("committed_at")
    if (cursor.get("offset") and when and when.replace(tzinfo=timezone.utc) + timedelta(hours=6) > now
            and (state.get("failure") or {}).get("reason") not in {"permission", "restricted", "hidden", "repeated"}):
        return cursor
    return {}


def receipt_sample(now, cursor, pending=None):
    """只在原子推进游标时追加统计，重复回执、过期执行器和失败写入都不计入。

    Args:
        now: 本页确认时间。
        cursor: 已验证的本页游标。
        pending: 当前待确认页，空页不包含暂存记录。
    """
    pending = pending or {}
    parts = pending.get("parts", {})
    start = pending.get("received_at") or now
    sample = {
        "at": now, "wait": max(0, int((now - start.replace(tzinfo=timezone.utc)).total_seconds())),
        "items": len(parts), "suppressed": sum(not part for part in parts.values()),
        "messages": sum(1 for part in parts.values() if part and part["payload"].get("record_type") == "message"),
        "gaps": cursor.get("gaps", 0), "restricted": cursor.get("coverage") in {"restricted", "failed"},
    }
    return {"receipt_samples": {"$each": [sample], "$slice": -30}}


async def confirmed_progress(db, cfg, state, now):
    """合并最后的成功统计，名单缺席不影响已观察关系。

    Args:
        db: 当前数据库。
        cfg: 已核实的冻结范围。
        state: 全部分项确认完成的同步页。
        now: 本轮确认时刻。
    """
    pending = state["pending"]
    cursor = pending["cursor"]
    docs = [v["payload"] for v in pending["parts"].values() if v]
    update = {"cursor": cursor, "committed_at": now}
    if cfg["telegram_mode"] == "members":
        scope = cfg["member_filter"]
        if cursor.get("coverage") in {"restricted", "failed"}:
            update["failure"] = {"at": now, "reason": cursor.get("reason") or "restricted"}
            return update
        count = await db.conversation_members.count_documents({
            "platform": "Telegram", "conversation_id": cfg["conversation_id"], "status": "active",
            f"scans.{scope}": cursor["scan"],
        })
        summary = {"unique": count, "scan": cursor["scan"], "coverage": cursor["coverage"], "at": now}
        update["member_scan"] = summary
        if not cursor["offset"]:
            update["completed_scan"] = summary
    if cfg["telegram_mode"] in {"history", "incremental", "recheck"}:
        messages = [doc for doc in docs if doc.get("record_type") == "message"]
        if messages:
            oldest = min(d["publish_at"] for d in messages)
            update["earliest"] = min(oldest, state.get("earliest", oldest))
    return {**update, "last_success_at": now, "failure": None}


def progress_view(state, action_id, now):
    """只展示确认计数和边界，不返回暂存消息、账号、原始事件或用户资料。

    Args:
        state: 对应执行范围的最新状态。
        action_id: 当前查看的行动。
        now: 用于计算回执等待时长的 UTC 时间。
    """
    pending = state.get("pending") or {}
    receipt = state.get("last_receipt") or {}
    cursor = state.get("cursor") or {}
    count = state.get("received", len(pending.get("parts", {})))
    saved = state.get("saved", len(pending.get("acks", [])))
    age = int((now - pending["received_at"].replace(tzinfo=timezone.utc)).total_seconds()) if count else 0
    current = pending if count else receipt
    failure = state.get("failure") or {}
    reason = failure.get("reason", "")
    if count:
        reason = "overdue" if age >= 600 else "pending"
    elif not reason and cursor.get("reason"):
        reason = cursor["reason"]
    elif not reason and cursor.get("gaps"):
        reason = "missing"
    elif not reason and (cursor.get("before") or cursor.get("offset")) and not cursor.get("done"):
        reason = "budget"
    return {
        "mode": state["mode"], "same_action": current.get("action") == action_id,
        "received": count or state.get("committed", len(receipt.get("keys", []))),
        "persisted": saved if count else state.get("committed", len(receipt.get("keys", []))), "pending": count - saved,
        "age": max(0, age), "reason": reason, "feedback_failed": bool(state.get("feedback_failed")),
        "last_success_at": state.get("last_success_at", state.get("committed_at") if not failure else None),
        "bounds": {k: cursor[k] for k in ("low", "high", "before", "offset", "done", "checked", "gaps") if k in cursor},
        "scope": state.get("member_filter"), "unique": (state.get("member_scan") or {}).get("unique"),
    }
