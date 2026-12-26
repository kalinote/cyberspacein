"""用实际 SDK 与隔离目录验证运行授权、分片、确认前后崩溃和旧图兼容。"""

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import runpy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.exceptions import BadRequestException, ForbiddenException
from app.schemas.action.sdk import SDKFilesRequest
from app.schemas.constants import LOCAL_BACKEND
from app.service.files import graph, ingest, recovery
from app.service.files.maintenance import measure
from app.service.files.catalog import ensure_indexes
from app.service.files.policy import digest
from app.service.files.sync import settle
from test_file_catalog import db as db, policy as policy, setup as setup

SDK = runpy.run_path(str(Path(__file__).resolve().parents[3] / "base_components_sdk/csi_base_component_sdk/files.py"))


def chain():
    """模拟一条已绑定本地制品的生产、透传、消费链。"""
    nodes = []
    for name, cid in [("produce", graph.MEDIA), ("embed", graph.EMBED), ("store", graph.VERIFY)]:
        release = {"component_id": cid, "sha256": digest(cid), "environment": "stable"}
        config = {"component_ids": [cid], "execution_backends": {cid: LOCAL_BACKEND}, "local_releases": {cid: release}}
        nodes.append(SimpleNamespace(
            id=name, execution=SimpleNamespace(config={"component": config}), definition_id=cid, instance_config={},
        ))
    edges = [SimpleNamespace(source=src, target=dst, data_type="reference") for src, dst in [
        ("produce", "embed"), ("embed", "store")
    ]]
    return nodes, edges


@pytest.fixture
def release(tmp_path, policy, monkeypatch):
    """文件权限只在登记的版本和测试环境下可用。"""
    approved = tmp_path / "profile.json"
    approved.write_text(json.dumps({
        "protocol": graph.PROTOCOL, "environment": "stable", "binding": digest(["https://file.test", "old"]),
        "components": {cid: digest(cid) for cid in [graph.MEDIA, graph.HTML, graph.EMBED, graph.VERIFY]},
    }), encoding="utf-8")
    policy.config.sdk_mode = "required"
    policy.config.sdk_revisions = "selected"
    policy.config.sdk_release_file = str(approved)
    monkeypatch.setattr(graph, "policy", lambda: policy)
    monkeypatch.setattr(ingest, "policy", lambda: policy)
    return policy


@pytest.mark.parametrize("revision", [None, "any-revision"])
def test_global_registration(release, revision):
    """普通行动和修订均可登记，调试、混用环境和无授权的强制模式不参与。"""
    release.config.sdk_revisions = "*"
    nodes, edges = chain()
    config = nodes[0].execution.config["component"]
    graph.freeze_files(nodes, edges, revision)
    assert "files" not in config
    release.config.sdk_mode = "shadow"
    graph.freeze_files(nodes, edges, revision, debug=True)
    assert "files" not in config
    graph.freeze_files(nodes, edges, revision)
    assert config["files"]["forward"]
    assert nodes[-1].execution.config["component"]["files"]["upstream"] == ["produce"]
    nodes, edges = chain()
    config = nodes[0].execution.config["component"]
    config["local_releases"][graph.MEDIA]["sha256"] = "a" * 64
    graph.freeze_files(nodes, edges, revision)
    assert all("files" not in n.execution.config["component"] for n in nodes)


def test_freeze_per_release_and_branch(release):
    """旧图和调试不分配权限，混合出边禁止流转，失配制品不能强制启用。"""
    nodes, edges = chain()
    config = nodes[0].execution.config["component"]
    graph.freeze_files(nodes, edges, "legacy")
    graph.freeze_files(nodes, edges, "selected", debug=True)
    assert "files" not in config
    edges.append(SimpleNamespace(source="produce", target="export", data_type="reference"))
    with pytest.raises(ValueError, match="混合"):
        graph.freeze_files(nodes, edges, "selected")
    release.config.sdk_mode = "shadow"
    graph.freeze_files(nodes, edges, "selected")
    assert not config["files"]["forward"] and not config["files"]["terminals"]
    nodes, edges = chain()
    release.config.sdk_mode = "required"
    nodes[1].execution.config["component"]["local_releases"][graph.EMBED]["sha256"] = "a" * 64
    with pytest.raises(ValueError, match="未通过"):
        graph.freeze_files(nodes, edges, "selected")
    nodes, edges = chain()
    nodes[0].execution.config["component"]["component_ids"] = [graph.STORAGE]
    nodes[0].instance_config = {"target": {"value": "mongodb"}, "target_name": "file_jobs"}
    with pytest.raises(ValueError, match="内部集合"):
        graph.freeze_files(nodes, edges, "legacy")


