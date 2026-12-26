"""隔离 MongoDB 验收。只允许明确选择本机临时测试库，ES 与 S3 采用受限替身。"""

from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import os
from random import Random
from types import SimpleNamespace
from uuid import uuid4

from aioboto3 import Session
from aiohttp import web
from aiohttp.test_utils import TestServer
from botocore.exceptions import ClientError
from bson import ObjectId
from elasticsearch import NotFoundError
from httpx import ASGITransport, AsyncClient
from motor.motor_asyncio import AsyncIOMotorClient
from PIL import Image
import pytest

from app.api.v1.endpoints import files as api
from app.core.config import settings
from app.core.exceptions import ApiException, NotFoundException, UnauthorizedException
from app.core.safe_mode import safe_mode
from app.db import mongodb
from app.dependencies import auth
from app.main import app
from app.schemas.files import FileQuery, FileUpload
from app.service.auth.session import AuthContext
from app.service import message
from app.service.files import content
from app.service.files.catalog import (
    ensure_indexes,
    object_fields,
    observe,
    same_object,
)
from app.service.files.maintenance import FileAlertSource, summary
from app.service.files.migration import Scanner, control, enqueue
from app.service.files.plans import Plan, inspect_scope, signature
from app.service.files.periodic import periodic
from app.service.files.policy import FileSettings, Policy
from app.service.files.reader import CATALOG, DOWNLOAD, PREVIEW, Reader
from app.service.files.storage import BLOCK, checked_get, verify_object
from app.service.files.uploads import Uploads
from app.utils import cos

KEY = "content_resource/sample.png"
URL = "https://file.test/old/" + KEY


@pytest.fixture
async def db():
    """通过独立端口选择本机测试服务，每个测试独占随机数据库。"""
    url = os.environ.get("CSI_FILES_TEST_URL")
    if not url:
        pytest.skip("需要本机隔离 MongoDB，设置 CSI_FILES_TEST_URL 后执行")
    import re

    assert re.fullmatch(r"mongodb://127\.0\.0\.1:\d{1,5}", url)
    client = AsyncIOMotorClient(url, serverSelectionTimeoutMS=3000)
    name = "csi_files_test_" + uuid4().hex
    try:
        await client.admin.command("ping")
        assert client.address[0] == "127.0.0.1"
        yield client[name]
    finally:
        if name.startswith("csi_files_test_") and client.address[0] == "127.0.0.1":
            await client.drop_database(name)
        client.close()


@pytest.fixture
def policy(monkeypatch):
    """只允许示例桶及明确启用的独立私有区域。"""
    monkeypatch.setattr(settings, "COS_ENDPOINT", "https://file.test")
    monkeypatch.setattr(settings, "COS_BUCKET_NAME", "old")
    return Policy.from_config(
        FileSettings(
            _env_file=None,
            scan_mode="apply",
            catalog_read=True,
            manual_upload=True,
            upload_bucket="private",
            page_limit=1000,
            requests_per_second=100,
            quota_bytes=1024 * 1024,
        )
    )


class Body(BytesIO):
    """模拟 aiobotocore 响应，进入上下文返回不同的底层对象。"""

    async def __aenter__(self):
        return object()

    async def __aexit__(self, *args):
        self.close()

    async def read(self, n=-1):
        return super().read(n)


class Storage:
    """模拟有边界的对象客户端，只允许向私有桶上传。"""

    def __init__(self):
        stream = BytesIO()
        Image.new("RGB", (60, 40), (100, 160, 230)).save(stream, "PNG")
        self.raw = stream.getvalue()
        self.objects = {KEY: self.raw}
        self.types = {KEY: "image/png"}
        self.listed, self.puts, self.reads = 0, 0, 0
        self.denied, self.fail_on = False, 0

    async def list_objects_v2(self, Bucket, Prefix, MaxKeys, ContinuationToken="0"):
        self.listed += 1
        if self.fail_on == self.listed:
            raise TimeoutError
        start = int(ContinuationToken)
        names = [k for k in sorted(self.objects) if k.startswith(Prefix)]
        batch = names[start : start + MaxKeys]
        return {
            "Contents": [
                {"Key": key, "Size": len(self.objects[key]), "ETag": '"e"'}
                for key in batch
            ],
            "IsTruncated": start + MaxKeys < len(names),
            "NextContinuationToken": str(start + MaxKeys),
        }

    async def head_object(self, Bucket, Key, **kwargs):
        if self.denied or Key not in self.objects:
            raise ClientError(
                {"Error": {"Code": "403" if self.denied else "404"}}, "HeadObject"
            )
        return {
            "ContentLength": len(self.objects[Key]),
            "ContentType": self.types.get(Key, "image/png"),
            "ETag": '"e"',
        }

    async def get_object(self, Bucket, Key, IfMatch, Range=None, **kwargs):
        assert IfMatch == '"e"'
        self.reads += 1
        data = self.objects[Key]
        if Range:
            lo, hi = Range[6:].split("-")
            data = data[int(lo) : int(hi) + 1]
        return {"ContentLength": len(data), "Body": Body(data)}

    async def put_object(self, Bucket, Key, Body, IfNoneMatch=None, **kwargs):
        assert (
            Bucket == "private"
            and Key.startswith("files-private/")
            and (IfNoneMatch == "*" if "/allocated/" not in Key else (not IfNoneMatch and Key not in self.objects))
        )
        self.puts += 1
        self.objects[Key] = Body.read()
        self.types[Key] = kwargs["ContentType"]


class Source:
    """ES 只读替身，快照和实时读取可以产生不同的版本。"""

    def __init__(self):
        self.indices = self
        self.rows = {
            "article": {
                "a": {
                    "uuid": "a",
                    "title": "原文",
                    "nsfw": False,
                    "safe_raw_content": f'<img src="{URL}"><img src="{URL}">',
                    "cover_image": URL,
                }
            },
            "post": {
                "p": {
                    "uuid": "p",
                    "nsfw": True,
                    "media_resources": [
                        {"role": "poster", "file_name": "隐私.png", "stored_url": URL},
                        {"file_name": "失败.png", "status": "failed"},
                    ],
                }
            },
        }
        self.index_id = "index-A"
        self.drift = False

    async def get_mapping(self, index):
        fields = {key: {"type": "date"} for key in ("update_at", "crawled_at", "edit_at")}
        return {index: {"mappings": {"properties": fields}}}

    async def get_settings(self, index, name):
        return {index: {"settings": {"index": {"uuid": self.index_id}}}}

    async def open_point_in_time(self, index, **kwargs):
        return {"id": index}

    async def close_point_in_time(self, id):
        return {}

    async def search(self, pit, search_after, size, **kwargs):
        offset = (search_after or [0])[0]
        rows = list(self.rows[pit["id"]].items())
        return {
            "hits": {
                "total": {"value": len(rows), "relation": "eq"},
                "hits": [
                    {"_id": key, "_source": deepcopy(row), "sort": [i + 1]}
                    for i, (key, row) in enumerate(rows)
                    if offset <= i < offset + size
                ],
            }
        }

    async def mget(self, index, ids, **kwargs):
        if self.drift:
            self.rows["article"]["a"]["safe_raw_content"] = ""
        return {
            "docs": [
                {
                    "_id": key,
                    "_source": self.rows[index].get(key),
                    "found": key in self.rows[index],
                }
                for key in ids
            ]
        }


