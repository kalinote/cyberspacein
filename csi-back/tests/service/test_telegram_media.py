"""在隔离数据库和对象替身中验证 Telegram 媒体的授权、回执、恢复和重扫。"""

from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import md5, sha256
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.core.exceptions import BadRequestException, ForbiddenException
from app.schemas.action.sdk import SDKFilesRequest
from app.schemas.constants import COLLECTOR_COMPONENT_ID, LOCAL_BACKEND
from app.service.action.telegram import TELEGRAM_NODE_ID, TelegramOptions, freeze_telegram
from app.service.files import graph, reader, telegram_media as media
from app.service.files.catalog import ensure_indexes
from app.service.files.periodic import check_private
from app.service.files.policy import digest
from app.service.files.storage import object_args
from app.service.files.telegram_links import media_version, source_binding
from test_file_catalog import db as db, policy as policy, setup as setup

CID = "-1000000000456"
CONFIG = dict(telegram_mode="media_backfill", conversation_id=CID, media_ids=["5", "6", "7"],
              media_types=["image"], media_enabled=True, media_dry_run=False)
BINDING = dict(account_target="telegram", account_id="a" * 32, account_operation="use_credentials")


def test_freeze_media(policy, tmp_path, monkeypatch):
    """仅获验收的专用单节点具有文件能力，预演、旧模式和普通站点无写入权限。"""
    cfg = freeze_telegram({**BINDING, **CONFIG}, "tg", [], {}, {}, False)
    for extra in ({"media_enabled": False}, {"media_ids": []}, {"media_avatar": True}, {"media_ids": ["0"]},
                  {"media_limit": 21}, {"media_types": []}, {"media_file_mb": 51}, {"media_ids": ["2147483648"]}):
        with pytest.raises(ValueError):
            TelegramOptions.model_validate({**CONFIG, **extra})
    old = freeze_telegram({**BINDING, "telegram_mode": "verify"}, "tg", [], {}, {}, False)
    assert "media_enabled" not in old
    with pytest.raises(ValueError):
        freeze_telegram({**BINDING, **CONFIG}, "tg", [SimpleNamespace(source="tg", target="sink")], {}, {}, False)
    release = dict(component_id="collector_telegram", environment="a" * 64, version="1.0.2", sha256="b" * 64)
    component = dict(component_ids=[COLLECTOR_COMPONENT_ID], execution_backends={COLLECTOR_COMPONENT_ID: LOCAL_BACKEND},
                     collector_catalog={"telegram": {**release, "capabilities": "default"}})
    node = SimpleNamespace(definition_id=TELEGRAM_NODE_ID, instance_config=cfg, id="tg",
                           execution=SimpleNamespace(config={"component": component}))
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps({"protocol": graph.PROTOCOL, "environment": release["environment"], "components": {},
                                   "telegram_media": release["sha256"], "binding": digest(["https://file.test", "old"])}))
    policy.config.sdk_release_file = str(profile)
    policy.config.sdk_revisions, policy.config.sdk_mode = "*", "shadow"
    monkeypatch.setattr(graph, "policy", lambda: policy)
    with pytest.raises(ValueError):
        graph.freeze_files([node], [], None)
    cfg["media_dry_run"] = True
    graph.freeze_files([node], [], None)
    assert component["files"]["operations"] == ["candidates", "receipts"]
    policy.config.telegram_media, cfg["media_dry_run"] = True, False
    graph.freeze_files([node], [], None)
    run = SimpleNamespace(file_access=component["files"], local_release=None, collector_releases={"telegram": release},
                          attempt=2, component_id=COLLECTOR_COMPONENT_ID, execution_backend=LOCAL_BACKEND,
                          collector_reference_output=False)
    assert graph.file_token_options(run)["file_attempt"] == 2
    assert "commit" not in graph.capabilities(run)["operations"]
    for field in ("sha256", "environment", "component_id"):
        run.collector_releases = {"telegram": {**release, field: "c" * 64}}
        with pytest.raises(ValueError):
            graph.file_token_options(run)
    node.definition_id = "普通采集"
    with pytest.raises(ValueError):
        graph.freeze_files([node], [], None)