def test_unified_scope_freezes_only_media(release):
    """新版 HTML 只做分析，文件权限、范围开关和最终回执取自媒体节点。"""
    path = Path(release.config.sdk_release_file)
    profile = json.loads(path.read_text(encoding="utf-8"))
    profile["media_layers"] = sorted(graph.MEDIA_SCOPES.values())
    path.write_text(json.dumps(profile), encoding="utf-8")
    nodes, edges = chain()
    html = deepcopy(nodes[0])
    html.id, html.definition_id = "html", graph.HTML
    config = html.execution.config["component"]
    config.update(component_ids=[graph.HTML], execution_backends={graph.HTML: LOCAL_BACKEND},
                  local_releases={graph.HTML: {"component_id": graph.HTML, "environment": "stable",
                                               "sha256": digest(graph.HTML)}})
    nodes[0].instance_config = {"process_cover": {"value": False}, "process_attachments": False}
    graph.freeze_files([html, *nodes], [SimpleNamespace(source="html", target="produce", data_type="reference"),
                                       *edges], "selected")
    assert "files" not in config
    assert nodes[0].execution.config["component"]["files"]["layers"] == ["collected_html"]
    assert nodes[2].execution.config["component"]["files"]["upstream_layers"] == ["collected_html"]


@pytest.fixture
async def pipeline(db, setup, release, request):
    """在双端真实协议实现之间仅替换传输、对象存储和 ES。

    Args:
        db: 每个测试独占本机隔离数据库。
        setup: 只允许内存读写的存储和索引。
        release: 显式绑定的测试制品及环境。
        request: 可选择生产全量登记或指定修订的强制确认方式。
    """
    await ensure_indexes(db)
    es, storage, _ = setup
    es.versions = {}
    original = es.mget

    async def versioned(index, ids, **kwargs):
        """返回实际 ES 批量查询所带的乐观锁条件。"""
        result = await original(index, ids, **kwargs)
        for item in result["docs"]:
            if item["found"]:
                item.update(_index=index, _primary_term=1, _seq_no=es.versions.get(item["_id"], 1))
        return result

    es.mget = versioned
    nodes, edges = chain()
    if getattr(request, "param", None) in ("unified", "unified_shadow"):
        path = Path(release.config.sdk_release_file)
        profile = json.loads(path.read_text(encoding="utf-8"))
        profile["media_layers"] = sorted(graph.MEDIA_SCOPES.values())
        path.write_text(json.dumps(profile), encoding="utf-8")
    if getattr(request, "param", None) in ("shadow", "unified_shadow"):
        release.config.sdk_mode = "shadow"
        release.config.sdk_revisions = "*"
        graph.freeze_files(nodes, edges, None)
    else:
        graph.freeze_files(nodes, edges, "selected")
    state = SimpleNamespace(es=es, storage=storage, nodes=nodes, calls=[])
    loop = asyncio.get_running_loop()
    for node in nodes:
        config = node.execution.config["component"]
        local = config["local_releases"][node.definition_id]
        run = SimpleNamespace(
            id="run-" + node.id, action_id="one", attempt=1, execution_backend=LOCAL_BACKEND,
            component_id=node.definition_id, file_access=config["files"], local_release=local,
        )
        service = ingest.Ingest(db, es, release, run, AsyncMock(), storage)

        def exchange(op, data, service=service):
            """在 SDK 的工作线程和测试事件循环之间传递 JSON 契约。"""
            state.calls.append((op, deepcopy(data)))
            request = SDKFilesRequest.model_validate(json.loads(json.dumps(data)))
            return asyncio.run_coroutine_threadsafe(service.execute(op, request), loop).result(10)

        channel = SDK["FileChannel"](
            graph.capabilities(run), exchange=exchange, attempt=1, check=lambda: None
        )
        setattr(state, node.id, channel)
        setattr(state, node.id + "_service", service)
    return state