@pytest.fixture
async def setup(db, policy):
    """生成独立来源、存储以及绑定当前样本的扫描入口。"""
    es, storage = Source(), Storage()

    async def run(command, write=True, **args):
        plan = Plan(command=command, **args)
        task = await enqueue(
            db, plan, await signature(plan, policy, db, es), "test", write=write
        )
        return await Scanner(db, es, storage, policy, write=write).execute(task)

    return es, storage, run


async def test_partial_webp_and_movie_windows(db, setup):
    """校验完整原件，较大的影片索引在开头或结尾时都要读到，超出上限不猜测。"""
    _, storage, run = setup

    def box(name, value):
        """为实际流式核验构造指定长度的容器块。"""
        return (8 + len(value)).to_bytes(4) + name + value

    ftyp = box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2mp41")
    mdat = box(b"mdat", bytes(BLOCK * 4))
    mvhd = box(b"mvhd", bytes(12) + (90000).to_bytes(4) + (360000).to_bytes(4))
    movie = box(b"moov", mvhd + box(b"free", bytes(BLOCK + 8)))
    oversize = box(b"moov", mvhd + box(b"free", bytes(BLOCK * 2)))
    prefix = "content_resource/"
    webp = BytesIO()
    Image.frombytes("RGB", (480, 480), Random(18).randbytes(480 * 480 * 3)).save(webp, "WEBP", lossless=True)
    assert len(webp.getvalue()) > BLOCK
    storage.objects = {
        prefix + "front.mp4": ftyp + movie + mdat,
        prefix + "tail.mp4": ftyp + mdat + movie,
        prefix + "over.mp4": ftyp + mdat + oversize,
        prefix + "large.webp": webp.getvalue(),
    }
    storage.types = {key: "image/webp" if key.endswith(".webp") else "video/mp4" for key in storage.objects}
    await run("inventory", prefix=prefix)
    total = sum(map(len, storage.objects.values()))
    job = await run("verify", prefix=prefix, tier="sha256", max_bytes=total)
    assert job["status"] == "succeeded" and job["counters"]["verified"] == 4
    assert job["counters"]["bytes"] == total
    for key, raw in storage.objects.items():
        doc = await db.files.find_one({"storage.key": key})
        assert doc["sha256"] == sha256(raw).hexdigest()
        if key.endswith(".webp"):
            assert doc["metadata"] == {"width": 480, "height": 480, "probe_version": 1}
        elif key.endswith("over.mp4"):
            assert doc["metadata"] == {}
        else:
            assert doc["metadata"]["duration_ms"] == 4000


async def test_large_gif_digest_uses_only_confirmed_metadata(db, setup):
    """首帧大于采样窗口时仍校验全部字节，只有小图完整可读才报告动画。"""
    _, storage, run = setup
    large, animated = BytesIO(), BytesIO()
    Image.frombytes("L", (720, 500), Random(28).randbytes(360000)).save(large, "GIF")
    Image.new("L", (32, 32), 0).save(
        animated, "GIF", save_all=True, append_images=[Image.new("L", (32, 32), 128)]
    )
    assert len(large.getvalue()) > BLOCK
    prefix = "content_resource/"
    storage.objects = {prefix + "a.gif": large.getvalue(), prefix + "b.gif": animated.getvalue()}
    storage.types = dict.fromkeys(storage.objects, "image/gif")
    await run("inventory", prefix=prefix)
    total = sum(map(len, storage.objects.values()))
    job = await run("verify", prefix=prefix, tier="sha256", max_bytes=total)
    assert job["status"] == "succeeded" and job["counters"]["verified"] == 2
    assert job["counters"]["bytes"] == total
    doc = await db.files.find_one({"storage.key": prefix + "a.gif"})
    assert doc["sha256"] == sha256(large.getvalue()).hexdigest()
    assert doc["metadata"]["width"] == 720 and doc["metadata"]["height"] == 500
    assert "animated" not in doc["metadata"]
    small = await db.files.find_one({"storage.key": prefix + "b.gif"})
    assert small["metadata"]["animated"] is True


async def test_verify_selected_ids_preserves_scope_and_budget(db, policy, setup):
    """跨页补查不扩大选区，不允许异域或重复文件，预算不足时明确标为部分完成。"""
    es, storage, run = setup
    prefix = "content_resource/"
    storage.objects = {prefix + str(i) + ".png": storage.raw for i in range(4)}
    storage.objects["logo/other.png"] = storage.raw
    await run("inventory", prefix=prefix)
    await run("inventory", prefix="logo/")
    keys = sorted(await db.files.distinct("_id", {"storage.key": {"$regex": "^content_resource/"}}))
    other = await db.files.find_one({"storage.key": "logo/other.png"})
    args = dict(prefix=prefix, tier="sha256", max_bytes=2 * len(storage.raw), page_size=1)
    for invalid in ([other["_id"]], [keys[0], keys[0]], ["bad"], [keys[0], uuid4().hex]):
        with pytest.raises(ValueError):
            await run("verify", ids=invalid, **args)
    args["ids"] = [keys[0], keys[-1]]
    listed = storage.listed
    plan = Plan(command="verify", **args)
    estimate = await inspect_scope(plan, policy, db, es, storage, 1)
    assert estimate["stats"] == {"records": 2, "bytes": 2 * len(storage.raw)}
    assert storage.listed == listed and storage.reads == 0
    partial = await run("verify", **{**args, "max_bytes": 1})
    assert partial["status"] == "partial" and partial["counters"]["over_budget"] == 2
    assert storage.reads == 0
    done = await run("verify", **args)
    assert done["status"] == "succeeded" and done["counters"]["verified"] == 2
    assert storage.reads == 2 and storage.listed == listed
    verified = await db.files.distinct("_id", {"verification_status": "verified"})
    assert sorted(verified) == args["ids"]


async def test_dry_run_and_checkpoint_recovery(db, policy, setup):
    es, storage, run = setup
    storage.objects = {f"logo/{i:06d}": b"x" for i in range(1001)}
    trial = await run(
        "inventory", False, prefix="logo/", max_objects=1010, page_size=500
    )
    assert trial["counters"]["objects"] == 1001 and storage.listed == 3
    assert not await db.list_collection_names()
    storage.fail_on = 5
    failed = await run("inventory", prefix="logo/", max_objects=1010, page_size=500)
    assert failed["status"] == "failed" and failed["counters"]["scanned"] == 500
    queued = await control(db, failed["id"], "retry", "test")
    completed = await Scanner(db, es, storage, policy, write=True).execute(queued)
    assert (
        completed["status"] == "succeeded" and completed["counters"]["scanned"] == 1001
    )
    assert await db.files.count_documents({}) == 1001 and not storage.reads
    assert set(await db.list_collection_names()) == {
        "files",
        "file_jobs",
        "file_references",
        "file_sync_heads",
    }
    limited = await run("inventory", prefix="logo/", max_objects=5)
    assert limited["status"] == "partial" and limited["counters"]["scanned"] == 5
    with pytest.raises(ValueError):
        await Scanner(db, es, storage, policy, write=True).execute(queued)


