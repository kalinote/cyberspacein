"""按来源和名单轮次读取会话内的可见成员，不开放全局外部账号检索。"""

import re

from app.core.exceptions import BadRequestException, NotFoundException
from app.service.files.telegram_links import source_binding
from app.service.message import MISSING, find_rows, message_query

PROFILE_FIELDS = ("username", "display_name", "verified", "is_bot")
MEMBER_FIELDS = ("user_id", "role", "status", "first_seen_at", "last_seen_at", "joined_at", "left_at")


async def roster_page(db, cid, page, role, keyword, scope, period):
    """分别统计曾观察到的关系、当前活跃轮次和上次成功结果。

    Args:
        db: CSI 数据库。
        cid: 已确认可查看成员的会话。
        page: 用户编号排序的页码。
        role: 选填角色。
        keyword: 姓名、用户名或完整编号。
        scope: 普通或管理员名单。
        period: 历史关系、本轮或最后完成的一轮。
    """
    if (scope not in {"all", "admins"} or period not in {"history", "current"}
            or role not in {"", "admin", "owner", "member", "restricted"}):
        raise BadRequestException("成员筛选范围无效")
    origin = await db.message_sources.find_one({"_id": "telegram:" + cid})
    binding = source_binding(origin or {})
    base = {"platform": "Telegram", "conversation_id": cid}
    scans = {}
    if binding:
        async for state in db.message_sync.find({
            "mode": "members", "conversation_id": cid, "account_id": origin["account_id"], "user_id": origin["user_id"],
        }, {"pending": 0, "last_receipt": 0}):
            key = state.get("member_filter")
            if key not in {"all", "admins"}:
                continue
            cursor = state.get("cursor", {})
            summary = state.get("member_scan") or {}
            last = state.get("completed_scan") or {}
            failure = state.get("failure") or {}
            reason = failure.get("reason") or cursor.get("reason")
            coverage = cursor.get("coverage", "not_requested")
            if failure:
                coverage = "restricted" if reason in {"permission", "hidden", "restricted"} else "failed"
            scans[key] = {
                "coverage": coverage, "reason": reason, "observed_at": failure.get("at") or state.get("committed_at"),
                "last_success_at": summary.get("at"), "scan": summary.get("scan"),
                "unique": summary.get("unique"), "completed_at": last.get("at"), "completed_unique": last.get("unique"),
            }
    scan = scans.get(scope) or {"coverage": "not_requested", "unique": None, "observed_at": None}
    query = dict(base)
    total = await db.conversation_members.count_documents(base)
    if period == "current":
        query.update({f"scans.{scope}": scan.get("scan") or "__none__", "status": "active"})
    elif scope == "admins":
        query["scans.admins"] = {"$exists": True}
    if role:
        query["role"] = role
    # 对无证据的历史关系只返回关系自身，不用跨会话的全局档案兜底。
    pipeline = [{"$match": query}, {"$sort": {"user_id": 1}}]
    term = keyword.strip().lstrip("@")
    paging = [{"$skip": (page - 1) * 40}, {"$limit": 41}]
    if not term:
        pipeline.extend(paging)
    pipeline.extend([
        {"$lookup": {"from": "message_user_sources", "localField": "user_id", "foreignField": "user_id",
                     "pipeline": [{"$match": {**base, "binding": binding or "__none__", "status": {"$ne": "deleted"}}},
                                  {"$project": dict.fromkeys(PROFILE_FIELDS, 1)}], "as": "profile"}},
        {"$replaceWith": {"$mergeObjects": ["$$ROOT", {"$arrayElemAt": ["$profile", 0]}]}},
        {"$project": {"_id": 0, **dict.fromkeys(MEMBER_FIELDS + PROFILE_FIELDS, 1)}},
    ])
    if term:
        pattern = {"$regex": re.escape(term), "$options": "i"}
        pipeline.extend([{"$match": {"$or": [
            {"user_id": term}, {"username": pattern}, {"display_name": pattern},
        ]}}, *paging])
    rows = await db.conversation_members.aggregate(pipeline).to_list(length=41)
    return {
        "items": rows[:40], "more": len(rows) > 40,
        "total": total if total or any(s.get("unique") is not None for s in scans.values()) else None,
        "scope": scope, "scans": scans, **scan,
    }


async def user_snapshot(db, cid, uid):
    """关系取当前会话，发言时间只取本人可读消息。没有可见证据时不返回个人资料。

    Args:
        db: CSI 数据库。
        cid: 已授权会话。
        uid: Telegram 个人或机器人编号。
    """
    if not re.fullmatch("[1-9][0-9]{0,18}", uid):
        raise NotFoundException(MISSING)
    key = {"platform": "Telegram", "conversation_id": cid, "user_id": uid}
    membership = await db.conversation_members.find_one(key, dict.fromkeys(MEMBER_FIELDS, 1))
    origin = await db.message_sources.find_one({"_id": "telegram:" + cid})
    binding = source_binding(origin or {})
    profile = await db.message_user_sources.find_one({**key, "binding": binding}) if binding else None
    hits = await find_rows(message_query([cid], [
        {"terms": {"sender_type": ["user", "bot"]}}, {"term": {"sender_id": uid}},
    ]), sort=[{"publish_at": "desc"}, {"sequence": "desc"}])
    if not hits and not membership and not (profile and profile.get("evidence") == "refresh"):
        raise NotFoundException(MISSING)
    data = {k: membership[k] for k in MEMBER_FIELDS if membership and k in membership}
    data.update(user_id=uid, has_membership=bool(membership))
    if hits:
        sender = hits[0]["_source"]
        data.update(display_name=sender.get("sender_name"), username=sender.get("sender_username"),
                    is_bot=sender.get("sender_type") == "bot", last_active_at=sender.get("publish_at"))
    if profile and (membership or profile.get("evidence") == "refresh"):
        if profile.get("status") == "deleted":
            data.update(display_name=None, username=None, deleted=True)
        else:
            data.update({k: profile[k] for k in PROFILE_FIELDS if k in profile})
            data["profile_at"] = profile["last_seen_at"]
    return data
