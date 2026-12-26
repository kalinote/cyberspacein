"""在专用无外网验收环境显式运行，按合成编号清理临时样本，严禁连接部署库。"""

import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from elasticsearch import AsyncElasticsearch
from motor.motor_asyncio import AsyncIOMotorClient

from app.api.v1.endpoints import annotation, message as message_api
from app.core.exceptions import BadRequestException, ForbiddenException, NotFoundException
from app.core.safe_mode import safe_mode
from app.db import elasticsearch, mongodb
from app.schemas.evidence import EvidenceEntityRef
from app.schemas.overview import OverviewTimeUnitEnum
from app.schemas.search import EntitySearchRequestSchema
from app.service import evidence, message, message_history, message_moderation, overview
from app.service.auth import service as auth
from app.service.files.telegram_links import media_version
from app.service.message_window import close_window


@pytest.fixture
async def lab(monkeypatch):
    """为每个场景分配随机测试库及合成会话，保留百万规模背景索引与原三类。"""
    token = os.environ["CSI_TEST_MESSAGE_CLUSTER"]
    client = AsyncIOMotorClient("mongodb://127.0.0.1:27017", serverSelectionTimeoutMS=3000)
    es = AsyncElasticsearch("http://127.0.0.1:9200", request_timeout=20)
    try:
        assert token and token == (await es.info())["cluster_uuid"]
        assert await es.indices.exists(index="tg56_test_only")
        assert await client.test_tg56_scale.tg56_test_only.find_one({"_id": token})
        assert set(await es.indices.get_alias(name="message")) == {"message_v1"}
        db = client["test_tg56_case_" + uuid4().hex]
        monkeypatch.setattr(mongodb, "mongodb_db", db)
        monkeypatch.setattr(elasticsearch, "es_client", es)
        cid = str(-1000000000000 - secrets.randbelow(99999999999))
        origin = {"_id": "telegram:" + cid, "user_id": "10", "account_id": "synthetic"}
        await db.message_sources.insert_one(origin)
        await db.action_accounts.insert_one({
            "_id": "synthetic", "is_deleted": False, "owner_id": "owner",
            "grants": [{"user_id": "reader", "target": "telegram", "operation": "use_credentials"}],
        })
        permissions = AsyncMock(return_value=[message.READ])
        monkeypatch.setattr(auth, "get_user_permissions", permissions)
        monkeypatch.setenv("MESSAGE_HISTORY_DAYS", "0")
        monkeypatch.setenv("MESSAGE_HISTORY_CHATS", "")
        message_history.retention.cache_clear()
        now = datetime.now(timezone.utc) - timedelta(minutes=2)
        rows = []
        for i in range(6):
            key = f"telegram:{cid}:{i}" if i else f"telegram:conversation:{cid}"
            title = "隔离频道"
            text = f"甲👨‍👩‍👧‍👦好 test{i}" if i else "说明"
            row = dict(platform="Telegram", spider_name="telegram", entity_type="message", data_version=1,
                       uuid=hashlib.md5(("message:" + key).encode()).hexdigest(), source_id=key,
                       conversation_id=cid, conversation_name=title, conversation_type="channel",
                       record_type="message" if i else "conversation", clean_content=text, crawled_at=now.isoformat(),
                       content_clock=int(now.timestamp() * 1_000_000), content_hash=hashlib.sha256(text.encode()).hexdigest(),
                       highlight=i == 2, nsfw=False)
            if i:
                row.update(sequence=i, message_id=str(i), message_type="text", publish_at=now.isoformat(),
                           sender_type="user", sender_id="12", sender_name="合成发送者")
            if not i:
                row.update(visibility="public", pinned_message_ids=[f"telegram:{cid}:2", f"telegram:{cid}:3"])
            if i == 2:
                row.update(message_type="file", media_resources=[
                    {"type": "file", "role": "attachment", "file_name": "proofabc.pdf", "size": 33, "media_id": "12"}
                ])
            if i == 3:
                row["nsfw"] = True
            if i == 4:
                row.pop("nsfw")
            rows.append(row)
        assert not (await es.count(index="message", query={"term": {"conversation_id": cid}}))["count"]
        try:
            for row in rows:
                await es.create(index="message", id=row["uuid"], document=row)
            await es.indices.refresh(index="message")
            yield SimpleNamespace(es=es, db=db, origin=origin, cid=cid, rows=rows, now=now, permissions=permissions,
                                  admin=SimpleNamespace(is_system=True, id="system"),
                                  reader=SimpleNamespace(is_system=False, id="reader"))
        finally:
            message_history.retention.cache_clear()
            async for state in db.message_windows.find({}):
                await close_window(es, SimpleNamespace(id=state["user"]), state["_id"])
            await es.delete_by_query(index="message", query={"term": {"conversation_id": cid}}, refresh=True)
            await client.drop_database(db.name)
    finally:
        await es.close()
        client.close()