async def test_pause_then_resume_with_expired_pit(db, policy, setup, monkeypatch):
    """旧快照过期时只能从本分区起点重读，已生效引用不翻倍。"""
    es, storage, run = setup
    await run("inventory", prefix="content_resource/")
    es.rows["article"]["b"] = {"uuid": "b", "cover_image": URL}
    plan = Plan(command="references", scope="article", page_size=1)
    task = await enqueue(
        db, plan, await signature(plan, policy, db, es), "cli", write=True
    )
    search, positions = es.search, []

    async def expire(**options):
        """第一批申请暂停，第二次模拟快照过期。"""
        positions.append(options["search_after"])
        if len(positions) == 1:
            await control(db, task["_id"], "pause", "test")
        if len(positions) == 2:
            raise NotFoundError("快照已过期", meta=SimpleNamespace(status=404), body={})
        return await search(**options)

    monkeypatch.setattr(es, "search", expire)
    result = await Scanner(db, es, storage, policy, write=True).execute(task)
    assert result["status"] == "paused" and result["counters"]["scanned"] == 1
    queued = await control(db, task["_id"], "resume", "test")
    done = await Scanner(db, es, storage, policy, write=True).execute(queued)
    assert done["status"] == "succeeded" and done["counters"]["restarted"] == 1
    assert done["counters"]["scanned"] == 2 and positions == [None, [1], None, [1]]
    assert await db.file_references.count_documents({}) == 4


async def test_es_page_limit_exact_or_partial(setup):
    es, _, run = setup
    es.rows["article"].update({str(i): {"uuid": str(i)} for i in range(5)})
    exact = await run("references", False, scope="article", page_size=2, max_objects=6)
    assert exact["status"] == "succeeded" and exact["pages"] == 3
    assert exact["counters"]["scanned"] == 6 and exact["counters"]["no_media"] == 5
    partial = await run(
        "references", False, scope="article", page_size=2, max_objects=5
    )
    assert partial["status"] == "partial" and partial["counters"]["scanned"] == 5
    assert partial["total_records"] == 6 and partial["total_kind"] == "snapshot"


async def test_publish_replay_revert_and_reconcile(db, setup):
    es, storage, run = setup
    await run("inventory", prefix="content_resource/")
    first = await run("references", scope="article")
    assert first["counters"]["matched"] == 3
    again = await run("references", scope="article")
    assert again["counters"]["unchanged"] == 2
    assert await db.file_references.count_documents({}) == 3
    assert (await run("reconcile", scope="objects", prefix="content_resource/"))[
        "counters"
    ]["links"] == 3
    assert (await run("reconcile", scope="references"))["counters"][
        "archive_available"
    ] == 3
    es.rows["article"]["a"]["safe_raw_content"] = ""
    later = await run("references", scope="article")
    assert later["counters"]["published"] == 1
    preview = await run("revert-catalog", False, parent=first["id"])
    assert preview["counters"]["withdrawn"] == 1
    reverse = await run("revert-catalog", parent=first["id"])
    assert (
        reverse["counters"]["preserved"] == 1 and reverse["counters"]["withdrawn"] == 1
    )
    assert (await db.file_sync_heads.find_one({"layer": "collected_html"}))[
        "last_seen_run"
    ] == later["id"]
    assert not storage.puts and not storage.reads


async def test_periodic_and_orphan_visibility(db, setup, policy):
    """增量窗口重叠、清单幂等，游离权限按全部生效指针复核。"""
    es, storage, run = setup
    es.rows.update(message={}, forum={})
    await run("inventory", prefix="content_resource/")
    key = "content_resource/" + "a" * 64 + ".png"
    storage.objects[key] = storage.raw
    for scope in es.rows:
        await run("references", scope=scope)
    first = await periodic(db, es, storage, policy, daily=True)
    assert first["inventory:content_resource/"]["unchanged"] == 1
    assert not await db.files.count_documents({"is_orphan": True})
    await db.files.update_many({}, {"$set": {"created_at": datetime.now(timezone.utc) - timedelta(hours=1)}})
    second = await periodic(db, es, storage, policy, daily=True)
    assert second["objects:content_resource/"]["flags_changed"] == 1
    orphan = await db.files.find_one({"is_orphan": True})
    uid = orphan["_id"]
    admin = Reader(db, es, policy, SimpleNamespace(id="a", is_system=True), [])
    viewer = Reader(db, es, policy, SimpleNamespace(id="b", is_system=False), [CATALOG, PREVIEW])
    assert (await admin.detail(uid))["reference_count"] == 0
    assert (await admin.access(uid, "thumbnail"))[1]["_id"] == uid
    with pytest.raises(NotFoundException):
        await admin.access(uid, "download")
    with pytest.raises(NotFoundException):
        await viewer.detail(uid)
    with pytest.raises(NotFoundException):
        await viewer.access(uid, "preview")
    token = safe_mode.set(True)
    try:
        assert not (await admin.search(FileQuery(is_orphan=True), grouped=True))["items"]
    finally:
        safe_mode.reset(token)
    page = await admin.search(FileQuery(limit=1), grouped=True)
    next_page = await admin.search(FileQuery(limit=1, cursor=page["cursor"]), grouped=True)
    assert page["cursor"] and not next_page["cursor"]
    assert {x["file"]["is_orphan"] for x in page["items"] + next_page["items"]} == {True, False}
    assert not (await admin.search(FileQuery(is_orphan=True, owner_type="article"), grouped=True))["items"]
    es.rows["article"]["a"]["cover_image"] = "https://file.test/old/" + key
    await run("references", scope="article")
    assert not (await admin.search(FileQuery(is_orphan=True), grouped=True))["items"]
    with pytest.raises(NotFoundException):
        await admin.access(uid, "thumbnail")
    es.index_id = "production"
    with pytest.raises(ValueError, match="不可晚于"):
        await periodic(db, es, storage, policy, daily=False, bootstrap=datetime.now(timezone.utc))
    for initial in (datetime.now(timezone.utc) - timedelta(days=1), None):
        result = await periodic(db, es, storage, policy, daily=False, bootstrap=initial)
        assert result["article"]["unchanged"] == 2
    assert not (await db.files.find_one({"_id": uid}))["is_orphan"]
    windows = await db.file_jobs.find({"plan.scope": "article", "plan.start": {"$ne": None}}).sort("created_at", 1).to_list(3)
    assert len(windows) == 2 and windows[1]["plan"]["start"] < windows[0]["plan"]["end"]
    es.index_id = "changed"
    with pytest.raises(ValueError, match="身份变更"):
        await periodic(db, es, storage, policy, daily=False, bootstrap=datetime.now(timezone.utc) - timedelta(days=2))
    assert not storage.puts and not storage.reads