@pytest.fixture
async def archive(db, policy, setup, monkeypatch):
    """仅使用合成会话，模拟真实的 SDK 分批、上传与回读。"""
    es, store, scan = setup
    policy.config.create_mode, policy.config.telegram_media = "reserved", True
    await ensure_indexes(db)
    source = {"_id": "telegram:" + CID, "account_id": "test", "user_id": "55"}
    await db.message_sources.insert_one(source.copy())
    es.rows["message"] = {}
    for cid, num in [(CID, 5), (CID, 6), (CID, 7), (CID, None), ("-1000000000457", 5)]:
        key = f"telegram:{cid}:{num}" if num else "telegram:conversation:" + cid
        owner = md5(("message:" + key).encode()).hexdigest()
        resources = [{"role": "attachment" if num else "avatar", "type": "image", "media_id": "234"}]
        row = dict(uuid=owner, platform="Telegram", spider_name="telegram", source_id=key, conversation_id=cid,
                   nsfw=False, content_clock=123, record_type="message" if num else "conversation",
                   media_resources=[{"type": "link"}] if num == 6 else [] if num == 7 else resources)
        if num:
            row.update(sequence=num, message_id=str(num), content_hash="c" * 64, publish_at="2026-02-01T00:00:00Z")
        es.rows["message"][owner] = row
    await scan("references", scope="message")
    await db.message_sync.insert_one({"_id": "history", "cursor": {"high": 7}, "pending": {"id": "p"}})
    cfg = TelegramOptions.model_validate(CONFIG).model_dump(exclude_none=True)
    run = SimpleNamespace(id="r", attempt=1, action_id="a", file_access={
        "node_id": "n", "max_items": 1, "max_bytes": 8192, "operations": sorted(graph.TELEGRAM_OPS),
    })

    def service():
        """重新创建请求上下文，不沿用上一轮内存。"""
        current = media.MediaIngest(db, es, policy, run, AsyncMock(), store)
        current.cfg, current.scope = cfg, source_binding(source)
        current.batch = "telegram-batch:" + digest(current.identity)
        return current

    @asynccontextmanager
    async def storage(**kwargs):
        """保持私有存储贯穿不同执行尝试。"""
        yield store

    async def exchange(operation, *, key=None, **item):
        """使用统一文件请求外壳和真实回执逻辑。"""
        data = SDKFilesRequest(schema="csi.files.v1", attempt=run.attempt, request_id=key or uuid4().hex, items=[item])
        return (await service().execute(operation, data))["items"][0]

    async def transfer(pos, *, data=None, replay=False):
        """按一次性授权提交分段字节，留给调用方控制是否确认。"""
        handle = pos["handle"]
        await exchange("resolve", handle=handle)
        info = await exchange("resolve", handle=handle, size=len(store.raw), sha256=sha256(store.raw).hexdigest())
        if info["status"] != "allocated":
            return info

        async def stream():
            """模拟两个接收分块。"""
            yield (data or store.raw)[:5]
            yield (data or store.raw)[5:]

        request = SimpleNamespace(stream=stream, headers={
            "content-length": str(len(store.raw)), "content-type": "application/octet-stream",
            "x-media-handle": handle, "x-media-upload": info["upload_id"],
        })
        result = await media.upload(None, run.attempt, request)
        if replay:
            with pytest.raises(ForbiddenException):
                await media.upload(None, run.attempt, request)
        return result

    monkeypatch.setattr(media, "authorize", AsyncMock(return_value=run))
    monkeypatch.setattr(media.MediaIngest, "open", lambda *args: AsyncMock(return_value=service())())
    monkeypatch.setattr(media, "get_cos_client", storage)
    monkeypatch.setattr(reader, "visible_chats", AsyncMock(return_value=[CID]))
    return SimpleNamespace(es=es, store=store, scan=scan, run=run, cfg=cfg, exchange=exchange,
                           transfer=transfer, service=service, row=next(iter(es.rows["message"].values())))


