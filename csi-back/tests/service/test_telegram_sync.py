"""隔离验证 Telegram 会话来源、轮次、复查和撤回边界。"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.exceptions import BadRequestException, ForbiddenException, NotFoundException
from app.service import message_people
from app.service.action import message_progress as progress, messaging
from app.service.action.telegram import TelegramOptions
from app.service.files.telegram_links import source_binding
from app.service.message_moderation import suppress_pending
from app.service.message_people import roster_page, user_snapshot
from test_file_catalog import db as db

STAMP = datetime(2026, 1, 1, tzinfo=timezone.utc)


def observation(cid, uid, stamp, role=None, **fields):
    """为用户与成员构建单项合成证据。"""
    if role:
        kind, source = "membership", f"telegram:membership:{cid}:{uid}"
        fields = {"role": role, "status": "active", **fields, "conversation_id": cid}
    else:
        kind, source = "user", "telegram:user:" + uid
        fields.update(entity_type="user", spider_name="telegram")
    return {"kind": kind, "payload": {"user_id": uid, "crawled_at": stamp.isoformat(), "platform": "Telegram",
                                     "source_id": source, **fields}}


async def test_sparse_profiles_across_chats(db, monkeypatch):
    """同一用户只有一个全局档案，两个群各自保留可见证据和角色。"""
    monkeypatch.setattr(message_people, "find_rows", AsyncMock(return_value=[]))
    for n, cid in enumerate(("-7", "-8")):
        cfg = {"conversation_id": cid, "telegram_mode": "members", "member_filter": "all"}
        source = {"_id": "telegram:" + cid, "account_id": "one", "user_id": "88"}
        await db.message_sources.insert_one(source)
        binding = source_binding(source)
        stamp = STAMP + timedelta(hours=n)
        await messaging._merge_external(db, observation(cid, "12", stamp, ("admin", "member")[n]), cfg,
                                        cursor={"scan": "round"})
        await messaging._merge_external(db, observation(cid, "12", stamp, display_name=("甲", "小甲")[n],
            avatar={"media_id": str(n+1)}, username="test"), cfg, binding=binding)
    await messaging._merge_external(db, observation("-8", "12", STAMP, avatar={"media_id": "0"}), cfg, binding=binding)
    await messaging._merge_external(db, observation("-8", "12", stamp + timedelta(minutes=1), verified=True),
                                    {**cfg, "telegram_mode": "refresh"}, binding=binding)
    assert await db.external_users.count_documents({}) == 1 and await db.conversation_members.count_documents({}) == 2
    user = await db.external_users.find_one({})
    assert user["display_name"] == "小甲" and user["avatar"]["media_id"] == "2" and user["verified"]
    assert user["first_seen_at"] == STAMP.isoformat() and "last_active_at" not in user
    first = await user_snapshot(db, "-7", "12")
    second = await user_snapshot(db, "-8", "12")
    assert (first["role"], second["role"], first["display_name"], second["display_name"]) == ("admin", "member", "甲", "小甲")
    assert "verified" not in first and second["verified"]
    with pytest.raises(NotFoundException):
        await user_snapshot(db, "-9", "12")
    with pytest.raises(ForbiddenException):
        await messaging._merge_external(db, observation("-8", "12", stamp, display_name="错源"), cfg, binding="wrong")
    later = stamp + timedelta(days=1)
    await messaging._merge_external(db, observation("-8", "12", later, "member", status="left", left_at=later.isoformat()), cfg)
    assert (await user_snapshot(db, "-8", "12"))["status"] == "left"
    await messaging._merge_external(db, observation("-8", "12", later + timedelta(days=1), "admin"), cfg)
    after = await user_snapshot(db, "-8", "12")
    assert after["role"] == "admin" and after["status"] == "active" and after["left_at"] is None


async def test_membership_pages_and_restrictions(db):
    """重叠页按轮去重，管理员名单独立，权限变化不清空可见结果。"""
    cid = "-7"
    await db.message_sources.insert_one({"_id": "telegram:" + cid, "user_id": "10", "account_id": "account"})
    for scope, stamp, ids, offset in (("all", "r1", ["1", "2"], 2), ("all", "r1", ["2", "3"], 0),
                                     ("admins", "r2", ["2"], 0)):
        cfg = {"conversation_id": cid, "account_id": "account", "member_filter": scope, "telegram_mode": "members"}
        cursor = {"scan": stamp, "coverage": "running" if offset else "partial", "offset": offset}
        parts = {uid: observation(cid, uid, STAMP, "admin" if uid == "2" else "member") for uid in ids}
        for part in parts.values():
            await messaging._merge_external(db, part, cfg, cursor=cursor)
        state = {"pending": {"parts": parts, "cursor": cursor}}
        result = await progress.confirmed_progress(db, cfg, state, STAMP)
        await db.message_sync.update_one({"_id": messaging._scope(cfg)}, {"$set": {
            **result, "conversation_id": cid, "account_id": "account", "user_id": "10",
            "mode": "members", "member_filter": scope,
        }}, upsert=True)
        if offset:
            assert result["member_scan"]["unique"] == 2
            assert progress.member_start(result, STAMP + timedelta(hours=1))["offset"] == 2
            assert not progress.member_start(result, STAMP + timedelta(hours=7))
    ordinary = await roster_page(db, cid, 1, "", "", "all", "current")
    assert ordinary["unique"] == ordinary["total"] == len(ordinary["items"]) == 3
    admin = await roster_page(db, cid, 1, "admin", "2", "admins", "current")
    assert admin["unique"] == len(admin["items"]) == 1 and admin["scan"] == "r2"
    await db.message_sync.update_one({"member_filter": "all"}, {"$set": {"failure": {"at": STAMP, "reason": "hidden"}}})
    limited = await roster_page(db, cid, 1, "", "", "all", "history")
    assert limited["coverage"] == "restricted" and limited["completed_unique"] == limited["unique"] == 3
    assert limited["scans"]["admins"]["coverage"] == "partial"
    empty = await roster_page(db, "-8", 1, "", "", "all", "history")
    assert empty["total"] is None and empty["unique"] is None


@pytest.mark.parametrize("scope", [
    {"recheck_recent": 0}, {"recheck_recent": 3, "recheck_ids": ["1"]},
    {"recheck_ids": ["-1"]}, {"recheck_ids": ["01"]}, {"recheck_ids": ["2147483648"]},
    {"start_time": 2000, "end_time": 2000}, {"start_time": 2000}, {"all_history": True}, {},
])
def test_recheck_invalid_scopes(scope):
    """旧消息复查不接受缺省全量、冲突窗口或非法编号。"""
    with pytest.raises(ValueError):
        TelegramOptions(telegram_mode="recheck", conversation_id="-7", **scope)


async def test_recheck_pages_keep_unavailable_messages(db, monkeypatch):
    """复查只消费已存的授权消息，故障与越界均不推进，未返回的消息仍然保留。"""
    cfg = TelegramOptions(telegram_mode="recheck", conversation_id="-7", recheck_recent=3, max_messages=2).model_dump()
    cfg["account_id"] = "account"
    scope = messaging._scope(cfg)
    assert scope == messaging._scope({**cfg, "max_messages": 1})
    assert len({scope, messaging._scope({**cfg, "conversation_id": "-8"}),
                messaging._scope({**cfg, "recheck_recent": 2}),
                messaging._scope({**cfg, "telegram_mode": "incremental"})}) == 4
    rows = [{"_source": {"message_id": str(n), "sequence": n, "source_id": f"telegram:-7:{n}"}}
            for n in (9, 7, 6, 3)]
    search = AsyncMock(return_value={"hits": {"hits": rows[:3]}})
    monkeypatch.setattr(progress, "get_es", lambda: SimpleNamespace(search=search))
    state = {"revision": 0, "cursor": {}}
    first = await progress.recheck_offer(cfg, state)
    assert first["ids"] == [9, 7] and not first["last"]
    doc = {"1": {"payload": {"sequence": 7, "record_type": "message"}}}
    for revision, checked in ((0, 1), (0, 3), (0, True), (1, 2)):
        with pytest.raises(BadRequestException):
            progress.recheck_cursor(first, revision, {"checked": checked}, doc)
    cursor = progress.recheck_cursor(first, 0, {"checked": 2}, doc)
    assert (cursor["gaps"], cursor["before"], cursor["done"]) == (1, 7, False)
    search.return_value = {"hits": {"hits": rows[2:]}}
    second = await progress.recheck_offer(cfg, {"revision": 1, "cursor": cursor})
    assert second["ids"] == [6] and second["last"]
    filters = search.call_args.kwargs["query"]["bool"]
    assert {"range": {"sequence": {"lt": 7}}} in filters["filter"] and {"term": {"deleted": True}} in filters["must_not"]
    cursor = progress.recheck_cursor(second, 1, {"checked": 1}, {})
    assert cursor["gaps"] == 2 and cursor["checked"] == 3 and cursor["done"]
    for failed in ({"timed_out": True}, {"_shards": {"failed": 1}}, {"hits": {"hits": rows[::-1]}}):
        search.return_value = failed
        with pytest.raises(BadRequestException):
            await progress.recheck_offer(cfg, {"revision": 2, "cursor": cursor})
    assert await db.message_withdrawals.count_documents({}) == 0


async def test_bounded_receipt_samples(db):
    """重复封口只统计一次，跨轮限长，不保存账号、游标、用户或暂存正文。"""
    cfg = {"telegram_mode": "incremental"}
    for i in range(32):
        pending = {"id": str(i), "action": "run-" + str(i), "source": "test", "received_at": STAMP,
                   "parts": {"a": {"payload": {"record_type": "message", "clean_content": "正文",
                                               "publish_at": STAMP.isoformat()}}, "b": None},
                   "acks": ["a", "b"], "cursor": {"low": i + 1}}
        await db.message_sync.update_one({"_id": "scope"}, {"$set": {"pending": pending}}, upsert=True)
        state = await db.message_sync.find_one({"_id": "scope"})
        for _ in range(2):
            await messaging._confirm_page(db, cfg, state)
    result = await db.message_sync.find_one({"_id": "scope"})
    samples = result["receipt_samples"]
    assert result["revision"] == 32 and len(samples) == 30
    assert all(row["items"] == 2 and row["suppressed"] == row["messages"] == 1 for row in samples)
    assert "正文" not in str(samples) and "run-" not in str(samples) and "low" not in str(samples)
    await db.message_sync.update_one({"_id": "scope"}, {"$push": progress.receipt_sample(STAMP, {"gaps": 2})})
    last = (await db.message_sync.find_one({"_id": "scope"}))["receipt_samples"][-1]
    assert last["gaps"] == 2 and last["items"] == last["wait"] == 0


async def test_pending_receipts_and_withdrawal(db):
    """仅撤回匹配会话的指定暂存正文，幂等确认，长时间未确认分项可定位。"""
    state = {"_id": "state", "mode": "incremental", "conversation_id": "-7", "cursor": {"low": 106},
             "pending": {"id": "page", "action": "action", "received_at": STAMP,
                         "parts": {k: {"payload": {"uuid": k, "record_type": "message", "text": "正文"},
                                       "kind": "message"} for k in ("a", "b")}, "acks": []}}
    await db.message_sync.insert_one(state)
    await db.message_withdrawals.insert_many([{"_id": "a", "conversation_id": "-7"}, {"_id": "b", "conversation_id": "-8"}])
    for _ in range(2):
        assert await suppress_pending(db, "-7", "page", state["pending"]["parts"]) == ["a"]
    pending = await db.message_sync.find_one({})
    assert pending["pending"]["parts"]["a"] is None and pending["pending"]["acks"] == ["a"]
    assert pending["pending"]["parts"]["b"]
    view = progress.progress_view(pending, "action", STAMP + timedelta(minutes=13))
    assert view["reason"] == "overdue" and view["age"] == 780
    assert (view["received"], view["persisted"], view["pending"], view["bounds"]) == (2, 1, 1, {"low": 106})
    assert view["same_action"] and "正文" not in str(view) and view["last_success_at"] is None