async def test_statistics_and_capabilities(lab):
    """旧三类、授权、无授权、仅消息、媒体及安全模式分别计算实际可见数。"""
    es = lab.es
    assert await message.visible_chats(lab.admin) == [lab.cid]
    hidden = SimpleNamespace(id="other", is_system=False)
    assert await message.visible_chats(hidden) == []
    ids = await message.visible_chats(lab.reader)
    assert ids == [lab.cid]
    raw = await overview.fetch_summary_status(es)
    full = await overview.fetch_summary_status(es, ids)
    assert full.total_doc_count - raw.total_doc_count == full.message_count == 5
    assert full.channel_count == 1 and full.group_count == 0
    stats = await overview.fetch_platform_status(es, ids)
    assert stats.total_doc_count == full.total_doc_count
    time = await overview.fetch_time_field_stats(es, "last_edit_at", OverviewTimeUnitEnum.day, 2, "Telegram", ids)
    assert time.total == 5
    latest = await overview.fetch_latest_intelligence(es, 10, ids)
    assert [item.conversation_id for item in latest.items if item.entity_type == "message"] == [lab.cid] * 5
    mixed = EntitySearchRequestSchema(entity_type=["article", "forum", "post", "message"], page_size=20,
                                     sort_by="time", snapshot="start")
    page = await message.search_with_messages(es, mixed, lab.reader)
    assert {item.entity_type for item in page.items} == {"article", "forum", "post", "message"}
    assert sum(item.entity_type == "message" for item in page.items) == 6
    public = EntitySearchRequestSchema(entity_type=["message"], conversation_visibility="public")
    assert (await message.search_with_messages(es, public, lab.reader)).total == 6
    assert (await message.search_with_messages(es, public, hidden)).total == 0
    public.conversation_visibility = "private"
    assert (await message.search_with_messages(es, public, lab.reader)).total == 0
    pins = dict(cid=lab.cid, pinned=True, limit=50, keyword="", message_type="", sender="", user=lab.admin, snapshot=None)
    assert [row["sequence"] for row in (await message_api.messages(**pins)).data["items"]] == [2, 3]
    query = EntitySearchRequestSchema(entity_type=["message"], keywords="proofabc")
    assert (await message.search_with_messages(es, query, lab.reader)).total == 0
    lab.permissions.return_value = [message.READ, message.MEDIA]
    assert (await message.search_with_messages(es, query, lab.reader)).total == 1
    assert (await message.search_with_messages(es, query, hidden)).total == 0
    token = safe_mode.set(True)
    try:
        assert (await overview.message_counts(es, ids))["messages"] == 3
        assert [row["sequence"] for row in (await message_api.messages(**pins)).data["items"]] == [2]
        assert len((await message.stream(lab.reader, lab.cid))["items"]) == 3
    finally:
        safe_mode.reset(token)
    lab.permissions.return_value = []
    with pytest.raises(ForbiddenException):
        await message.visible_chats(lab.reader)