async def test_backfill_recovery_and_replay(db, policy, archive):
    """区分同号跨群、链接、空附件和头像。补采、重放、重建和对账不改消息游标。"""
    a = archive
    old = deepcopy(a.es.rows)
    state = await db.message_sync.find_one({})
    a.cfg["media_dry_run"] = True
    assert len((await a.exchange("candidates"))["positions"]) == 1
    assert not await db.file_jobs.find_one({"kind": "telegram_media"})
    a.cfg["media_dry_run"] = False
    pos, = (await a.exchange("candidates"))["positions"]
    assert pos["message_id"] == "5"
    assert (await a.exchange("resolve", handle=pos["handle"], key="wrong", bucket="public"))["error"] == "invalid_item"
    with pytest.raises(BadRequestException):
        await a.exchange("resolve", handle=pos["handle"], key="wrong")
    assert (await a.transfer(pos, replay=True))["status"] == "uploaded"
    a.run.attempt += 1
    with pytest.raises(ForbiddenException):
        await a.exchange("register", handle=pos["handle"])
    next_pos, = (await a.exchange("candidates"))["positions"]
    assert (await a.exchange("resolve", handle=next_pos["handle"], key="resume"))["status"] == "archived"
    assert (await a.exchange("receipts", request_id="resume"))["results"][0]["status"] == "archived"
    for _ in range(3):
        a.run.attempt += 1
        assert (await a.exchange("candidates"))["archived"] == 1
        await a.scan("references", scope="message")
    assert a.store.puts == 1
    doc = await db.files.find_one({"policy_domain": "collected_private"})
    assert object_args(doc, policy)["Bucket"] == "private"
    assert doc["verification_status"] == "verified" and doc["sha256"] == sha256(a.store.raw).hexdigest()
    ref = await db.file_references.find_one({"file_id": doc["_id"]})
    assert ref["owner_id"] == a.row["uuid"] and ref["archive_status"] == "archived"
    await db.file_references.delete_one({"_id": ref["_id"]})
    await a.scan("references", scope="message")
    assert (await db.file_references.find_one({"_id": ref["_id"]}))["file_id"] == doc["_id"]
    await a.scan("reconcile", scope="references")
    a.run.attempt += 1
    a.cfg.update(media_ids=[], media_avatar=True)
    avatar, = (await a.exchange("candidates"))["positions"]
    assert avatar["role"] == "avatar" and avatar["message_id"] is None
    await a.transfer(avatar)
    assert (await a.exchange("register", handle=avatar["handle"]))["status"] == "archived"
    assert await db.file_references.count_documents({"file_id": {"$ne": None}}) == 2
    checked = await check_private(db, a.es, a.store, policy, write=True, max_bytes=1048576)
    assert checked["links"] == checked["verified"] == 2 and not checked["unassigned"]
    assert not await db.files.count_documents({"is_orphan": True})
    assert a.es.rows == old and await db.message_sync.find_one({}) == state


async def test_versions_and_access(db, policy, archive):
    """正文换版需重新确认，撤销媒体、来源或用途权限不得继续读取。"""
    a = archive
    pos, = (await a.exchange("candidates"))["positions"]
    await a.transfer(pos)
    assert (await a.exchange("register", handle=pos["handle"]))["status"] == "archived"
    ref = await db.file_references.find_one({"archive_status": "archived"})
    permissions = [reader.OWNER_PERMS["message"], reader.MEDIA, reader.PREVIEW, reader.DOWNLOAD]
    user = SimpleNamespace(id="reader", is_system=False)
    view = reader.Reader(db, a.es, policy, user, permissions)
    assert set(view.present(*(await view.authorized([ref]))[0])["actions"]) == {"preview", "thumbnail", "download"}
    for removed in permissions:
        restricted = reader.Reader(db, a.es, policy, user, set(permissions) - {removed})
        matches = await restricted.authorized([ref])
        if removed in permissions[:2]:
            assert not matches
        else:
            actions = restricted.present(*matches[0])["actions"]
            assert ("preview" if removed == reader.PREVIEW else "download") not in actions
    first = media_version(a.row)
    a.row["view_count"] = 42
    assert media_version(a.row) == first
    a.row["content_clock"] += 1
    assert not await view.authorized([ref])
    a.run.attempt += 1
    other, = (await a.exchange("candidates"))["positions"]
    assert (await a.transfer(other))["status"] == "archived"
    assert a.store.puts == 1
    changed = await db.file_references.find_one({"_id": ref["_id"]})
    assert await view.authorized([changed])
    await db.message_sources.update_one({}, {"$set": {"user_id": "other"}})
    assert not await view.authorized([changed])