async def test_attempt_frozen_action_and_minimal_scopes(pipeline, monkeypatch):
    """登记与确认互斥，令牌、活动运行及冻结行动缺一不可。"""
    run = pipeline.produce_service.run
    assert graph.file_token_options(pipeline.embed_service.run) == {}
    options = graph.file_token_options(run)
    assert set(options["file_scopes"]) == {"sdk:files:register", "sdk:files:receipts"}
    assert graph.file_token_options(pipeline.store_service.run)["file_attempt"] == 1
    context = SimpleNamespace(
        claims={"file_attempt": 1}, scopes=options["file_scopes"],
        component_run_id=run.id, node_instance_id="n", action_id=run.action_id,
    )
    node = SimpleNamespace(node_id="produce", definition_id=graph.MEDIA)
    action = SimpleNamespace(execution_plan_snapshot=SimpleNamespace(nodes=pipeline.nodes))
    for model, value in [
        ("ComponentRunModel", run), ("ActionInstanceNodeModel", node), ("ActionInstanceModel", action)
    ]:
        monkeypatch.setattr(ingest, model, SimpleNamespace(find_one=AsyncMock(return_value=value)))
    assert await ingest.authorize(context, 1, "resolve") == run
    query = ingest.ComponentRunModel.find_one.await_args.args[0]
    assert query["status"] == "running" and "$gt" in query["lease_expires_at"]
    for attempt, operation in [(2, "register"), (1, "commit")]:
        with pytest.raises(ForbiddenException):
            await ingest.authorize(context, attempt, operation)
    action.execution_plan_snapshot.nodes = []
    with pytest.raises(ForbiddenException):
        await ingest.authorize(context, 1, "status")
    run.local_release = {}
    with pytest.raises(ValueError):
        graph.file_token_options(run)


async def media(pipeline, *, owner="m", parts=2):
    """通过上传意图和并列槽位生成可信的媒体清单。"""
    storage = pipeline.storage
    checksum = sha256(storage.raw).hexdigest()
    key = f"media_resource/{checksum[:2]}/{checksum}"
    url = "https://file.test/old/" + key
    item = {"status": "stored", "storage_key": key, "stored_url": url, "sha256": checksum, "size": len(storage.raw)}
    row = {"entity_type": "post", "uuid": owner, "content": "不可出现在文件协议里的正文", "media_resources": [item] * parts}
    info, reused = await asyncio.to_thread(
        pipeline.produce.plan_object, row, "attachments", key, len(storage.raw), checksum, "image/png",
        source="https://example.test/resource?signature=private"
    )
    assert reused == (key in storage.objects)
    storage.objects[key] = storage.raw
    pipeline.produce.max_items = 1
    await asyncio.to_thread(pipeline.produce.publish, row, "attachments", [info] * parts, forward=True)
    tokens = row.pop("_csi_files")["manifests"]
    assert len(tokens) == 1 and tokens[0]["count"] == parts
    return row, tokens


@pytest.mark.parametrize("pipeline", ["unified", "unified_shadow"], indirect=True)
async def test_unified_body_and_cover_receipt(db, pipeline):
    """正文与封面共享一个历史格式的对象，最终登记两个引用且上传意图不跨层复用。"""
    channel = pipeline.produce
    raw = pipeline.storage.raw
    sha = sha256(raw).hexdigest()
    key = f"content_resource/{sha}.png"
    url = "https://file.test/old/" + key
    row = {"entity_type": "article", "uuid": "new-article", "safe_raw_content": f'<img src="{url}">', "cover_image": url}
    info, reuse = await asyncio.to_thread(channel.plan_object, row, "cover", key, len(raw), sha, "image/png")
    assert not reuse
    pipeline.storage.objects[key] = raw
    copied = {k: v for k, v in info.items() if k != "intent_id"}
    await asyncio.to_thread(channel.publish, row, "collected_html", [{**copied, "existing": True}], forward=True)
    await asyncio.to_thread(channel.publish, row, "cover", [info], forward=True)
    tokens = row.pop("_csi_files")["manifests"]
    assert [item["layer"] for item in tokens] == ["collected_html", "cover"]
    if channel.required:
        missing = await asyncio.to_thread(pipeline.store.prepare_references, [SDK["describe_entity"](row, tokens[:1])])
        assert missing[0]["status"] == "conflict"
    prepare = await asyncio.to_thread(pipeline.store.prepare_references, [SDK["describe_entity"](row, tokens)])
    assert prepare[0]["status"] == "prepared"
    pipeline.es.rows["article"]["new-article"] = row
    ack = {"receipt_id": prepare[0]["receipt_id"], "seq_no": 1, "primary_term": 1}
    result = await asyncio.to_thread(pipeline.store.commit_references, [ack])
    assert result[0]["status"] == "committed"
    refs = await db.file_references.find({"file_id": {"$ne": None}}).to_list(None)
    assert sorted(r["layer"] for r in refs) == ["collected_html", "cover"]
    assert len({r["file_id"] for r in refs}) == 1
    assert await db.files.count_documents({}) == 1