async def test_snapshot_order_scope_and_replay(lab):
    """同秒插入、改文和撤权不放大快照，检索与上下文游标不通用。"""
    es, user, cid = lab.es, lab.reader, lab.cid
    search = EntitySearchRequestSchema(entity_type=["message"], message_records=["message"], page_size=2,
                                       snapshot="start", sort_by="time")
    result = await message.search_with_messages(es, search, user)
    keys = [hit.uuid for hit in result.items]
    page = await message.stream(user, cid, limit=2, snapshot="start")
    handle = page["snapshot"]
    assert [item["sequence"] for item in page["items"]] == [4, 5]
    with pytest.raises(BadRequestException):
        await message.stream(lab.admin, cid, limit=2, snapshot=handle)
    with pytest.raises(BadRequestException):
        await message.stream(user, cid, keyword="test2", snapshot=handle)
    with pytest.raises(BadRequestException):
        await message.stream(user, cid, snapshot=result.snapshot)
    extra = dict(lab.rows[1], sequence=6, source_id=f"telegram:{cid}:6", message_id="6", uuid=uuid4().hex)
    await es.create(index="message", id=extra["uuid"], document=extra)
    await es.update(index="message", id=lab.rows[2]["uuid"], doc={"clean_content": "已改正文"}, refresh=True)
    for index in (2, 3):
        search.page = index
        search.snapshot = result.snapshot
        result = await message.search_with_messages(es, search, user)
        keys.extend(hit.uuid for hit in result.items)
    assert len(keys) == len(set(keys)) == 5 and extra["uuid"] not in keys
    second = await message.stream(user, cid, before=page["items"][0]["uuid"], limit=2, snapshot=handle)
    assert [item["sequence"] for item in second["items"]] == [2, 3]
    assert second["items"][0]["clean_content"] == "已改正文"
    newer = await message.stream(user, cid, after=second["items"][-1]["uuid"], limit=2, snapshot=handle)
    assert [item["sequence"] for item in newer["items"]] == [4, 5]
    await lab.db.message_windows.update_one({"_id": handle}, {"$set": {"expires_at": lab.now}})
    with pytest.raises(BadRequestException, match="过期"):
        await message.stream(user, cid, snapshot=handle)
    relocated = await message.stream(user, cid, anchor=lab.rows[2]["uuid"], snapshot="start")
    assert relocated["anchor_uuid"] == lab.rows[2]["uuid"]
    await lab.db.action_accounts.update_one({"_id": "synthetic"}, {"$inc": {"auth_version": 1}})
    with pytest.raises(BadRequestException, match="可见范围"):
        await message.stream(user, cid, snapshot=relocated["snapshot"])
    await lab.db.action_accounts.update_one({"_id": "synthetic"}, {"$set": {"grants": []}})
    with pytest.raises(NotFoundException):
        await message.stream(user, cid, snapshot=relocated["snapshot"])
    with pytest.raises(BadRequestException):
        await message.search_with_messages(es, search, user)
    for token in (handle, relocated["snapshot"], result.snapshot):
        await close_window(es, user, token)
    assert not await lab.db.message_windows.count_documents({})