@pytest.mark.parametrize("problem", ["changed", "digest", "corrupt", "aborted", "registered"])
async def test_incomplete_and_late(db, archive, monkeypatch, problem):
    """覆盖响应丢失、登记后进程中止、附件更换、摘要异常和失败恢复。"""
    a = archive
    pos, = (await a.exchange("candidates"))["positions"]
    handle = pos["handle"]
    if problem == "digest":
        assert (await a.transfer(pos, data=b"x" * len(a.store.raw)))["status"] == "failed"
        assert not a.store.puts
    else:
        await a.transfer(pos)
        if problem == "changed":
            a.row["media_resources"][0]["media_id"] = "new"
            with pytest.raises(ForbiddenException):
                await a.exchange("register", handle=handle)
        elif problem == "corrupt":
            job = await db.file_jobs.find_one({"kind": "telegram_media"})
            a.store.objects[job["key"]] = bytes(len(a.store.raw))
            assert (await a.exchange("register", handle=handle))["status"] == "failed"
            assert await db.files.count_documents({"status": "quarantined"}) == 1
        else:
            if problem == "registered":
                with monkeypatch.context() as patch:
                    patch.setattr(media.MediaIngest, "finish", AsyncMock(side_effect=TimeoutError))
                    assert (await a.exchange("register", handle=handle))["status"] == "unconfirmed"
            a.run.attempt += 1
            retry, = (await a.exchange("candidates"))["positions"]
            assert (await a.exchange("resolve", handle=retry["handle"]))["status"] == "archived"
            assert a.store.puts == 1
            return
    assert await db.file_references.count_documents({"archive_status": "archived"}) == 0


async def test_window_and_retries(db, archive, monkeypatch):
    """时间窗按 UTC 左闭右开，冷却中的位置和未选择的失败原因不会重复领取。"""
    a = archive
    start = int(datetime(2026, 2, 1, tzinfo=timezone.utc).timestamp())
    a.cfg.update(media_ids=[], start_time=start, end_time=start + 1, media_periodic=True)
    hits = {"hits": {"hits": [{"_id": a.row["uuid"], "sort": [start * 1000, 5, a.row["source_id"]]}]}}
    search = AsyncMock(return_value=hits)
    monkeypatch.setattr(a.es, "search", search, raising=False)
    pos, = (await a.exchange("candidates"))["positions"]
    filters = search.call_args.kwargs["query"]["bool"]["filter"]
    assert {"range": {"publish_at": {"gte": start * 1000, "lt": (start + 1) * 1000}}} in filters
    assert {"term": {"conversation_id": CID}} in filters
    await a.exchange("resolve", handle=pos["handle"])
    assert (await a.exchange("status", handle=pos["handle"], reason="network"))["status"] == "failed"
    a.cfg.update(media_retry=True, media_reasons=["network"])
    a.run.attempt += 1
    assert (await a.exchange("candidates"))["ineligible"] == 1
    await db.file_jobs.update_one({"kind": "telegram_media"}, {"$set": {
        "retry_at": datetime.now(timezone.utc) - timedelta(seconds=1),
    }})
    a.cfg["media_reasons"] = ["storage"]
    a.run.attempt += 1
    assert (await a.exchange("candidates"))["ineligible"] == 1
    a.cfg["media_reasons"] = ["network"]
    a.run.attempt += 1
    retry, = (await a.exchange("candidates"))["positions"]
    assert retry["handle"] != pos["handle"]
    await a.exchange("resolve", handle=retry["handle"])
    assert (await a.exchange("status", handle=retry["handle"], reason="budget"))["status"] == "metadata_only"
    a.cfg.update(start_time=start - 1, end_time=start)
    a.run.attempt += 1
    assert not (await a.exchange("candidates"))["positions"]
    assert not a.store.puts