@pytest.mark.parametrize("pipeline", ["shadow", "required"], indirect=True)
async def test_full_receipt_replay_and_no_body_disclosure(db, pipeline):
    """先落持久回执，确认时复查 ES，重投不能多写业务行或生成重复引用。"""
    row, tokens = await media(pipeline)
    description = SDK["describe_entity"](row, tokens)
    prepare = await asyncio.to_thread(pipeline.store.prepare_references, [description])
    receipt = prepare[0]["receipt_id"]
    assert prepare[0]["status"] == "prepared" and prepare[0]["expected"]["create"]
    assert await db.file_sync_heads.count_documents({}) == 0
    assert await db.files.count_documents({}) == 1
    result = await asyncio.to_thread(pipeline.store.commit_references, [{"receipt_id": receipt}])
    assert result[0]["status"] == "prepared"
    pipeline.es.rows["post"]["m"] = {**row, "update_at": "new"}
    ack = {"receipt_id": receipt, "seq_no": 1, "primary_term": 1}
    result = await asyncio.to_thread(pipeline.store.commit_references, [ack])
    assert result[0]["status"] == "committed"
    result = await asyncio.to_thread(pipeline.store.commit_references, [ack])
    assert result[0]["status"] == "duplicate"
    result = await asyncio.to_thread(pipeline.store.prepare_references, [description])
    assert result[0]["status"] == "already_committed"
    assert await db.file_references.count_documents({"file_id": {"$ne": None}}) == 2
    assert (await db.file_sync_heads.find_one({}))["count"] == 2
    second = SDK["describe_entity"]({**row, "content": "另一篇正文"}, tokens)
    result = await asyncio.to_thread(pipeline.store.prepare_references, [second])
    assert result[0]["status"] == "prepared" and result[0]["expected"]["seq_no"] == 1
    assert result[0]["receipt_id"] != receipt
    pipeline.es.rows["post"]["m"]["content"] = "新版本"
    pipeline.es.versions["m"] = 2
    stale = await asyncio.to_thread(pipeline.store.prepare_references, [description])
    assert stale[0]["status"] == "superseded" and stale[0]["receipt_id"] == receipt
    raw = str(pipeline.calls) + str(await db.file_jobs.find({}).to_list(None))
    assert "不可出现在" not in raw and "signature=private" not in raw


async def test_crash_before_commit_and_changed_version(db, pipeline, release):
    """写入后失联可离线补确认，来源内容或索引身份变化不能复活旧引用。"""
    for key in ["stored", "newer", "other-index"]:
        row, tokens = await media(pipeline, owner=key)
        result = await asyncio.to_thread(pipeline.store.prepare_references, [SDK["describe_entity"](row, tokens)])
        job = await db.file_jobs.find_one({"receipt_id": result[0]["receipt_id"]})
        pipeline.es.rows["post"][key] = row if key != "newer" else {**row, "content": "已修改"}
        if key == "other-index":
            pipeline.es.index_id = "index-B"
        resolved = await settle(db, pipeline.es, release, job)
        assert resolved["status"] == ("committed" if key == "stored" else "superseded")
    assert await db.file_sync_heads.count_documents({}) == 1


@pytest.mark.parametrize("reason", ["scope", "field", "missing", "partial", "expired", "changed", "action"])
async def test_manifest_not_reusable_outside_owner_and_run(db, pipeline, reason):
    """不完整、跨来源、跨行动和过期句柄均不能激活。"""
    row, tokens = await media(pipeline)
    query = {"kind": "file_manifest", "part": 1}
    if reason == "scope":
        row["uuid"] = "another"
    elif reason == "field":
        row["media_resources"] = []
    elif reason == "missing":
        tokens = []
    elif reason == "partial":
        await db.file_jobs.delete_one(query)
    elif reason == "expired":
        await db.file_jobs.update_one(query, {"$set": {"expires_at": datetime.now(timezone.utc) - timedelta(hours=1)}})
    elif reason == "changed":
        tokens[0]["digest"] = "0" * 64
    else:
        pipeline.store_service.run.action_id = "unrelated"
    result = await asyncio.to_thread(pipeline.store.prepare_references, [SDK["describe_entity"](row, tokens)])
    assert result[0]["status"] == "conflict"
    assert not await db.file_sync_heads.find_one({})