async def test_missing_field_does_not_publish_empty_manifest(db, setup):
    es, _, run = setup
    await run("references", scope="post")
    head = await db.file_sync_heads.find_one({"layer": "attachments"})
    del es.rows["post"]["p"]["media_resources"]
    partial = await run("references", scope="post")
    assert partial["counters"]["field_absent"] == 1
    assert (await db.file_sync_heads.find_one({"_id": head["_id"]}))["set_id"] == head[
        "set_id"
    ]
    es.rows["post"]["p"]["media_resources"] = []
    es.rows["post"]["q"] = {"uuid": "q", "media_resources": []}
    cleared = await run("references", scope="post")
    assert cleared["counters"]["published"] == 2
    assert await db.file_sync_heads.count_documents({"count": 0}) == 2
    await db.file_references.update_one(
        {"owner_id": "p"}, {"$set": {"source.fingerprint": "invalid"}}
    )
    es.rows["post"]["p"] = Source().rows["post"]["p"]
    result = await run("references", scope="post")
    assert result["status"] == "failed"
    assert await db.file_sync_heads.count_documents({"count": 0}) == 2


async def test_mongo_keyset_includes_mixed_identity_types(db, setup):
    _, _, run = setup
    await db.external_users.insert_many(
        [{"_id": key, "avatar": URL} for key in ("a", "b", ObjectId(), ObjectId())]
    )
    result = await run("references", scope="user", page_size=1)
    assert result["counters"]["scanned"] == 4
    assert await db.file_sync_heads.count_documents({"owner_type": "user"}) == 4


async def test_repair_reads_only_original_problem_records(db, setup):
    es, _, run = setup
    es.rows["article"]["other"] = {"uuid": "other", "safe_raw_content": ""}
    original = await run("references", scope="article")
    assert original["counters"]["reason_not_in_inventory"] == 3
    es.rows["article"]["other"]["safe_raw_content"] = f'<img src="{URL}">'
    await run("inventory", prefix="content_resource/")
    plan = {"scope": "article", "parent": original["id"], "reason": "not_in_inventory"}
    assert (await run("repair", False, **plan))["counters"]["scanned"] == 1
    assert not await db.file_references.count_documents({"file_id": {"$ne": None}})
    fixed = await run("repair", **plan)
    assert fixed["counters"]["resolved_records"] == 1
    assert await db.file_references.count_documents({"file_id": {"$ne": None}}) == 3
    assert not await db.file_sync_heads.count_documents({"owner_id": "other"})
    assert (await run("repair", **plan))["counters"]["scanned"] == 0
    with pytest.raises(ValueError):
        await run("repair", scope="post", parent=original["id"])
    es.index_id = "changed"
    with pytest.raises(ValueError):
        await run("repair", **plan)


async def test_drift_and_lost_lease(db, policy, setup):
    es, storage, run = setup
    await run("inventory", prefix="content_resource/")
    es.drift = True
    stale = await run("references", scope="article")
    assert stale["counters"]["superseded"] == 1
    assert not await db.file_sync_heads.find_one({"layer": "collected_html"})
    plan = Plan(command="references", scope="article")
    task = await enqueue(
        db, plan, await signature(plan, policy, db, es), "test", write=True
    )
    await control(db, task["_id"], "pause", "test")
    with pytest.raises(ValueError):
        await Scanner(db, es, storage, policy, write=True).execute(task)
    queued = await control(db, task["_id"], "resume", "test")
    es.index_id = "index-B"
    result = await Scanner(db, es, storage, policy, write=True).execute(queued)
    assert result["error"] == "plan_changed"
    with pytest.raises(ValueError):
        await signature(Plan(command="inventory", prefix="analysis/"), policy, db, es)


async def test_reader_enforces_source_scope_before_aggregation(db, policy, setup):
    es, _, run = setup
    await run("inventory", prefix="content_resource/")
    for source in ("article", "post"):
        await run("references", scope=source)
    user = SimpleNamespace(id="user", is_system=False)
    permissions = [CATALOG, PREVIEW, "operation:content:article:read"]
    limited = Reader(db, es, policy, user, permissions)
    result = await limited.search(FileQuery(limit=1), grouped=True)
    assert len(result["items"]) == 1 and not result["has_more"]
    assert not (await limited.search(FileQuery(name="隐私"), grouped=True))["items"]
    file_id = result["items"][0]["file"]["id"]
    assert (await limited.detail(file_id))["reference_count"] == 3
    assert (
        len(
            (
                await limited.search(
                    FileQuery(file_type="image", size_min=1), grouped=True
                )
            )["items"]
        )
        == 1
    )
    assert not (await limited.search(FileQuery(width_min=1), grouped=True))["items"]
    await db.files.update_one(
        {"_id": file_id}, {"$set": {"created_at": datetime(2001, 1, 1)}}
    )
    recent = FileQuery(start=datetime(2020, 1, 1, tzinfo=timezone.utc))
    assert not (await limited.search(recent, grouped=True))["items"]
    assert len((await limited.search(recent))["items"]) == 3
    assert "download" not in result["items"][0]["actions"]
    page = await limited.search(FileQuery(limit=2))
    assert page["has_more"] and len(page["items"]) == 2
    second = await limited.search(FileQuery(limit=2, cursor=page["cursor"]))
    assert not second["has_more"] and len(second["items"]) == 1
    broad = Reader(
        db, es, policy, user, [*permissions, DOWNLOAD, "operation:content:post:read"]
    )
    assert (await broad.detail(file_id))["reference_count"] == 4
    token = safe_mode.set(True)
    try:
        assert (await broad.detail(file_id))["reference_count"] == 3
        assert not (await broad.search(FileQuery(name="隐私")))["items"]
        es.rows["article"]["a"].pop("nsfw")
        with pytest.raises(NotFoundException):
            await broad.detail(file_id)
    finally:
        safe_mode.reset(token)
    await db.safe_content_edits.insert_one(
        {"_id": "article:a", "version": "2", "content": "<p>修订</p>"}
    )
    assert (await limited.detail(file_id))["reference_count"] == 1
    await run("references", scope="edit")
    del es.rows["article"]["a"]
    with pytest.raises(NotFoundException):
        await limited.detail(file_id)


