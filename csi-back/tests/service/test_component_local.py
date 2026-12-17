"""本机平台派发、身份校验和组件运行生命周期。"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import Request
from fastapi.security import HTTPAuthorizationCredentials

from app.api.v1.endpoints.action import local
from app.core.config import settings
from app.core.exceptions import ForbiddenException
from app.core.route_permissions import authorize_registered_route, executor_sources
from app.service.component import service
from app.service.component import catalog
from app.service.node_executors import component as executor
from app.schemas.constants import COLLECTOR_COMPONENT_ID


@pytest.mark.asyncio
@pytest.mark.parametrize("names,backend", [(["bearblog"], "local"), (["bearblog", "thepaper"], "crawlab")])
@pytest.mark.usefixtures("legacy_crawlab")
async def test_single_run_for_selected_sites(monkeypatch, names, backend):
    """实际执行器只建一条运行，混选时不泄漏局部快照或同时派发两个平台。"""
    node = SimpleNamespace(
        id="n",
        definition_id="def",
        configs=[],
        reference_queue_bindings={"edge": object()},
        inputs={"platforms": SimpleNamespace(key="platforms", type="value", value=names)},
    )
    monkeypatch.setattr(
        executor.ActionInstanceModel, "find_one", AsyncMock(return_value=SimpleNamespace(id="a"))
    )
    monkeypatch.setattr(executor.ActionInstanceNodeModel, "find_one", AsyncMock(return_value=node))
    model = MagicMock()
    model.find.return_value.to_list = AsyncMock(return_value=[])
    model.return_value.insert = AsyncMock()
    model.return_value.status = "created"
    monkeypatch.setattr(executor, "ComponentRunModel", model)
    dispatch = AsyncMock()
    monkeypatch.setattr(executor.ComponentNodeExecutor, "_dispatch", dispatch)
    spec = SimpleNamespace(
        config={
            "component": {
                "component_ids": [COLLECTOR_COMPONENT_ID],
                "execution_backends": {COLLECTOR_COMPONENT_ID: "crawlab"},
                "collector_catalog": {"bearblog": {"capabilities": "default", "version": "1.0.0"}},
            }
        }
    )
    await executor.ComponentNodeExecutor(AsyncMock(return_value=None)).start(
        SimpleNamespace(action_id="a", node_instance_id="n"), spec
    )
    model.assert_called_once()
    kwargs = model.call_args.kwargs
    assert kwargs["execution_backend"] == backend
    assert kwargs["collector_reference_output"] == (backend == "local")
    assert kwargs["collector_releases"] == ({"bearblog": {"version": "1.0.0"}} if backend == "local" else {})
    dispatch.assert_awaited_once()
    assert len(dispatch.await_args.args[-1]) == 1


@pytest.mark.parametrize(
    "platforms, mode, proxy, expected",
    [
        (["bearblog", "bearblog"], "default", False, ["bearblog"]),
        (["bearblog", "newsite"], "default", False, ["bearblog", "newsite"]),
        (["newsite"], "keyword", False, ["newsite"]),
        (["ifeng_news", "anwangxia"], "keyword", False, ["ifeng_news", "anwangxia"]),
        (["ifeng_news", "anwangxia", "thepaper"], "keyword", False, []),
        (["bearblog", "thepaper"], "default", False, []),
        (["bearblog"], "default", True, []),
        (["newsite", "thepaper"], "default", False, None),
        (["bearblog", "thepaper"], "keyword", False, None),
        (["disabled"], "default", False, None),
        ([], "default", False, None),
    ],
)
@pytest.mark.usefixtures("legacy_crawlab")
def test_frozen_group_routing(platforms, mode, proxy, expected):
    """一组只选一个平台，无法完整覆盖的组合在派发前拒绝。"""
    sites = {
        "bearblog": {"version": "1.0.0", "capabilities": "default"},
        "newsite": {"version": "1.1.0", "capabilities": "default,keyword"},
        "ifeng_news": {"version": "1.0.0", "capabilities": "default,keyword"},
        "anwangxia": {"version": "1.0.0", "capabilities": "default,keyword"},
        "disabled": None,
    }
    node = SimpleNamespace(
        configs=[SimpleNamespace(key="crawler_type", value=mode)],
        inputs={
            "p": SimpleNamespace(key="platforms", type="value", value=platforms),
            "r": SimpleNamespace(key="resources_config", type="value", value={"bearblog": {"proxy": proxy}}),
        },
    )
    if expected is None:
        with pytest.raises(ValueError):
            catalog.select_collectors(node, sites)
    else:
        selection = catalog.select_collectors(node, sites)
        assert list(selection) == expected
        assert all(row == {"version": sites[key]["version"]} for key, row in selection.items())


@pytest.mark.parametrize("mode", ["default", "keyword"])
@pytest.mark.usefixtures("legacy_crawlab")
def test_extended_collectors_group(mode):
    """新协议站点与原协议混选，全部就绪才走本机，缺一个则整组回退。"""
    names = ["ifeng_news", "anwangxia", "thepaper", "wforum", "javbus", "twitter"]
    sites = {key: {"version": "1.0.0", "capabilities": "default,keyword"} for key in names}
    node = SimpleNamespace(
        configs=[SimpleNamespace(key="crawler_type", value=mode)],
        inputs={"p": SimpleNamespace(key="platforms", type="value", value=names)},
    )
    if mode == "keyword":
        assert catalog.select_collectors(node, sites) == {}
        node.inputs["r"] = SimpleNamespace(
            key="resources_config", type="value", value={"twitter": {"headers": {"Authorization": "样本"}}}
        )
    assert list(catalog.select_collectors(node, sites)) == names
    sites.pop("wforum")
    assert catalog.select_collectors(node, sites) == {}


@pytest.fixture
def enabled(monkeypatch):
    """启用隔离的测试凭证。"""
    monkeypatch.setattr(settings, "LOCAL_COMPONENT_CATALOG", "catalog.json")
    monkeypatch.setattr(settings, "LOCAL_EXECUTOR_TOKEN", "x" * 40)
    monkeypatch.setattr(settings, "LOCAL_EXECUTOR_IP", "127.0.0.1")


@pytest.mark.asyncio
async def test_disabled_local_backend(monkeypatch):
    """默认路径无需执行服务，已冻结的本机任务在配置关闭后也不改派。"""
    monkeypatch.setattr(settings, "LOCAL_COMPONENT_CATALOG", "")
    assert await catalog.active_releases() == {}
    assert (await local.local_status()).data == {"enabled": False}
    assert (
        await service.run_component("c", "", ["--component-run-id", "r"], execution_backend="local") is None
    )


@pytest.mark.asyncio
async def test_local_principal(enabled, monkeypatch):
    """执行端要求专用凭证和来源地址同时匹配，关闭配置后拒绝访问。"""
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/action/local/poll",
            "headers": [],
            "client": ("127.0.0.1", 4000),
        }
    )
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="x" * 40)
    await authorize_registered_route(request, credentials)
    with pytest.raises(ForbiddenException):
        await authorize_registered_route(request, None)
    with pytest.raises(ForbiddenException):
        await authorize_registered_route(request, credentials.model_copy(update={"credentials": "x"}))
    monkeypatch.setattr(settings, "LOCAL_EXECUTOR_IP", "127.0.0.2")
    with pytest.raises(ForbiddenException):
        await authorize_registered_route(request, credentials)
    monkeypatch.setattr(settings, "LOCAL_EXECUTOR_IP", "127.0.0.1")
    monkeypatch.setattr(settings, "LOCAL_COMPONENT_CATALOG", "")
    with pytest.raises(ForbiddenException):
        await authorize_registered_route(request, credentials)


@pytest.mark.asyncio
async def test_host_port_principal(enabled, monkeypatch):
    """宿主机和端口转发网关仍须凭证，其他来源及伪造转发头无效。"""
    monkeypatch.setattr(settings, "LOCAL_EXECUTOR_IP", "docker-host")
    monkeypatch.setattr(settings, "SERVER_HOST", "192.168.31.51")
    gateway = int.from_bytes(bytes([172, 25, 0, 1]), sys.byteorder)
    routes = (
        "Iface Destination Gateway Flags RefCnt Use Metric Mask\n"
        "eth0 000019AC 00000000 0001 0 0 0 0000FFFF\n"
        f"eth0 00000000 {gateway:08X} 0003 0 0 0 00000000\n"
    )
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="x" * 40)
    scope = {
        "type": "http", "method": "POST", "path": "/action/local/poll",
        "headers": [(b"x-forwarded-for", b"192.168.31.51")],
    }
    executor_sources.cache_clear()
    try:
        with patch.object(Path, "read_text", return_value=routes) as read:
            for ip in ("192.168.31.51", "172.25.0.1", "192.168.31.52", "172.25.0.2", "8.8.8.8"):
                request = Request({**scope, "client": (ip, 4567)})
                with pytest.raises(ForbiddenException):
                    await authorize_registered_route(request, None)
                if ip in ("192.168.31.51", "172.25.0.1"):
                    await authorize_registered_route(request, credentials)
                else:
                    with pytest.raises(ForbiddenException):
                        await authorize_registered_route(request, credentials)
            read.assert_called_once()
        with patch.object(Path, "read_text", side_effect=OSError):
            assert executor_sources("docker-host", "10.0.0.1") == {"10.0.0.1"}
            assert executor_sources("docker-host", None) == set()
    finally:
        executor_sources.cache_clear()


@pytest.mark.asyncio
async def test_dispatch_single_write(enabled, monkeypatch):
    """原子写入任务引用和优先级，禁止转发蓝图命令与凭证。"""
    run = SimpleNamespace(
        id="r", action_id="a", component_id="c", execution_backend="local", platform_task_id="r"
    )
    monkeypatch.setattr(
        service.ActionInstanceModel, "find_one", AsyncMock(return_value=SimpleNamespace(status="running"))
    )
    write = AsyncMock(return_value=SimpleNamespace(modified_count=1, matched_count=1))
    find = MagicMock(return_value=SimpleNamespace(update=write))
    monkeypatch.setattr(service.ComponentRunModel, "find_one", find)
    assert await service.dispatch_component_run(run, "python", ["private"], 8)
    assert find.call_args.args[0]["status"] == "created"
    changes = write.await_args.args[0]["$set"]
    assert changes["platform_task_id"] == "r" and changes["local_priority"] == 8
    assert changes["status"] == "dispatched" and "private" not in str(changes)
    assert await service.cancel_component_run(run)
    assert write.await_args.args[0]["$set"]["cancel_requested"] is True


@pytest.mark.asyncio
async def test_atomic_claim(enabled, monkeypatch):
    """跳过暂停任务，只有原子领取成功者获得一次性引导码。"""
    db = MagicMock()
    db.find.return_value.sort.return_value.__aiter__.return_value = [
        {"_id": "paused", "action_id": "paused"},
        {"_id": "r", "action_id": "a"},
    ]
    db.find_one_and_update = AsyncMock(
        side_effect=[
            {"_id": "r", "action_id": "a", "node_instance_id": "n", "component_id": "c", "local_release": {}},
            None,
        ]
    )
    monkeypatch.setattr(local.ComponentRunModel, "get_motor_collection", lambda: db)
    monkeypatch.setattr(
        local.ActionInstanceModel, "find_one", AsyncMock(side_effect=[None, True, None, True])
    )
    issue = AsyncMock(return_value="one-use")
    monkeypatch.setattr(local, "issue_component_bootstrap", issue)
    task = await local.claim_local_run()
    assert task["run_id"] == "r" and task["bootstrap"] == "one-use"
    query = db.find_one_and_update.await_args.args[0]
    assert query["local_claim_id"] is None and query["cancel_requested"] is False
    assert query["status"] == "dispatched" and query["execution_backend"] == "local"
    assert await local.claim_local_run() is None
    issue.assert_awaited_once_with("a", "n", "r")


@pytest.mark.asyncio
async def test_poll_respects_results_and_capacity(enabled, monkeypatch):
    """不覆盖 SDK 终态，退出失败按领取标识收敛，满载与关闭时不再拉取。"""
    redis = AsyncMock()
    monkeypatch.setattr(local, "get_redis", lambda: redis)
    claim = AsyncMock(return_value=None)
    monkeypatch.setattr(local, "claim_local_run", claim)
    finish = AsyncMock()
    monkeypatch.setattr(local.ActionInstanceService, "finish_component_run", finish)
    monkeypatch.setattr(
        local.ComponentRunModel,
        "find_one",
        AsyncMock(
            side_effect=[
                SimpleNamespace(status="running", cancel_requested=True),
                SimpleNamespace(status="succeeded"),
                SimpleNamespace(status="dispatched", cancel_requested=False, attempt=1, id="r"),
            ]
        ),
    )
    body = local.WorkerPoll(
        environment="a" * 64,
        capacity=3,
        draining=True,
        reports=[
            {"claim_id": "a" * 32},
            {"claim_id": "b" * 32, "exit_code": 0},
            {"claim_id": "c" * 32, "exit_code": 2},
        ],
    )
    result = await local.poll_worker(body)
    assert result.data["stop"] == ["a" * 32]
    finish.assert_awaited_once()
    assert finish.await_args.args[1].status == "failed"
    assert finish.await_args.kwargs["_active_run_filter"]["local_claim_id"] == "c" * 32
    claim.assert_not_awaited()
    body.draining = False
    body.capacity = 1
    body.reports = body.reports[:1]
    monkeypatch.setattr(local.ComponentRunModel, "find_one", AsyncMock(return_value=None))
    await local.poll_worker(body)
    claim.assert_not_awaited()
    body.reports = []
    await local.poll_worker(body)
    claim.assert_awaited_once()
    assert redis.set.await_args.kwargs["ex"] == 15


@pytest.mark.asyncio
@pytest.mark.usefixtures("legacy_crawlab")
async def test_release_admin(enabled, monkeypatch, tmp_path):
    """未试跑、离线、摘要不符和并发覆盖均被拒绝，允许回滚到原版本。"""
    path = tmp_path / "catalog.json"
    monkeypatch.setattr(settings, "LOCAL_COMPONENT_CATALOG", str(path))
    lock = "a" * 64
    original = {"component_id": "c", "version": "1.0.0", "sha256": "b" * 64, "environment": lock}
    second = {**original, "version": "1.0.1", "sha256": "c" * 64}
    versions = {
        item["version"]: {"release": item, "approved": {"operator": "dev"}, "tested": None}
        for item in (original, second)
    }
    path.write_text(json.dumps({"versions": {"c": versions}}))
    db = MagicMock()
    collection = db.local_components
    collection.find_one = AsyncMock(return_value=None)
    collection.update_one = AsyncMock(return_value=SimpleNamespace(modified_count=1))
    monkeypatch.setattr(local, "get_mongodb", lambda: db)
    monkeypatch.setattr(catalog, "get_mongodb", lambda: db)
    redis = AsyncMock()
    redis.get.return_value = json.dumps({"environment": lock})
    monkeypatch.setattr(local, "get_redis", lambda: redis)
    req = Request({"type": "http"})
    req.state.auth_context = SimpleNamespace(user=SimpleNamespace(id="admin"))
    body = local.Publication(
        component_id="c",
        operation="activate",
        expected_revision=0,
        version=original["version"],
        sha256=original["sha256"],
    )
    assert (await local.publish_component(body, req)).code != 0
    for version in versions.values():
        version["tested"] = {"operator": "dev"}
    path.write_text(json.dumps({"versions": {"c": versions}}))
    redis.get.return_value = None
    assert (await local.publish_component(body, req)).code != 0
    redis.get.return_value = json.dumps({"environment": lock})
    body.sha256 = "0" * 64
    assert (await local.publish_component(body, req)).code != 0
    collection.update_one.assert_not_awaited()
    row = {"_id": "c", "versions": {}}
    for revision, target in enumerate((original, second, original, None, None)):
        body.expected_revision = revision
        if target:
            body.version, body.sha256 = target["version"], target["sha256"]
        else:
            body.operation = "disable" if revision == 3 else "crawlab"
        assert (await local.publish_component(body, req)).code == 0
        query, update = collection.update_one.await_args.args
        assert query == {"_id": "c", "revision": revision}
        assert update["$push"]["history"]["operator"] == "admin"
        assert update["$set"]["release"] == target
        if target:
            key = target["version"].replace(".", "_")
            row["versions"][key] = update["$set"]["versions." + key]
        row.update(mode=body.operation, release=target, revision=revision + 1)
        collection.find_one.return_value = row
        collection.find.return_value.__aiter__.return_value = [] if revision == 4 else [row]
        assert await catalog.active_releases() == ({} if revision == 4 else {"c": target})
        assert (await local.publish_component(body, req)).code != 0


@pytest.mark.parametrize("legacy", [True, False])
def test_exit_inventory(legacy, monkeypatch):
    """分别核对两项退出条件，旧记录和缺失快照不可按已迁移处理。"""
    from scripts.action_exit_audit import inventory

    monkeypatch.setattr(settings, "LOCAL_COMPONENT_RESOURCES", not legacy)
    monkeypatch.setattr(settings, "CRAWLAB_ENABLED", legacy)
    db = MagicMock()
    db.action_nodes.distinct.return_value = ["demo", COLLECTOR_COMPONENT_ID]
    versions = {}
    active = []
    for cid in ("demo", "collector_bearblog", "collector_thepaper"):
        site = cid.removeprefix("collector_")
        release = dict(component_id=cid, version="1.0.0", sha256="1" * 64, environment="2" * 64)
        manifest = dict(type="collector", id=site, capabilities=["default"])
        versions[cid] = {"1.0.0": dict(release=release, manifest=manifest, approved=True, tested=True)}
        active.append(dict(_id=cid, release=release, capabilities=["default"]))
    db.local_components.find.return_value = active
    normal = active[0]["release"]
    site = active[1]["release"]
    db.component_runs.find.return_value = [
        {
            "component_id": "demo",
            "status": "running",
            "execution_backend": "local",
            "local_release": dict(normal, sha256="3" * 64),
        },
        {"component_id": "demo", "status": "succeeded"},
        {
            "component_id": COLLECTOR_COMPONENT_ID,
            "status": "dispatched",
            **({} if legacy else {"execution_backend": "local", "collector_releases": {"bearblog": site}}),
        },
    ]
    spec = {
        "component_ids": ["demo", COLLECTOR_COMPONENT_ID],
        "execution_backends": {"demo": "local"},
        "local_releases": {"demo": normal},
    }
    if not legacy:
        spec["execution_backends"][COLLECTOR_COMPONENT_ID] = "local"
        spec["collector_catalog"] = {"bearblog": dict(site, capabilities="default")}
    node = {"execution": {"driver": "component", "config": {"component": spec}}}
    db.action_instances.find.return_value = [
        {"status": "paused", "execution_plan_snapshot": {"nodes": [node]}},
        {},
    ]
    report = inventory(db, versions, {"unbound"})
    c = report["Crawlab"]
    s = report["Scrapy"]
    assert c["普通组件未覆盖"] == ["unbound"] and c["资源目录仍使用旧平台"] == legacy
    assert c["计数"]["旧平台运行"] == 1 + legacy and c["计数"]["本机运行制品待核对"] == 1
    assert "bearblog" not in s["站点缺少模式"] and s["站点缺少模式"]["thepaper"] == ["keyword"]
    for counts in (c["计数"], s["计数"]):
        assert counts["执行计划缺失"] == 1 and counts["未结束行动中需复核路由的节点"] == 1
        assert counts.get("旧平台未确认结束", 0) == legacy
        assert counts.get("依赖旧平台或缺少制品的节点快照", 0) == legacy
    assert "sha256" not in json.dumps(report)


@pytest.mark.parametrize("option", ["proxy_url", "output", "proxy", "authorization"])
@pytest.mark.usefixtures("legacy_crawlab")
def test_legacy_group_rollback(option):
    """混选整组回退，新增站点不能被旧平台静默忽略。"""
    names = ["twitter", "thepaper"]
    resources = {"twitter": {"headers": {"Authorization": "样本"}}}
    options = {"platforms": names, "resources_config": resources, "crawler_type": "keyword"}
    if option == "authorization":
        resources.clear()
    elif option == "proxy":
        resources["thepaper"] = {"proxy": "样本"}
    else:
        options[option] = "样本"
    node = SimpleNamespace(
        configs=[], inputs={k: SimpleNamespace(key=k, type="value", value=v) for k, v in options.items()}
    )
    releases = {site: dict(capabilities="keyword", version="1.0.0") for site in [*names, "newsite"]}
    assert catalog.select_collectors(node, releases) == {}
    names.append("newsite")
    with pytest.raises(ValueError, match="拆分"):
        catalog.select_collectors(node, releases)


@pytest.mark.asyncio
async def test_native_platform_ignores_legacy_credentials(enabled, monkeypatch):
    """旧凭证残留时也不允许切回、查询、派发和取消旧平台任务。"""
    from app.service.component import backends

    monkeypatch.setattr(settings, "CRAWLAB_ENABLED", False)
    monkeypatch.setattr(settings, "CRAWLAB_BASE_URL", "http://old.invalid")
    monkeypatch.setattr(settings, "CRAWLAB_TOKEN", "obsolete")
    get, post = AsyncMock(), AsyncMock()
    monkeypatch.setattr(backends, "async_get", get)
    monkeypatch.setattr(backends, "async_post", post)
    assert await backends.get_components() is None
    old = SimpleNamespace(platform_task_id="old", execution_backend="crawlab")
    assert await service.run_component("old", "run", []) is None
    assert await service.inspect_component_run(old) is None
    assert not await service.cancel_component_run(old)
    get.assert_not_awaited()
    post.assert_not_awaited()
    body = local.Publication(component_id="old", operation="crawlab", expected_revision=0)
    assert (await local.publish_component(body, Request({"type": "http"}))).code != 0


@pytest.mark.parametrize(
    "problem", ["", "header", "unknown", "disabled", "mismatch", "unsupported", "credentials", "cookie"]
)
def test_native_group_never_falls_back(monkeypatch, problem):
    """代理和文件导出不再改变派发平台，混选有缺口时拒绝整组。"""
    monkeypatch.setattr(settings, "CRAWLAB_ENABLED", False)
    sites = ["twitter", "thepaper"]
    proxy = "http://192.168.31.200:7890"
    options = {
        "platforms": sites,
        "crawler_type": "keyword",
        "resources_config": {
            "twitter": {
                "proxy": proxy, "headers": {"Authorization": "样本"},
                "cookies": {"auth_token": "样本", "ct0": "样本"},
            }
        },
        "output": "报告/结果.jsonl",
        "proxy_url": proxy,
    }
    releases = {
        key: dict(
            component_id="collector_" + key, version="1.0.0", capabilities="default,keyword",
            sha256="1" * 64, environment="2" * 64,
        )
        for key in sites
    }
    node = SimpleNamespace(
        configs=[], inputs={k: SimpleNamespace(key=k, type="value", value=v) for k, v in options.items()}
    )
    if problem == "unknown":
        releases.pop("thepaper")
    elif problem == "disabled":
        releases["thepaper"] = None
    elif problem == "mismatch":
        releases["thepaper"]["component_id"] = "collector_other"
    elif problem == "unsupported":
        releases["thepaper"]["capabilities"] = "default"
    elif problem == "credentials":
        options["resources_config"].clear()
    elif problem == "cookie":
        options["resources_config"]["twitter"]["cookies"].pop("ct0")
    elif problem == "header":
        node.inputs["platforms"].value = "twitter,thepaper"
        resource = options["resources_config"]["twitter"]
        resource["headers"]["Cookie"] = "auth_token=sample"
        resource["cookies"] = "ct0=sample"
    if problem and problem != "header":
        with pytest.raises(ValueError, match="thepaper|Twitter"):
            catalog.select_collectors(node, releases)
    else:
        chosen = catalog.select_collectors(node, releases)
        assert list(chosen) == sites
        assert all("capabilities" not in row for row in chosen.values())


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["legacy", "missing", "bad_release", "no_sites"])
async def test_old_action_refused_before_side_effects(monkeypatch, kind):
    """拦截旧行动的重试、恢复和自动启动，只在待启动记录上标记原因。"""
    from app.service.action.service import ActionInstanceModel, ActionInstanceService

    monkeypatch.setattr(settings, "CRAWLAB_ENABLED", False)
    cid = COLLECTOR_COMPONENT_ID if kind == "no_sites" else "demo"
    config = {"component_ids": [cid], "execution_backends": {cid: "crawlab" if kind == "legacy" else "local"}}
    node = SimpleNamespace(execution=SimpleNamespace(driver="component", config={"component": config}))
    action = SimpleNamespace(
        id="source", status="failed", invocation_mode="standalone", visibility="normal",
        blueprint_id="blueprint", execution_plan_snapshot=None if kind == "missing" else SimpleNamespace(nodes=[node]),
    )
    save = AsyncMock()
    find = MagicMock(side_effect=[AsyncMock(return_value=action)() for _ in range(3)] + [SimpleNamespace(update=save)])
    monkeypatch.setattr(ActionInstanceModel, "find_one", find)
    ok, reason = await ActionInstanceService.retry(action.id)
    assert not ok and "无法重试旧行动" in reason
    action.status = "paused"
    ok, reason = await ActionInstanceService.resume(action.id)
    assert not ok and "无法恢复旧行动" in reason
    action.status = "ready"
    assert not await ActionInstanceService.start(action.id, pending_only=True)
    save.assert_awaited_once()
    changes = save.await_args.args[0]["$set"]
    assert changes["start_requested"] is False and changes["start_blocked_reason"]
    assert "status" not in changes and find.call_args.args[0]["status"] == "ready"


@pytest.mark.parametrize("case", ["ready", "unpublished", "offline", "changed", "running", "schedule", "stale"])
def test_native_cutover_inventory(monkeypatch, case):
    """就绪检查区分已结束历史与存量阻断项，不泄漏凭证或查询业务输入。"""
    from scripts.action_exit_audit import inventory

    monkeypatch.setattr(settings, "CRAWLAB_ENABLED", False)
    db = MagicMock()
    db.action_nodes.distinct.return_value = ["demo", "unused", COLLECTOR_COMPONENT_ID]
    db.action_nodes.find.return_value = [{"_id": "node", "related_components": ["demo"]}]
    db.action_blueprints.find.return_value = [{
        "_id": "blueprint", "graph": {"nodes": [{"data": {"definition_id": "missing" if case == "schedule" else "node"}}]},
    }]
    db.action_schedules.find.return_value = [{"_id": "schedule", "blueprint_id": "blueprint"}]
    versions, expected, active = {}, {}, []
    for cid in ["demo", *("collector_" + key for key in catalog.LEGACY_DEFAULT)]:
        release = dict(component_id=cid, version="1.0.0", sha256="1" * 64, environment="2" * 64)
        manifest = dict(type="collector", id=cid.removeprefix("collector_"), capabilities=["default", "keyword"])
        versions[cid] = {"1.0.0": dict(release=release, manifest=manifest, approved=True, tested=True)}
        expected[cid] = release.copy()
        if case != "unpublished" or cid != "collector_thepaper":
            active.append(dict(_id=cid, release=release, capabilities=manifest["capabilities"]))
    if case == "changed":
        expected["demo"]["sha256"] = "3" * 64
    db.local_components.find.return_value = active
    db.component_runs.find.return_value = [{"_id": "old-run", "status": "succeeded", "component_id": "old"}]
    if case == "stale":
        old = dict(expected["demo"], version="0.9.0", environment="3" * 64)
        versions["demo"]["0.9.0"] = dict(release=old, approved=True, tested=True)
        db.component_runs.find.return_value.append(dict(
            _id="stale-run", component_id="demo", status="dispatched", execution_backend="local", local_release=old,
        ))
    db.action_instances.find.return_value = [
        {"_id": "old-action", "status": "running" if case == "running" else "completed"},
    ]
    report = inventory(
        db, versions, {"demo"}, expected=expected, worker={"environment": "2" * 64, "draining": case == "offline"},
    )
    assert bool(report["阻断项"]) is (case != "ready")
    assert report["未结束的异常行动"]["总数"] == int(case == "running")
    assert report["需处理的计划"]["总数"] == int(case == "schedule")
    assert report["未结束的异常运行"]["总数"] == int(case == "stale")
    assert report["Crawlab"]["普通组件未覆盖"] == ["unused"]
    assert "1" * 64 not in json.dumps(report)
    for op, _, _ in db.mock_calls:
        assert op.endswith(".find") or op.endswith(".distinct")


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["ok", "disabled", "legacy_run"])
async def test_local_only_group_dispatch(monkeypatch, case):
    """从节点启动到派发只产生一个本机运行，缺站或旧运行不建新记录、不签发引导码。"""
    monkeypatch.setattr(settings, "CRAWLAB_ENABLED", False)
    sites = ["bearblog", "thepaper"]
    node = SimpleNamespace(
        id="node", definition_id="definition", configs=[], reference_queue_bindings={"edge": object()},
        inputs={
            "p": SimpleNamespace(key="platforms", type="value", value=sites),
            "o": SimpleNamespace(key="output", type="value", value="存档.jsonl"),
        },
    )
    action = SimpleNamespace(id="action", schedule_priority=5)
    monkeypatch.setattr(executor.ActionInstanceModel, "find_one", AsyncMock(return_value=action))
    monkeypatch.setattr(executor.ActionInstanceNodeModel, "find_one", AsyncMock(return_value=node))
    models = MagicMock()
    existing = []
    if case == "legacy_run":
        existing.append(SimpleNamespace(component_id=COLLECTOR_COMPONENT_ID, status="created"))
    models.find.return_value.to_list = AsyncMock(return_value=existing)
    models.return_value.insert = AsyncMock()
    models.return_value.status = "created"
    models.return_value.execution_backend = "local"
    models.return_value.id = "run"
    monkeypatch.setattr(executor, "ComponentRunModel", models)
    bootstrap, dispatch = AsyncMock(), AsyncMock(return_value=True)
    monkeypatch.setattr(executor, "issue_component_bootstrap", bootstrap)
    monkeypatch.setattr(executor, "dispatch_component_run", dispatch)
    frozen = {
        site: dict(component_id="collector_" + site, version="1.0.0", sha256="1" * 64,
                   environment="2" * 64, capabilities="default")
        for site in sites
    }
    if case == "disabled":
        frozen["thepaper"] = None
    spec = SimpleNamespace(config={"component": {
        "component_ids": [COLLECTOR_COMPONENT_ID],
        "execution_backends": {COLLECTOR_COMPONENT_ID: "local"},
        "collector_catalog": frozen,
    }})
    context = SimpleNamespace(action_id=action.id, node_instance_id=node.id)
    runner = executor.ComponentNodeExecutor(AsyncMock(return_value=None))
    if case == "ok":
        await runner.start(context, spec)
        models.assert_called_once()
        models.return_value.insert.assert_awaited_once()
        dispatch.assert_awaited_once()
        args = models.call_args.kwargs
        assert args["execution_backend"] == "local" and args["collector_reference_output"]
        assert list(args["collector_releases"]) == sites
    else:
        with pytest.raises(ValueError, match="旧平台|停用"):
            await runner.start(context, spec)
        models.assert_not_called()
        dispatch.assert_not_awaited()
    bootstrap.assert_not_awaited()