async def test_request_collision_empty_and_metadata_only(db, pipeline):
    """显式空结果有回执但无虚构文件。相同请求键与不同内容必须冲突。"""
    empty = {"uuid": "z", "entity_type": "post", "media_resources": []}
    await asyncio.to_thread(pipeline.produce.publish, empty, "attachments", [], forward=True)
    assert empty["_csi_files"]["manifests"][0]["count"] == 0
    op, data = pipeline.calls[-1]
    initial = SDKFilesRequest.model_validate(data)
    complete = await pipeline.produce_service.execute(op, initial)
    assert complete["items"][0]["status"] == "recorded"
    initial.items[0]["status"] = "metadata_only"
    with pytest.raises(BadRequestException):
        await pipeline.produce_service.execute(op, initial)
    assert await db.files.count_documents({}) == 0
    assert not pipeline.storage.reads


async def test_online_recovery_budget_and_repeat(db, pipeline, release):
    """补偿执行器只确认已写成功的回执，限额、过期租约与重复领取均受控。"""
    row, tokens = await media(pipeline)
    result = await asyncio.to_thread(pipeline.store.prepare_references, [SDK["describe_entity"](row, tokens)])
    receipt = result[0]["receipt_id"]
    assert await measure(db, "pending", datetime.now(timezone.utc)) == 1
    pipeline.es.rows["post"]["m"] = row
    args = (db, pipeline.es, pipeline.storage, release)
    limits = {"limit": 2, "seconds": 60, "age": 60}
    now = datetime.now(timezone.utc)
    await db.file_jobs.update_one(
        {"receipt_id": receipt},
        {"$set": {"updated_at": now - timedelta(minutes=2), "lease_until": now + timedelta(minutes=2)}},
    )
    assert not (await recovery.recover(*args, write=False, **limits))["recovery"]["file_ingest"]
    await db.file_jobs.update_one({"receipt_id": receipt}, {"$set": {"lease_until": now - timedelta(seconds=1)}})
    assert (await recovery.recover(*args, write=False, **limits))["recovery"]["file_ingest"] == 1
    assert not await db.file_sync_heads.find_one({})
    result = await recovery.recover(*args, write=True, **limits)
    assert result["recovery"] == {"checked": 1, "committed": 1}
    assert not (await recovery.recover(*args, write=True, **limits))["recovery"]
    assert await measure(db, "pending", datetime.now(timezone.utc)) == 0
    assert not await db.file_jobs.find_one({"recovery_owner": {"$exists": True}})


async def test_backend_save_conflicts_and_repair(db, setup, release, monkeypatch):
    """正文修订冲突不移动指针，已成功的修订通过权威来源和对象头补齐。"""
    await ensure_indexes(db)
    es, storage, _ = setup
    release.config.write_sync = True
    monkeypatch.setattr(recovery, "policy", lambda: release)
    monkeypatch.setattr(recovery, "get_mongodb", lambda: db)
    monkeypatch.setattr(recovery, "get_es", lambda: es)
    job = await recovery.before_save("edit", "article:a", "v2")
    stale = await recovery.before_save("edit", "article:a", "other")
    row = {"_id": "article:a", "version": "v2", "content": es.rows["article"]["a"]["safe_raw_content"]}
    await db.safe_content_edits.insert_one(row)
    await recovery.after_save(stale)
    assert not await db.file_sync_heads.find_one({})
    await recovery.after_save(job)
    stored = await db.file_jobs.find_one({"_id": job["_id"]})
    assert stored["status"] == "pending_reconcile"
    assert await recovery.confirm_source(db, es, release, stored, client=storage) == "committed"
    assert not storage.reads
    assert await db.file_references.count_documents({"file_id": {"$ne": None}}) == 2
    assert (await db.file_sync_heads.find_one({}))["layer"] == "edited_html"