async def test_sparse_reference_filters_keep_external_and_confidentiality(db, policy, setup):
    """稀有类型可以按对象缩小候选，同时保留仅描述、外链和来源授权。"""
    es, storage, run = setup
    es.rows["post"]["p"].update(
        nsfw=False,
        media_resources=[
            {"stored_url": URL, "type": "image"},
            {"type": "video", "source_url": "https://remote.test/a.mp4", "size": 9000},
            {"type": "voice", "file_name": "语音", "media_id": "a", "size": 10, "content_type": "audio/wav"},
            {"file_name": "附件", "size": 80, "content_type": "application/pdf"},
        ],
    )
    await run("inventory", prefix="content_resource/")
    await run("verify", prefix="content_resource/", tier="sha256", max_bytes=1048576)
    await run("references", scope="article")
    await run("references", scope="post")
    user = SimpleNamespace(id="user", is_system=False)
    view = Reader(db, es, policy, user, [CATALOG, PREVIEW, "operation:content:post:read"])
    obj = await db.files.find_one({"current": True})
    for filters, expected in [
        ({"file_type": "audio", "size_max": 30}, 1),
        ({"file_type": "video", "size_min": 8000}, 1),
        ({"mime_type": "audio/wav"}, 1),
        ({"file_type": "document", "size_min": 30}, 1),
        ({"sha256": obj["sha256"], "file_type": "image"}, 1),
        ({"sha256": obj["sha256"], "mime_type": "audio/ogg"}, 0),
        ({"status": "missing"}, 0),
        ({"duration_min": 1}, 0),
        ({"owner_type": "article", "file_type": "image"}, 0),
        ({"width_min": 10}, 1),
        ({"file_type": "video", "status": "available"}, 0),
    ]:
        result = await view.search(FileQuery(**filters))
        assert len(result["items"]) == expected, filters
        assert all(item["reference"]["owner_id"] == "p" for item in result["items"])
    assert storage.reads == 1


async def test_message_source_withdrawal_removes_file_access(
    db, policy, setup, monkeypatch
):
    """会话资格和媒体权限同时生效，资料目录不扩大 Telegram 的授权范围。"""
    es, _, run = setup
    es.rows["message"] = {
        "msg": {
            "uuid": "msg",
            "record_type": "message",
            "spider_name": "telegram",
            "conversation_id": "-1001",
            "message_id": "67",
            "nsfw": False,
            "media_resources": [
                {"type": "image", "media_id": "a", "stored_url": URL},
                {"type": "voice", "media_id": "b"},
            ],
        }
    }
    await run("inventory", prefix="content_resource/")
    await run("references", scope="message")
    user = SimpleNamespace(id="reviewer", is_system=False)
    perms = [CATALOG, PREVIEW, message.READ]

    async def permitted(actor, required):
        return actor == user and set(required).issubset(perms)

    monkeypatch.setattr(message, "has_backend_permissions", permitted)
    monkeypatch.setattr(message, "get_mongodb", lambda: db)
    await db.action_accounts.insert_one(
        {"_id": "t", "owner_id": user.id, "is_deleted": False}
    )
    await db.message_sources.insert_one({"_id": "telegram:-1001", "account_id": "t"})
    assert not (await Reader(db, es, policy, user, perms).search(FileQuery()))["items"]
    perms.append(message.MEDIA)
    current = Reader(db, es, policy, user, perms)
    (item,) = (await current.search(FileQuery(), grouped=True))["items"]
    assert (
        item["reference"]["owner_id"] == "msg"
        and item["reference"]["message_id"] == "67"
    )
    (reference,) = (await current.search(FileQuery(archive_status="metadata_only")))[
        "items"
    ]
    assert reference["file"] is None and reference["actions"] == []
    assert (await current.search(FileQuery(file_type="audio")))["items"] == [reference]
    assert not (await current.search(FileQuery(file_type="audio"), grouped=True))[
        "items"
    ]
    await db.action_accounts.update_one({"_id": "t"}, {"$set": {"is_deleted": True}})
    revoked = Reader(db, es, policy, user, perms)
    assert not (await revoked.search(FileQuery()))["items"]
    with pytest.raises(NotFoundException):
        await revoked.access(item["reference"]["id"], "preview")


async def test_video_posters_and_permission_boundaries(db, policy, setup):
    es, storage, run = setup
    storage.objects["content_resource/v.mp4"] = b"v"
    es.rows["post"]["p"]["media_resources"] = [
        {
            "media_id": "movie",
            "type": "video",
            "stored_url": "https://file.test/old/content_resource/v.mp4",
        },
        {"media_id": "movie", "role": "poster", "type": "image", "stored_url": URL},
    ]
    await run("inventory", prefix="content_resource/")
    await run("references", scope="post")
    user = SimpleNamespace(id="u", is_system=False)
    perms = [CATALOG, "operation:content:post:read"]
    query = FileQuery(file_type="video")
    restricted = Reader(db, es, policy, user, perms)
    assert "poster_id" not in (await restricted.search(query, grouped=True))["items"][0]
    allowed = Reader(db, es, policy, user, [*perms, PREVIEW])
    (video,) = (await allowed.search(query, grouped=True))["items"]
    (poster,) = (await allowed.search(FileQuery(role="poster")))["items"]
    assert video["poster_id"] == poster["reference"]["id"]
    assert (await allowed.detail(video["file"]["id"]))["poster_id"] == video[
        "poster_id"
    ]
    es.rows["post"]["p"]["media_resources"][1]["media_id"] = "different"
    assert not (await allowed.search(query))["items"]
    await run("references", scope="post")
    assert "poster_id" not in (await allowed.search(query))["items"][0]


async def test_versioned_conditional_read_keeps_etag_and_version():
    """兼容裸 ETag 的实例时必须保持版本约束，拒绝不匹配的响应和通配符。"""
    from unittest.mock import AsyncMock

    args = {"Key": KEY, "Bucket": "old"}
    head = {
        "ETag": '"abc-11"',
        "ContentLength": 5,
        "VersionId": "v1",
        "LastModified": datetime.now(timezone.utc),
    }
    response = {
        "ETag": head["ETag"],
        "LastModified": head["LastModified"],
        "ContentRange": "bytes 0-2/5",
    }
    client = AsyncMock()
    client.get_object.return_value = response
    assert (
        await checked_get(client, args, head, raw_if_match=True, Range="bytes=0-2")
        == response
    )
    client.get_object.assert_awaited_once_with(
        **args, VersionId="v1", IfMatch="abc-11", Range="bytes=0-2"
    )
    with pytest.raises(ValueError):
        await checked_get(client, args, {**head, "ETag": '"*"'}, raw_if_match=True)
    for change in (
        {"VersionId": "v2"},
        {"ETag": None},
        {"ETag": '"xyz"'},
        {"ContentRange": "bytes 1-3/5"},
    ):
        client.get_object.return_value = {**response, **change, "Body": Body(b"abc")}
        with pytest.raises(ValueError):
            await checked_get(client, args, head, raw_if_match=True, Range="bytes=0-2")