async def test_live_permission_and_old_tickets(db, policy, archive, monkeypatch):
    """旧文件地址及分段票据不得绕过会话、媒体和用途权限，撤回后不重新开放。"""
    from httpx import ASGITransport, AsyncClient

    from app.api.v1.endpoints import files as api
    from app.core.config import settings
    from app.db import mongodb
    from app.dependencies import auth
    from app.main import app
    from app.service.auth.session import AuthContext
    from app.service.files import content

    a = archive
    pos, = (await a.exchange("candidates"))["positions"]
    await a.transfer(pos)
    await a.exchange("register", handle=pos["handle"])
    ref = await db.file_references.find_one({"archive_status": "archived"})
    user = SimpleNamespace(id="viewer", is_system=True, authorization_version=1, credential_version=1)
    context = AuthContext(user=user, session=SimpleNamespace(id="sessionA"), claims={})
    grants = {reader.OWNER_PERMS["message"], reader.MEDIA, reader.PREVIEW, reader.DOWNLOAD, reader.CATALOG}

    @asynccontextmanager
    async def objects():
        """受控文件客户端使用隔离对象存储。"""
        yield a.store

    # 外层路由保持已登录，只在文件库内部按普通用户权限检查每次请求。
    monkeypatch.setattr(auth, "authenticate_access_token", AsyncMock(return_value=context))
    monkeypatch.setattr(content, "verify_login_session", AsyncMock(return_value=context))
    monkeypatch.setattr(content, "get_cos_client", objects)
    monkeypatch.setattr(api, "get_es", lambda: a.es)
    monkeypatch.setattr(api, "policy", lambda: policy)
    monkeypatch.setattr(api, "FileSettings", lambda: policy.config)
    monkeypatch.setattr(mongodb, "mongodb_db", db)
    monkeypatch.setattr(reader.Reader, "allowed", lambda self, code: code in grants)
    prefix = settings.API_V1_STR + "/files"
    headers = {"Authorization": "Bearer viewer"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as web:
        entry = prefix + "/references/" + ref["_id"] + "/access"
        paths = {}
        for purpose in ("preview", "download", "thumbnail"):
            result = await web.post(entry, json={"purpose": purpose}, headers=headers)
            paths[purpose] = settings.API_V1_STR + result.json()["data"]["path"]
            assert (await web.get(paths[purpose])).status_code == 200
        for permission in (reader.OWNER_PERMS["message"], reader.MEDIA, reader.PREVIEW, reader.DOWNLOAD):
            grants.remove(permission)
            for purpose, path in paths.items():
                allowed = (permission == reader.PREVIEW and purpose == "download"
                           or permission == reader.DOWNLOAD and purpose != "download")
                result = await web.get(path, headers={} if purpose == "thumbnail" else {"Range": "bytes=0-3"})
                success = 200 if purpose == "thumbnail" else 206
                assert result.status_code == (success if allowed else 404)
            grants.add(permission)
        await db.message_sources.delete_one({"_id": "telegram:" + CID})
        for path in paths.values():
            assert (await web.get(path)).status_code == 404
        assert not (await web.post(prefix + "/search", json={}, headers=headers)).json()["data"]["items"]


async def test_multiple_slots_and_interleaved_scan(db, policy, archive):
    """同一消息中两个同内容位置独立归档，旧扫描和短期任务回收都不使新关联降级。"""
    from app.service.files.catalog import publish, stage

    a = archive
    a.row["media_resources"].append(deepcopy(a.row["media_resources"][0]))
    a.row["content_clock"] += 1
    await a.scan("references", scope="message")
    layer, = media.source_layers("message", a.row["uuid"], a.row, policy=policy)
    before = await db.file_sync_heads.find_one({"_id": layer.key})
    late, _ = await stage(db, policy, layer, "slow", write=True, source_row=a.row)
    first, second = (await a.exchange("candidates"))["positions"]
    assert first["handle"] != second["handle"] and first["media_id"] == second["media_id"]
    for pos in (first, second):
        assert (await a.transfer(pos))["status"] == "uploaded"
        assert (await a.exchange("register", handle=pos["handle"]))["status"] == "archived"
    assert await publish(db, late, before) == "unchanged"
    refs = db.file_references.find({"set_id": before["set_id"]})
    saved = {r["slot"]: r["file_id"] async for r in refs}
    assert set(saved) == {"[0]", "[1]"} and all(saved.values())
    await db.file_jobs.delete_many({"kind": {"$in": ["telegram_batch", "file_request"]}})
    await db.file_references.delete_many({"set_id": before["set_id"]})
    await a.scan("references", scope="message")
    rebuilt = db.file_references.find({"set_id": before["set_id"], "archive_status": "archived"})
    assert {r["slot"]: r["file_id"] async for r in rebuilt} == saved
    a.run.attempt += 1
    assert (await a.exchange("candidates"))["archived"] == 2
    assert a.store.puts == 2


async def test_user_avatar_scope(db, policy, archive, monkeypatch):
    """原生用户 ID 不能充当来源主键。不同会话、缺证据、换图、撤权时拒绝私有头像。"""
    from app.core.exceptions import NotFoundException
    from app.service.files.sources import identity

    a = archive
    a.cfg.update(media_ids=[], media_user_ids=["50", "51"])
    photo = {"role": "avatar", "type": "image", "media_id": "123"}
    key = {"platform": "Telegram", "user_id": "50"}
    source = {**key, "avatar": photo, "uuid": "1" * 32, "spider_name": "telegram", "source_id": "telegram:user:50"}
    owner = identity((await db.external_users.insert_one(source)).inserted_id)
    assert owner.startswith("oid:")
    await db.conversation_members.insert_one({**key, "conversation_id": CID, "status": "active"})
    proof = {**key, "conversation_id": CID, "binding": a.service().scope, "avatar": photo, "evidence": "members"}
    await db.message_user_sources.insert_one({**proof, "conversation_id": "-42"})
    assert (await a.exchange("candidates"))["positions"] == []
    a.run.attempt += 1
    await db.message_user_sources.insert_one(proof)
    pos, = (await a.exchange("candidates"))["positions"]
    assert pos["user_id"] == "50" and pos["media_id"] == "123" and pos["message_id"] is None
    await a.transfer(pos)
    assert (await a.exchange("register", handle=pos["handle"]))["status"] == "archived"
    ref = await db.file_references.find_one({"owner_type": "user", "owner_id": owner})
    assert ref and ref["archive_status"] == "archived" and ref["role"] == "avatar"
    monkeypatch.setattr(reader, "find_rows", AsyncMock(return_value=[{}]))
    perms = {reader.CATALOG, reader.MEMBERS, reader.MEDIA, reader.PREVIEW, reader.OWNER_PERMS["message"]}
    user = SimpleNamespace(id="reader", is_system=False)
    view = reader.Reader(db, a.es, policy, user, perms)
    assert not await view.authorized([ref])
    assert (await view.avatar(CID, "50"))[0]["_id"] == ref["_id"]
    await a.scan("references", scope="user")
    a.run.attempt += 1
    assert (await a.exchange("candidates"))["archived"] == 1
    assert (await view.avatar(CID, "50"))[0]["_id"] == ref["_id"]
    for missing in (reader.CATALOG, reader.MEMBERS, reader.MEDIA, reader.PREVIEW):
        with pytest.raises(NotFoundException):
            await reader.Reader(db, a.es, policy, user, perms - {missing}).avatar(CID, "50")
    with pytest.raises(NotFoundException):
        await view.avatar("-42", "50")
    await db.external_users.update_one(key, {"$set": {"avatar.media_id": "456"}})
    with pytest.raises(NotFoundException):
        await view.avatar(CID, "50")
    await db.external_users.update_one(key, {"$set": {"avatar.media_id": "123"}})
    await db.conversation_members.update_one(key, {"$set": {"status": "left"}})
    with pytest.raises(NotFoundException):
        await view.avatar(CID, "50")