async def test_orphan_upload_intent_is_not_a_receipt(db, pipeline, release):
    """孤立上传仅核验实际对象，不能凭上传意图直接创建引用或成功回执。"""
    payload = pipeline.storage.raw
    sha = sha256(payload).hexdigest()
    key = f"media_resource/{sha[:2]}/{sha}"
    row = {"entity_type": "post", "uuid": "post"}
    await asyncio.to_thread(pipeline.produce.plan_object, row, "attachments", key, len(payload), sha, "image/png")
    pipeline.storage.objects[key] = payload
    await db.file_jobs.update_one({"kind": "file_intent"}, {"$set": {"updated_at": datetime.now(timezone.utc) - timedelta(hours=1)}})
    assert await measure(db, "unresolved_intents", datetime.now(timezone.utc)) == 1
    result = await recovery.recover(db, pipeline.es, pipeline.storage, release, write=True, limit=1, seconds=15)
    assert result["recovery"]["observed"] == 1
    assert await db.files.count_documents({}) == 1 and not await db.file_references.find_one({})
    assert not await db.file_jobs.find_one({"kind": "file_ingest"})


async def test_detach_only_one_edited_slot_and_keep_object(db, setup, release, monkeypatch):
    """只有拥有原文编辑和文件权限的当前用户可移除人工版本的指定位置。"""
    from app.core.exceptions import ApiException
    from app.service import safe_content
    from app.service.files import reading
    from app.service.files.reader import Reader, CATALOG

    release.config.write_sync = True
    es, storage, run = setup
    es.get = AsyncMock(return_value={"_source": es.rows["article"]["a"]})
    await run("inventory", prefix="content_resource/")
    await run("references", scope="article")
    for service in [safe_content, recovery]:
        monkeypatch.setattr(service, "get_mongodb", lambda: db)
        monkeypatch.setattr(service, "get_es", lambda: es)
    monkeypatch.setattr(recovery, "policy", lambda: release)
    original = es.rows["article"]["a"]["safe_raw_content"]
    version = "8" * 32
    await db.safe_content_edits.insert_one({"_id": "article:a", "version": version, "content": original})
    await run("references", scope="edit")
    ref = await db.file_references.find_one({"layer": "edited_html", "position": 1})
    user = SimpleNamespace(id="author", is_system=False)
    reader = Reader(db, es, release, user, {CATALOG, reading.DETACH, "operation:content:article:read"})
    with pytest.raises(ForbiddenException):
        await reading.detach(reader, ref["_id"], version)
    reader.permissions.add("operation:content:article:update")
    with pytest.raises(ApiException):
        await reading.detach(reader, ref["_id"], "f" * 32)
    result = await reading.detach(reader, ref["_id"], version)
    assert result.code == 0 and result.data["removed"]
    row = await db.safe_content_edits.find_one({"_id": "article:a"})
    assert row["version"] != version and row["content"] * 2 == original
    assert (await db.file_sync_heads.find_one({"layer": "edited_html"}))["count"] == 1
    assert (await db.file_sync_heads.find_one({"layer": "collected_html"}))["count"] == 2
    assert not await reader.authorized([ref])
    assert not storage.puts and not storage.reads
    assert es.rows["article"]["a"]["safe_raw_content"] == original


@pytest.mark.parametrize("situation", ["normalized", "missing", "access", "limited", "corrupt"])
async def test_check_gaps_needs_independent_storage_evidence(db, policy, setup, situation):
    """必须复查两次并在明确的字节预算内验算真实内容，权限不足不计缺失。"""
    from app.service.files.gaps import check_gaps

    es, storage, run = setup
    payload = storage.raw
    sha = sha256(payload).hexdigest()
    key = f"content_resource/{sha}.jpg"
    if situation != "missing":
        storage.objects[key] = (b"x" * len(payload)) if situation == "corrupt" else payload
    original = f'<img src="https://file.test/old/{key}&w=123&h=234&tp=0">'
    es.rows["article"]["a"] = {"uuid": "a", "safe_raw_content": original * 2}
    await run("inventory", prefix="content_resource/")
    result = await run("references", scope="article")
    assert result["counters"]["reason_not_in_inventory"] == 2
    storage.denied = situation == "access"
    args = SimpleNamespace(scope="article", max_objects=20, seconds=60, mode="dry_run", ids=[],
                           max_bytes=1 if situation == "limited" else 1048576, plan="")
    preview = await check_gaps(db, es, storage, policy, args)
    assert preview["unique"] == 1
    assert not await db.file_references.find_one({"gap_checked_at": {"$exists": True}})
    args.mode = "apply"
    with pytest.raises(ValueError):
        await check_gaps(db, es, storage, policy, args)
    args.plan = preview["plan"]
    await check_gaps(db, es, storage, policy, args)
    assert not await db.file_references.find_one({"file_id": {"$ne": None}})
    await check_gaps(db, es, storage, policy, args)
    if situation == "normalized":
        assert await db.file_references.count_documents({"resolution.sha256": sha}) == 2
        assert (await db.files.find_one({"storage.key": key}))["verification_status"] == "verified"
        again = await run("references", scope="article")
        assert again["counters"]["matched"] == 2
        assert await db.file_references.count_documents({}) == 2
    elif situation == "missing":
        assert await db.file_references.count_documents({"error": "confirmed_missing"}) == 2
        from app.service.files.maintenance import summary

        assert (await summary(db))["signals"]["missing_links"] == 2
        es.rows["article"]["a"]["safe_raw_content"] = ""
        await run("references", scope="article")
        assert (await summary(db))["signals"]["missing_links"] == 0
        es.rows["article"]["a"]["safe_raw_content"] = original * 2
    else:
        assert await db.file_references.count_documents({"error": "not_in_inventory", "file_id": None}) == 2
    assert es.rows["article"]["a"]["safe_raw_content"] == original * 2
    assert not storage.puts