async def test_versioned_storage_list_and_http_dates(db, policy):
    """同一对象的 HTTP 整秒和清单毫秒可相容，版本、长度、ETag 或同源时间变化仍隔离。"""
    now = datetime(2026, 12, 20, 0, 0, 3, tzinfo=timezone.utc)
    listing = {
        "Size": 17,
        "Key": KEY,
        "ETag": '"abc"',
        "LastModified": now.replace(microsecond=995000),
    }
    head = {
        "ContentLength": 17,
        "Key": KEY,
        "ETag": '"abc"',
        "VersionId": "v1",
        "LastModified": now,
    }
    await observe(db, policy, listing, "first")
    doc = await db.files.find_one({})
    assert same_object(doc, head)
    assert same_object(object_fields(policy, head), listing)
    for change in (
        {"ETag": None},
        {"ETag": '"xyz"'},
        {"ContentLength": 18},
        {"LastModified": now + timedelta(seconds=1)},
    ):
        assert not same_object(doc, {**head, **change})
    assert not same_object(doc, {**listing, "LastModified": now})
    assert not same_object(
        doc, {**head, "LastModified": now.replace(microsecond=12000)}
    )
    checked = await observe(db, policy, head, "second")
    assert checked["status"] == "available" and checked["storage"]["version_id"] == "v1"
    assert not same_object(checked, {**head, "VersionId": "v2"})
    changed = await observe(db, policy, {**listing, "LastModified": now}, "third")
    assert changed["status"] == "quarantined"


async def test_object_observations_preserve_conflicts_and_missing_evidence(
    db, policy, setup
):
    _, storage, run = setup
    await run("inventory", prefix="content_resource/")
    doc = await db.files.find_one({})
    storage.denied = True
    assert (
        await verify_object(db, storage, policy, doc, "r1", write=True, binary=False)
        == "cannot_confirm"
    )
    storage.denied = False
    assert (
        await verify_object(db, storage, policy, doc, "r2", write=True, binary=True)
        == "verified"
    )
    verified = await db.files.find_one({})
    assert verified["sha256"] and verified["metadata"]["width"] == 60
    del storage.objects[KEY]
    for run_id, expected in (
        ("m1", "missing_suspected"),
        ("m1", "missing_suspected"),
        ("m2", "missing"),
    ):
        doc = await db.files.find_one({})
        assert (
            await verify_object(
                db, storage, policy, doc, run_id, write=True, binary=False
            )
            == expected
        )
    assert (await db.files.find_one({}))["status"] == "missing"
    storage.objects[KEY] = b"modified"
    await run("inventory", prefix="content_resource/")
    doc = await db.files.find_one({})
    assert doc["status"] == "quarantined" and doc["verification_status"] == "mismatch"
    assert await db.files.count_documents({}) == 1
    signals = (await summary(db))["signals"]
    assert signals["blocked"] == 1 and signals["missing"] == 0
    assert FileAlertSource().describe().source_key == "files.catalog"


@pytest.mark.parametrize("creation", ["conditional", "reserved"])
async def test_personal_upload_limits_and_retry(db, policy, setup, creation):
    """验证两种创建方式、重投和上传文件的可见范围。"""
    policy.config.create_mode = creation
    es, storage, run = setup
    await ensure_indexes(db)
    service = Uploads(db, policy, "alice")
    request = FileUpload(name="照片.png", size=len(storage.raw), request_id=uuid4().hex)
    task = await service.create(request)
    assert (await service.create(request))["id"] == task["id"]
    assert (await service.overview())["reserved"] == len(storage.raw)
    with pytest.raises(ApiException):
        await Uploads(db, policy, "bob").get(task["id"])

    async def parts(raw):
        yield raw[:4]
        yield raw[4:]

    with pytest.raises(ApiException):
        await service.receive(task["id"], parts(storage.raw + b"extra"), storage)
    assert storage.puts == 0
    await service.receive(task["id"], parts(storage.raw), storage)
    assert storage.puts == 1
    if creation == "reserved":
        original = (await service.get(task["id"]))["key"]
        assert "/allocated/" in original
        await db.file_jobs.update_one({"_id": task["id"]}, {"$set": {"status": "pending"}})
        await service.receive(task["id"], parts(storage.raw), storage)
        assert storage.puts == 1 and (await service.get(task["id"]))["key"] == original
    done = await service.complete(task["id"], storage)
    assert (await service.complete(task["id"], storage))["file_id"] == done["file_id"]
    assert (await service.overview())["reserved"] == 0 and (await service.overview())[
        "used"
    ] == len(storage.raw)
    assert await db.file_references.count_documents({}) == 1
    check = (await run("reconcile", scope="references", write=False))["counters"]
    assert check["archive_available"] == 1 and not check.get("archive_version_mismatch")
    other = Reader(db, es, policy, SimpleNamespace(id="bob", is_system=True), ["*"])
    assert not (await other.search(FileQuery()))["items"]
    owner = Reader(
        db, es, policy, SimpleNamespace(id="alice", is_system=False), [CATALOG, PREVIEW]
    )
    assert (await owner.detail(done["file_id"]))["file"]["name"] == "照片.png"
    await db.file_jobs.update_one({"_id": task["id"]}, {"$set": {"file_id": uuid4().hex}})
    check = (await run("reconcile", scope="references", write=False))["counters"]
    assert check["archive_version_mismatch"] == 1 and not check.get("archive_available")
    another = await service.create(
        request.model_copy(update={"request_id": uuid4().hex})
    )
    await service.cancel(another["id"])
    assert (await service.overview())["reserved"] == 0
    with pytest.raises(ApiException):
        await service.create(
            FileUpload(name="big.png", request_id=uuid4().hex, size=1024 * 1024)
        )


async def test_quota_recovery_after_interrupted_publish_and_stale_receiver(db, policy):
    await ensure_indexes(db)
    service = Uploads(db, policy, "alice")
    full = policy.config.quota_bytes
    request = FileUpload(name="示例.zip", size=full, request_id=uuid4().hex)
    first = await service.create(request)
    with pytest.raises(ApiException):
        await service.create(request.model_copy(update={"request_id": uuid4().hex}))
    assert (await service.overview())["items"][0]["status"] == "rejected"
    await service.acquire(first["id"], "pending", "receiving")
    past = datetime.now(timezone.utc) - timedelta(hours=1)
    await db.file_jobs.update_one(
        {"_id": first["id"]}, {"$set": {"expires_at": past, "lease_until": past}}
    )
    second = await service.create(
        request.model_copy(update={"request_id": uuid4().hex})
    )
    assert (await service.get(first["id"]))["status"] == "expired"
    await db.file_jobs.update_one(
        {"_id": second["id"]}, {"$set": {"status": "succeeded"}}
    )
    state = await service.overview()
    assert state["reserved"] == 0 and state["used"] == full
    assert (await service.overview())["used"] == full