async def test_history_annotations_and_withdrawal(lab, monkeypatch):
    """准备、回执、重试、仅统计、附件替换、到期和明确撤回均使用真实 MongoDB 与 ES。"""
    db, es, admin, current = lab.db, lab.es, lab.admin, lab.rows[2]
    uid = current["uuid"]
    assert (await message_history.history_page(admin, uid, 1))["enabled"] is False
    assert "message_history" not in await db.list_collection_names()
    monkeypatch.setenv("MESSAGE_HISTORY_DAYS", "7")
    monkeypatch.setenv("MESSAGE_HISTORY_CHATS", lab.cid)
    message_history.retention.cache_clear()
    await message_history.ensure_history(db)
    assert (await db.message_history.index_information())["expires_at_1"]["expireAfterSeconds"] == 0
    version = message.content_version(current)
    ref = {"uuid": uid, "entity_type": "message"}
    graph = {"nodes": [{"entity": ref}]}
    await evidence.check_message_refs(graph, lab.reader, bind=True)
    assert ref["content_version"] == version
    note = SimpleNamespace(meta={"message_uuid": uid}, target=SimpleNamespace(
        text_offset=SimpleNamespace(start=1, end=12, text="👨‍👩‍👧‍👦")))
    attachment = SimpleNamespace(meta={"message_uuid": uid, "attachment": True, "attachment_slot": 0,
                                       "media_version": media_version(current)},
                                 target=SimpleNamespace(text_offset=SimpleNamespace(text="文件")))
    await annotation._visible_notes(admin, lab.rows[0]["uuid"], [note, attachment], creating=True)
    assert note.meta["content_version"] == version
    unbound = SimpleNamespace(meta={"message_uuid": uid, "attachment": True},
                              target=SimpleNamespace(text_offset=SimpleNamespace(text="原附件")))
    with pytest.raises(NotFoundException):
        await annotation._visible_notes(admin, lab.rows[0]["uuid"], [unbound], creating=True)
    await annotation._visible_notes(admin, lab.rows[0]["uuid"], [unbound], listing=True)
    assert unbound.meta["attachment_stale"] and not unbound.target.text_offset.text

    async def replace(change, minute, expected):
        """模拟已收页后先暂存、提交前断线，再以原实质变更的相同摘要恢复。"""
        stamp = lab.now + timedelta(seconds=minute)
        new = dict(current, edit_at=stamp.isoformat(), content_clock=int(stamp.timestamp() * 1_000_000), **change)
        part = {"kind": "message", "payload": new}
        pending = {"id": "old", "acks": [], "parts": {"k": part}}
        await message_history.capture(db, lab.origin, pending, ["k"])
        before = await db.message_history.count_documents({"confirmed": True})
        await message_history.capture(db, lab.origin, pending, ["k"], commit=True)
        assert await db.message_history.count_documents({"confirmed": True}) == before
        await es.index(index="message", id=uid, document=new, refresh=True)
        pending["id"] = "replay"
        await message_history.capture(db, lab.origin, pending, ["k"])
        for _ in range(2):
            await message_history.capture(db, lab.origin, pending, ["k"], commit=True)
        assert await db.message_history.count_documents({"confirmed": True}) == expected
        current.update(new)

    await replace({"clean_content": "编辑后", "content_hash": "a" * 64}, 1, 1)
    await replace({"view_count": 10}, 2, 1)
    await replace({"content_hash": "b" * 64, "media_resources": [
        {"type": "file", "role": "attachment", "media_id": "99", "file_name": "第二版.pdf"}
    ]}, 3, 2)
    assert await db.message_history.count_documents({}) == 2
    history = await message_history.history_page(admin, uid, 1)
    assert [row["clean_content"] for row in history["items"]][0] == "编辑后"
    assert "media_id" not in str(history) and "proofabc.pdf" in str(history)
    assert "media_resources" not in str(await message_history.history_page(lab.reader, uid, 1))
    await annotation._visible_notes(admin, lab.rows[0]["uuid"], [note, attachment], listing=True)
    assert note.meta["content_stale"] and attachment.meta["attachment_stale"] and not note.target.text_offset.text
    resolved = await evidence.read_entity(EvidenceEntityRef(**ref), lab.reader)
    assert resolved["version_status"] == "changed" and "编辑后" not in str(resolved)
    with pytest.raises(BadRequestException):
        await evidence.check_message_refs(graph, lab.reader, bind=True)
    await db.message_history.update_one({"content_version": version}, {"$set": {"expires_at": lab.now}})
    assert len((await message_history.history_page(admin, uid, 1))["items"]) == 1
    await db.message_sync.insert_one({"conversation_id": lab.cid, "pending": {
        "id": "replay", "acks": [], "parts": {"k": {"kind": "message", "payload": current}},
    }})
    await db.annotations.insert_one({"entity_type": "message", "meta": {"message_uuid": uid},
                                     "target": {"text_offset": {"text": "编辑后"}}})
    snapshot = (await message.stream(admin, lab.cid, snapshot="start", limit=2))["snapshot"]
    choice = message_moderation.MessageDecision(action="withdraw", message_id="2", version=current["edit_at"])
    await message_moderation.decide(admin, uid, choice)
    assert not await db.message_history.count_documents({})
    assert (await db.message_sync.find_one())["pending"]["parts"]["k"] is None
    assert not (await db.annotations.find_one())["target"]["text_offset"]["text"]
    assert "clean_content" not in (await es.get(index="message", id=uid))["_source"]
    with pytest.raises(BadRequestException, match="过期"):
        await message.stream(admin, lab.cid, snapshot=snapshot, limit=2)
    with pytest.raises(NotFoundException):
        await message_history.history_page(admin, uid, 1)
    with pytest.raises(ForbiddenException):
        await evidence.check_message_refs(graph, lab.reader)