async def test_governance_report_does_not_merge_or_delete(db, setup, policy):
    """重复治理仅列候选，分开核算已校验重复及字节数，分页对账不漏同一组。"""
    from app.service.files.maintenance import summary

    es, storage, run = setup
    sha = sha256(storage.raw).hexdigest()
    storage.objects = {f"content_resource/{sha}.{ext}": storage.raw for ext in ("jpg", "png")}
    url = f"https://file.test/old/content_resource/{sha}.png"
    es.rows["article"]["a"] = {"uuid": "a", "safe_raw_content": f'<img src="{url}">' * 5, "cover_image": url}
    await run("inventory", prefix="content_resource/")
    await run("references", scope="article")
    pending = await run("reconcile", scope="objects", prefix="content_resource/", page_size=1)
    assert pending["counters"]["duplicate_groups_sha256_candidate"] == 1
    assert not pending["counters"].get("duplicate_groups_sha256")
    from app.service.files.duplicates import verify_duplicates

    args = SimpleNamespace(prefix="", max_objects=5, max_bytes=10, seconds=60, mode="dry_run", plan="")
    assert (await verify_duplicates(db, storage, policy, args))["status"] == "partial"
    assert storage.reads == 0
    args.max_bytes = 2048
    result = await verify_duplicates(db, storage, policy, args)
    assert result["counters"]["verified_groups"] == 1
    assert await db.files.count_documents({"verification_status": "verified"}) == 0
    args.mode = "apply"
    with pytest.raises(ValueError):
        await verify_duplicates(db, storage, policy, args)
    args.plan = result["plan"]
    applied = await verify_duplicates(db, storage, policy, args)
    assert applied["counters"]["verified"] == 2
    assert await db.file_jobs.count_documents({"kind": "verified_group", "status": "retained"}) == 1
    checked = await run("reconcile", scope="objects", prefix="content_resource/", page_size=1)
    counters = checked["counters"]
    assert counters["duplicate_groups_sha256"] == 1
    assert counters["duplicate_objects_sha256"] == 2
    assert counters["duplicate_bytes_sha256"] == len(storage.raw) == counters["unassigned_bytes"]
    refs = await run("reconcile", scope="references", page_size=2)
    assert refs["pages"] == 3 and refs["counters"]["archive_available"] == 6
    report = await summary(db)
    assert report["verification"]["verified"] == {"count": 2, "bytes": 2 * len(storage.raw)}
    assert checked["id"] in {item["id"] for item in report["completed_scopes"]}
    assert pending["id"] not in {item["id"] for item in report["completed_scopes"]}
    assert await db.files.count_documents({"current": True}) == 2 and not storage.puts