async def test_private_transfer_with_real_async_storage_client(db, policy, setup):
    """通过真实异步客户端连接本机 HTTP 替身，核对条件上传和分块回读。"""
    await ensure_indexes(db)
    _, storage, _ = setup
    policy.config.quota_bytes = 4 * 1024 * 1024
    service = Uploads(db, policy, "person")
    file = FileUpload(
        name="大文件.txt",
        mime_type="text/plain",
        size=3 * 1024 * 1024,
        request_id=uuid4().hex,
    )
    intent = await service.create(file)
    seen = []
    data = {}

    async def handle(request):
        """仅接受当前意图的私有键，验证 HTTP 实际交付的长度和条件头。"""
        assert request.path.startswith("/private/files-private/" + intent["id"] + "/")
        seen.append(request.method)
        headers = {"ETag": '"fixture"'}
        if request.method == "PUT":
            assert request.headers["If-None-Match"] == "*"
            assert (
                request.content_length == file.size
                and request.content_type == "text/plain"
            )
            data[request.path] = await request.read()
            return web.Response(headers=headers)
        assert request.path in data
        if request.method == "GET":
            assert request.headers["If-Match"] == '"fixture"'
        return web.Response(
            body=data[request.path], headers=headers, content_type="text/plain"
        )

    async def chunks():
        """按请求块大小推送文本，超过内存阈值时走临时文件。"""
        raw = "文".encode() * (1024 * 1024)
        for i in range(0, len(raw), 256 * 1024):
            yield raw[i : i + 256 * 1024]

    local = web.Application(client_max_size=4 * 1024 * 1024)
    local.router.add_route("*", "/{key:.*}", handle)
    async with (
        TestServer(local, host="127.0.0.1") as server,
        Session().client(
            "s3",
            endpoint_url=str(server.make_url("")).rstrip("/"),
            aws_access_key_id="local",
            aws_secret_access_key="local",
            region_name="test",
        ) as client,
    ):
        await service.receive(intent["id"], chunks(), client)
        confirmed = await service.complete(intent["id"], client)
        assert confirmed["status"] == "succeeded"
        assert (await service.overview())["used"] == file.size
        assert seen == ["PUT", "HEAD", "GET", "HEAD"]
    assert not storage.puts


async def test_reserved_put_lost_response_must_recheck_before_retry(db, policy, monkeypatch):
    """存储接收字节后返回 503 时，只允许重新查空、读回核验，不能自动覆盖。"""
    await ensure_indexes(db)
    policy.config.create_mode = "reserved"
    service = Uploads(db, policy, "alice")
    task = await service.create(FileUpload(name="验收.txt", size=3, mime_type="text/plain", request_id=uuid4().hex))
    seen, saved = [], {}

    async def handle(request):
        """模拟对象已落地、成功应答丢失的服务端。"""
        assert request.path.startswith("/private/files-private/" + task["id"] + "/allocated/")
        seen.append(request.method)
        if request.method == "PUT":
            saved[request.path] = await request.read()
            return web.Response(status=503)
        if request.path not in saved:
            return web.Response(status=404)
        return web.Response(body=saved[request.path], headers={"ETag": '"test"'}, content_type="text/plain")

    async def chunks():
        """重投相同内容。"""
        yield b"abc"

    app_stub = web.Application()
    app_stub.router.add_route("*", "/{key:.*}", handle)
    async with TestServer(app_stub, host="127.0.0.1") as server:
        monkeypatch.setattr(cos, "cos_session", Session())
        monkeypatch.setattr(cos, "cos_config", {
            "endpoint_url": str(server.make_url("")).rstrip("/"), "region_name": "test",
            "aws_access_key_id": "local", "aws_secret_access_key": "local",
        })
        request = SimpleNamespace(stream=chunks)
        with pytest.raises(ApiException):
            await api.upload_body(task["id"], request, service)
        assert seen == ["HEAD", "PUT"]
        await api.upload_body(task["id"], request, service)
        await api.upload_complete(task["id"], service)
        assert seen == ["HEAD", "PUT", "HEAD", "HEAD", "GET", "HEAD"]
        assert (await service.get(task["id"]))["status"] == "succeeded"
        assert (await service.overview())["used"] == 3


async def test_registered_routes_ticket_range_and_revocation(
    db, policy, setup, monkeypatch
):
    es, storage, run = setup
    await run("inventory", prefix="content_resource/")
    await run("references", scope="article")
    user = SimpleNamespace(
        id="alice", is_system=True, authorization_version=1, credential_version=1
    )
    context = AuthContext(user=user, session=SimpleNamespace(id="sessionA"), claims={})

    async def authenticate(token):
        if token != "viewer":
            raise UnauthorizedException()
        return context

    async def verify(claims):
        assert claims["sid"] == "sessionA"
        return context

    @asynccontextmanager
    async def client():
        yield storage

    monkeypatch.setattr(auth, "authenticate_access_token", authenticate)
    monkeypatch.setattr(content, "verify_login_session", verify)
    monkeypatch.setattr(content, "get_cos_client", client)
    monkeypatch.setattr(api, "get_cos_client", client)
    monkeypatch.setattr(api, "get_es", lambda: es)
    monkeypatch.setattr(api, "policy", lambda: policy)
    monkeypatch.setattr(api, "FileSettings", lambda: policy.config)
    monkeypatch.setattr(mongodb, "mongodb_db", db)
    prefix = settings.API_V1_STR + "/files"
    headers = {"Authorization": "Bearer viewer"}
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="https://test"
    ) as web:
        assert (await web.post(prefix + "/search", json={})).json()["code"] != 0
        result = (await web.post(prefix + "/search", json={}, headers=headers)).json()[
            "data"
        ]
        assert len(result["items"]) == 1 and KEY not in str(result)
        ref = result["items"][0]["reference"]["id"]
        entry = prefix + "/references/" + ref + "/access"
        denied = await web.post(entry, json={"purpose": "preview"}, headers={**headers, "Origin": "https://test.evil"})
        assert "set-cookie" not in denied.headers
        grant = await web.post(entry, json={"purpose": "preview"}, headers={**headers, "Origin": "https://test:8010"})
        assert grant.headers["access-control-allow-origin"] == "https://test:8010"
        assert grant.headers["access-control-allow-credentials"] == "true"
        assert "Origin" in grant.headers["vary"]
        path = settings.API_V1_STR + grant.json()["data"]["path"]
        assert "httponly" in grant.headers["set-cookie"].lower()
        assert (await web.get(path.replace("preview", "download"))).status_code == 404
        segment = await web.get(path, headers={"Range": "bytes=3-7"})
        assert segment.status_code == 206 and segment.content == storage.raw[3:8]
        assert (
            await web.get(path, headers={"Range": "bytes=999999-"})
        ).status_code == 416
        assert (
            await web.get(path.replace("preview", "thumbnail"), headers=headers)
        ).content.startswith(b"\xff\xd8")
        from hashlib import sha256
        batch_request = {"owner_type": "article", "owners": [{
            "owner_id": "a", "version": sha256(es.rows["article"]["a"]["safe_raw_content"].encode()).hexdigest(),
        }]}
        query = prefix + "/references/owners"
        policy.config.read_mode = "managed"
        policy.config.read_sources = "post,article"
        policy.config.read_users = "other-user"
        disabled = await web.post(query, json=batch_request, headers=headers)
        assert disabled.json()["data"]["mode"] == "legacy" and "set-cookie" not in disabled.headers
        policy.config.read_users = "alice"
        policy.config.read_mode = "compare"
        browser = {**headers, "Origin": "https://test:8010"}
        compared = await web.post(query, json=batch_request, headers=browser)
        assert compared.headers["access-control-allow-origin"] == browser["Origin"]
        assert compared.headers["access-control-allow-credentials"] == "true"
        assert "Origin" in compared.headers["vary"]
        other = await web.post(query, json=batch_request, headers={**headers, "Origin": "https://test.evil"})
        assert other.headers.get("access-control-allow-origin") != "https://test.evil"
        assert "set-cookie" not in other.headers
        assert len(compared.json()["data"]["items"]) == 3 and "set-cookie" not in compared.headers
        stale = await web.post(query, json={**batch_request, "owners": [{"owner_id": "a", "version": "old"}]}, headers=headers)
        assert [r["reference"]["role"] for r in stale.json()["data"]["items"]] == ["cover"]
        policy.config.read_mode = "managed"
        listed = await web.post(query, json={**batch_request, "preview": False}, headers=browser)
        assert listed.headers["access-control-allow-origin"] == browser["Origin"]
        assert listed.json()["data"]["ticket"] is None and "set-cookie" not in listed.headers
        resolved = await web.post(query, json=batch_request, headers=browser)
        assert resolved.headers["access-control-allow-origin"] == browser["Origin"]
        result = resolved.json()["data"]
        assert len(result["items"]) == 3 and KEY not in str(result)
        assert "httponly" in resolved.headers["set-cookie"].lower()
        batch_path = settings.API_V1_STR + result["ticket"]["path"]
        for item in result["items"]:
            target = batch_path + "/" + item["reference"]["id"] + "/preview"
            assert (await web.get(target, headers={"Range": "bytes=1-4"})).content == storage.raw[1:5]
            assert (await web.get(target.replace("preview", "download"))).status_code == 404
        assert (await web.get(batch_path + "/" + "a" * 32 + "/preview")).status_code == 404
        renewed = await web.post(query, json=batch_request, headers=headers)
        assert renewed.json()["data"]["ticket"]["path"] == result["ticket"]["path"]
        assert renewed.headers["set-cookie"] != resolved.headers["set-cookie"]
        user.authorization_version += 1
        assert (await web.get(target)).status_code == 404
        assert (await web.get(path)).status_code == 404
        assert (await web.get(prefix + "/maintenance/summary", headers=headers)).json()[
            "data"
        ]["objects"]["available"]["count"] == 1
        init = await web.post(
            prefix + "/uploads",
            headers=headers,
            json={
                "name": "abc.png",
                "request_id": uuid4().hex,
                "size": len(storage.raw),
            },
        )
        task = prefix + "/uploads/" + init.json()["data"]["id"]
        assert (
            await web.put(task + "/content", headers=headers, content=storage.raw)
        ).json()["code"] == 0
        assert (await web.post(task + "/complete", headers=headers)).json()["data"][
            "status"
        ] == "succeeded"


@pytest.mark.parametrize("mode", ["image", "pdf", "corrupted", "reserved"])
async def test_private_previews_apply_limit_idempotence_and_loss_of_access(db, policy, setup, mode):
    """独立私有派生文件不计入公开目录。版本、来源权限和派生字节必须同时有效。"""
    import filetype

    from app.service.files.previews import derive, cached_preview

    if mode == "reserved":
        policy.config.create_mode = "reserved"

    es, storage, run = setup
    if mode == "pdf":
        pymupdf = pytest.importorskip("pymupdf")
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((30, 45), "Sample first page")
            pdf.new_page().insert_text((30, 45), "Sample second page")
            raw = pdf.tobytes()
        storage.objects = {"content_resource/demo.pdf": raw}
        storage.types = {"content_resource/demo.pdf": "application/pdf"}
        es.rows["article"]["a"] = {"uuid": "a", "nsfw": False,
                                    "safe_raw_content": '<a download href="https://file.test/old/content_resource/demo.pdf">下载</a>'}
    await run("inventory", prefix="content_resource/")
    await run("verify", prefix="content_resource/", tier="sha256", max_bytes=1048576)
    await run("references", scope="article")
    source = await db.files.find_one({"policy_domain": "legacy"})
    args = SimpleNamespace(mode="dry_run", prefix="content_resource/", ids=[source["_id"]],
                           plan="", max_bytes=1, max_objects=2, seconds=60)
    assert (await derive(db, storage, policy, args))["status"] == "partial"
    args.max_bytes = 1048576
    preview = await derive(db, storage, policy, args)
    assert preview["counters"]["selected"] == 1 and not storage.puts
    args.mode = "apply"
    with pytest.raises(ValueError):
        await derive(db, storage, policy, args)
    policy.config.derived_previews = True
    with pytest.raises(ValueError):
        await derive(db, storage, policy, args)
    args.plan = preview["plan"]
    if mode == "corrupted":
        storage.objects[KEY] = b"x" * len(storage.raw)
        assert (await derive(db, storage, policy, args))["counters"]["review"] == 1
        assert not storage.puts
        assert not await db.files.find_one({"policy_domain": "derived"})
        return
    assert (await derive(db, storage, policy, args))["counters"]["published"] == 1
    assert (await derive(db, storage, policy, args))["counters"]["reused"] == 1
    assert storage.puts == 1
    source = await db.files.find_one({"_id": source["_id"]})
    derived = await db.files.find_one({"_id": source["preview_id"]})
    assert ("/allocated/" in derived["storage"]["key"]) == (mode == "reserved")
    assert derived["policy_domain"] == "derived" and derived["storage"]["bucket"] == "private"
    assert (await summary(db))["objects"]["available"]["count"] == 1
    jpeg = await cached_preview(db, storage, policy, source)
    assert filetype.guess_mime(jpeg) == "image/jpeg"
    assert b"Sample second page" not in jpeg
    assert not await cached_preview(db, storage, policy, {**source, "status": "quarantined"})
    assert not await cached_preview(db, storage, policy, {**source, "sha256": "a" * 64})
    user = SimpleNamespace(id="user", is_system=False)
    view = Reader(db, es, policy, user, [CATALOG, PREVIEW, "operation:content:article:read"])
    ref = await db.file_references.find_one({"file_id": source["_id"]})
    _, actual = await view.access(ref["_id"], "preview")
    assert actual["_id"] == source["_id"]
    with pytest.raises(NotFoundException):
        await view.detail(derived["_id"])
    es.rows["article"].clear()
    with pytest.raises(NotFoundException):
        await view.access(ref["_id"], "preview")
    storage.objects[derived["storage"]["key"]] = b"z" * len(jpeg)
    assert not await cached_preview(db, storage, policy, source)