async def test_real_file_token_route_scope_retry_and_lease(db, pipeline, monkeypatch):
    """通过已注册的 HTTP 路由验证令牌、运行归属、尝试次数及撤销后的拒绝行为。"""
    from httpx import ASGITransport, AsyncClient

    from app.core.config import settings
    from app.core.security import create_component_token
    from app.db import mongodb
    from app.dependencies import auth
    from app.main import app

    run = pipeline.produce_service.run
    run.status = "running"
    run.node_instance_id = "producer"
    node = SimpleNamespace(node_id="produce", definition_id=graph.MEDIA)
    action = SimpleNamespace(execution_plan_snapshot=SimpleNamespace(nodes=pipeline.nodes))
    now = datetime.now()
    await db.test_runtime.insert_one({
        "_id": run.id, "node_instance_id": run.node_instance_id, "action_id": run.action_id,
        "attempt": 1, "lease_expires_at": now + timedelta(minutes=3), "status": "running",
    })
    await db.test_nodes.insert_one({
        "_id": run.node_instance_id, "action_id": run.action_id, "node_id": node.node_id, "status": "running",
    })

    async def get_run(criteria):
        """在隔离数据库执行认证及二次授权的实际查询条件。"""
        return run if await db.test_runtime.find_one(criteria) else None

    async def get_node(criteria):
        """在隔离数据库检查原行动节点是否有效。"""
        return node if await db.test_nodes.find_one(criteria) else None

    for module in (ingest, auth):
        monkeypatch.setattr(module, "ComponentRunModel", SimpleNamespace(find_one=get_run))
        monkeypatch.setattr(module, "ActionInstanceNodeModel", SimpleNamespace(find_one=get_node))
    monkeypatch.setattr(ingest, "ActionInstanceModel", SimpleNamespace(find_one=AsyncMock(return_value=action)))
    monkeypatch.setattr(ingest, "get_es", lambda: pipeline.es)
    monkeypatch.setattr(mongodb, "mongodb_db", db)
    base = settings.API_V1_STR + "/action/sdk/" + run.id + "/files/"
    token_args = run.action_id, run.node_instance_id, run.id
    current = create_component_token(*token_args, **graph.file_token_options(run))
    headers = {"Authorization": "Bearer " + current}
    request = {"schema": graph.PROTOCOL, "attempt": 1, "request_id": "lookup", "items": [{"request_id": "absent"}]}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as web:
        initial = await web.post(base + "receipts", headers=headers, json=request)
        assert initial.json()["data"]["items"][0]["status"] == "unknown"
        assert initial.headers["cache-control"] == "no-store"
        for path, payload, credentials in (
            (base + "prepare", request, headers),
            (base.replace(run.id, "another") + "receipts", request, headers),
            (base + "receipts", {**request, "attempt": 2}, headers),
            (base + "receipts", request, {"Authorization": "Bearer " + create_component_token(*token_args)}),
        ):
            result = await web.post(path, headers=credentials, json=payload)
            assert result.json()["code"] != 0 and not result.json().get("data")
        for change in ({"cancel_requested": True}, {"cancel_requested": False, "lease_expires_at": now}):
            await db.test_runtime.update_one({"_id": run.id}, {"$set": change})
            result = await web.post(base + "receipts", headers=headers, json=request)
            assert result.json()["code"] != 0 and not result.json().get("data")
    assert not await db.file_jobs.find_one({"kind": "file_request"})


async def test_reserved_path_reuses_only_current_provenance(db, pipeline):
    """预留模式不写标准摘要键，登记后按版本和完整路径复用。"""
    producer = pipeline.produce
    producer.create_mode = "reserved"
    pipeline.produce_service.access["create_mode"] = "reserved"
    raw = pipeline.storage.raw
    sha = sha256(raw).hexdigest()
    key = f"media_resource/{sha[:2]}/{sha}"
    row = {"entity_type": "post", "uuid": "reserved"}
    params = (row, "attachments", key, len(raw), sha, "image/png")
    info, reused = await asyncio.to_thread(producer.plan_object, *params)
    assert not reused and info["key"].startswith("media_resource/allocated/")
    assert info["key"].endswith(key[len("media_resource"):])
    pending = await db.file_jobs.find_one({"kind": "file_intent"})
    assert pending["key"] == info["key"] and key not in pipeline.storage.objects
    row["media_resources"] = [{"storage_key": info["key"], "status": "stored", "sha256": sha, "size": len(raw)}]
    pipeline.storage.objects[info["key"]] = raw
    await asyncio.to_thread(producer.publish, row, "attachments", [info], forward=True)
    second, reused = await asyncio.to_thread(producer.plan_object, *params)
    assert reused and second["key"] == info["key"]
    assert await db.files.count_documents({}) == 1
    pipeline.storage.objects[key] = raw
    standard, reused = await asyncio.to_thread(producer.plan_object, *params)
    assert reused and standard["key"] == key
