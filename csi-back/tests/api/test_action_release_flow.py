"""用临时目录和共享组件环境验证上传到回滚的完整协议。"""

import io
import json
import os
import subprocess
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.api.v1.endpoints.action import local, management, router
from app.service.component import collector_draft
from app.core.config import settings
from app.middleware.response import ResponseMiddleware

ROOT = Path(__file__).resolve().parents[3]
PYTHON = ROOT / "base_components/.venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
SOURCE = ROOT / "collectors/example_news"
SAMPLE = ROOT / "collectors/samples/example_news.json"
COMPONENT = "collector_example_news"


@pytest.fixture
def platform_api(tmp_path, monkeypatch):
    """组装隔离的行动路由，模拟登录、发布集合和执行心跳。

    返回测试客户端、发布记录及心跳替身，所有实际文件只写入临时目录。
    """
    (tmp_path / "staging").mkdir()
    monkeypatch.setattr(settings, "LOCAL_COMPONENT_INBOX", str(tmp_path / "staging"))
    monkeypatch.setattr(settings, "LOCAL_COMPONENT_CATALOG", str(tmp_path / "catalog/catalog.json"))
    app = FastAPI()
    app.include_router(router)
    app.add_middleware(ResponseMiddleware)

    @app.middleware("http")
    async def login(request: Request, call_next):
        """向测试请求注入已认证的操作人。"""
        request.state.auth_context = SimpleNamespace(user=SimpleNamespace(id="tester"))
        return await call_next(request)

    published = []
    db = MagicMock()
    collection = db.local_components
    collection.find.return_value.to_list = AsyncMock(return_value=published)
    collection.find_one = AsyncMock(side_effect=lambda _: next(iter(published), None))

    async def update(query, change, upsert):
        """验证发布条件并记录本次写入，供后续请求读取。"""
        assert query == {
            "_id": COMPONENT,
            "revision": len(published[0]["history"]) if published else 0,
        }
        assert upsert == (not published)
        if upsert:
            published.append({**query, "history": [], "versions": {}})
        row = published[0]
        for key, value in change["$set"].items():
            if key.startswith("versions."):
                row["versions"][key.split(".")[1]] = value
            else:
                row[key] = value
        row["history"].append(change["$push"]["history"])
        row["revision"] += change["$inc"]["revision"]
        return SimpleNamespace(modified_count=1)

    collection.update_one = update
    redis = AsyncMock()
    redis.get.return_value = None
    monkeypatch.setattr(local, "get_mongodb", lambda: db)
    monkeypatch.setattr(local, "get_redis", lambda: redis)
    with TestClient(app, base_url="http://testserver/action/local/") as client:
        yield client, published, redis


def review_once(root):
    """使用组件解释器处理一次暂存目录，防止后端依赖进入环境锁。"""
    subprocess.run(
        [
            PYTHON,
            "-B",
            "-X",
            "utf8",
            "-m",
            "component_runtime.review",
            "--root",
            root,
            "--once",
        ],
        cwd=ROOT / "csi-component-runtime",
        check=True,
        timeout=90,
        env={
            k: os.environ[k]
            for k in ("SYSTEMROOT", "WINDIR", "USERNAME", "LANG", "TZ", "TEMP", "TMP", "PATH")
            if k in os.environ
        },
    )


def package(version):
    """生成同一规则站点的不同版本，原始样本保持不变。"""
    stream = io.BytesIO()
    manifest = json.loads((SOURCE / "manifest.json").read_bytes())
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps({**manifest, "version": version}))
        archive.write(SOURCE / "rules.json", "rules.json")
    return stream.getvalue()


@pytest.mark.skipif(not PYTHON.is_file(), reason="未配置组件共享虚拟环境")
def test_review_publish_rollback(tmp_path, platform_api):
    """验证审核与发布分离，升级、旧修订冲突、回滚和停用均保留历史。"""
    client, published, redis = platform_api
    initial = client.get("catalog").json()["data"]
    assert initial["versions"] == {} and "example_news" not in initial["legacy_collectors"]
    releases = []
    for revision, version in enumerate(("1.0.0", "1.1.0")):
        upload = client.post(
            "uploads",
            content=package(version),
            headers={"content-type": "application/zip"},
        )
        row = upload.json()["data"]
        path = "uploads/" + row["id"]
        review_once(tmp_path)
        state = client.get(path).json()["data"]
        assert state["state"] == "pending", state
        assert set(state["source"]) == {"manifest.json", "rules.json"}
        approval = {
            "decision": "approve",
            "sha256": row["sha256"],
            "sample": json.loads(SAMPLE.read_bytes()),
        }
        if revision == 0:
            approval["sample"]["config"].pop("rule_expectations")
        assert client.post(path + "/review", json=approval).json()["code"] == 0
        assert client.post(path + "/review", json=approval).json()["code"] != 0
        review_once(tmp_path)
        result = client.get(path).json()["data"]["result"]
        assert result["state"] == "tested", result
        assert [article["title"] for article in result["preview"]] == ["新闻样本"]
        assert ("check" in result) == bool(revision)
        catalog = client.get("catalog").json()["data"]
        record = catalog["versions"][COMPONENT][version]
        assert record["approved"]["operator"] == "tester"
        assert [row["release"] for row in published] == releases
        release = record["release"]
        releases.append(release)
        body = dict(
            component_id=COMPONENT,
            operation="activate",
            version=version,
            expected_revision=revision,
            sha256=row["sha256"],
        )
        redis.get.return_value = None
        assert client.post("publish", json=body).json()["code"] != 0
        redis.get.return_value = json.dumps({"environment": release["environment"]})
        assert client.post("publish", json=body).json()["data"] == {"revision": revision + 1}
        assert published[0]["release"] == release

    body.update(version="1.0.0", sha256=releases[0]["sha256"])
    assert client.post("publish", json=body).json()["code"] != 0
    assert published[0]["release"] == releases[1]
    body.update(expected_revision=2)
    assert client.post("publish", json=body).json()["data"] == {"revision": 3}
    assert published[0]["release"] == releases[0]
    body.update(expected_revision=3, operation="crawlab")
    assert client.post("publish", json=body).json()["code"] != 0
    body.update(operation="disable")
    assert client.post("publish", json=body).json()["data"] == {"revision": 4}
    current = client.get("catalog").json()["data"]["published"][0]
    assert current["mode"] == "disable" and current["release"] is None
    assert [item["release"] for item in current["history"]] == [
        *releases,
        releases[0],
        None,
    ]


@pytest.mark.skipif(not PYTHON.is_file(), reason="未配置组件共享虚拟环境")
def test_rejected_and_failed_uploads(tmp_path, platform_api):
    """拒绝或缺失离线页面时不得写入候选目录，也不能重新提交原审核。"""
    client, published, _ = platform_api
    sample = json.loads(SAMPLE.read_bytes())
    sample["config"]["samples"]["example_news"].clear()
    decisions = {}
    for decision, version in (("reject", "1.0.0"), ("approve", "1.1.0")):
        row = client.post("uploads", content=package(version)).json()["data"]
        decisions["uploads/" + row["id"]] = {
            "decision": decision,
            "sha256": row["sha256"],
            "sample": sample if decision == "approve" else None,
        }
    review_once(tmp_path)
    for path, body in decisions.items():
        assert client.post(path + "/review", json=body).json()["code"] == 0
    review_once(tmp_path)
    for path, body in decisions.items():
        state = client.get(path).json()["data"]
        expected = "rejected" if body["decision"] == "reject" else "failed"
        assert state["state"] == expected, state
        assert client.post(path + "/review", json=body).json()["code"] != 0
        retry = dict(body, decision="retry", sample=json.loads(SAMPLE.read_bytes()))
        if expected == "rejected":
            assert client.post(path + "/review", json=retry).json()["code"] != 0
            continue
        assert state["can_retry"] and state["requires_check"] and state["sample_pages"] == 2
        weakened = json.loads(SAMPLE.read_bytes())
        weakened["config"].pop("rule_expectations")
        assert client.post(path + "/review", json=dict(retry, sample=weakened)).json()["code"] != 0
        folder = tmp_path / "staging" / state["id"]
        original = (folder / "package.zip").read_bytes()
        (folder / "package.zip").write_bytes(original + b"changed")
        assert client.post(path + "/review", json=retry).json()["code"] != 0
        (folder / "package.zip").write_bytes(original)
        child = client.post(path + "/review", json=retry).json()["data"]
        review_once(tmp_path)
        attempt = tmp_path / "staging" / child["id"]
        decision = json.loads((attempt / "review.json").read_bytes())
        (attempt / (decision["sample"] + ".json")).write_bytes(b"{}")
        review_once(tmp_path)
        result = client.get("uploads/" + child["id"]).json()["data"]["result"]
        assert result["state"] == "failed" and "样本摘要" in result["message"]
        assert "can_retry" not in client.get("uploads/" + child["id"]).json()["data"]
    assert client.get("catalog").json()["data"]["versions"] == {}
    assert not published


def test_rule_draft_review(platform_api, tmp_path, monkeypatch):
    """模拟模型响应，验证脱敏、选择器限制和真实审核子进程。"""
    client, published, _ = platform_api
    data = dict(
        site="daily",
        name="测试日报",
        version="1.0.0",
        section="新闻",
        start="https://example.org/news",
        listing='private<script>secret</script><!-- hidden -->private<a class="story" href="/1?token=private" onclick="secret()">仅本地</a>',
        detail="<article><h1>真实标题</h1><p>联系方式</p></article>",
        authorized=True,
    )
    monkeypatch.setattr(settings, "COLLECTOR_AI_MODEL_ID", "")
    assert client.post("collector-drafts", json=data).json()["code"] != 0
    monkeypatch.setattr(settings, "COLLECTOR_AI_MODEL_ID", "sample")
    db = MagicMock()
    db.agent_models.find_one = AsyncMock(
        return_value=dict(base_url="https://model.invalid", model="test", api_key="test-key")
    )
    monkeypatch.setattr(management, "get_mongodb", lambda: db)
    session = MagicMock()
    monkeypatch.setattr(collector_draft.aiohttp, "ClientSession", session)
    session.return_value.__aenter__.return_value = MagicMock()
    request = session.return_value.__aenter__.return_value.post
    request.return_value.__aenter__.return_value = MagicMock()
    response = request.return_value.__aenter__.return_value
    response.status = 200
    for change in (
        {"authorized": False},
        {"start": "https://example.org/?token=private"},
        {"listing": "<a href='https://other.org/'>站外</a>"},
    ):
        assert client.post("collector-drafts", json={**data, **change}).json()["code"] != 0
    request.assert_not_called()
    for result in (
        {"links": 0, "title": 1, "body": 0, "code": "ignored"},
        {"links": True, "title": 1, "body": 0},
        {"links": 999, "title": 1, "body": 0},
        {"links": 0, "title": 1, "body": 0},
    ):
        payload = json.dumps({"choices": [{"message": {"content": json.dumps(result)}}]}).encode()
        response.content.iter_chunked.return_value.__aiter__.return_value = [payload]
        answer = client.post("collector-drafts", json=data).json()
        if answer["code"]:
            assert not list((tmp_path / "staging").glob("*/upload.json"))
            continue
        assert result == {"links": 0, "title": 1, "body": 0} and type(result["links"]) is int
    assert answer["code"] == 0, answer
    messages = json.dumps(request.call_args.kwargs["json"]["messages"], ensure_ascii=False)
    assert not request.call_args.kwargs["allow_redirects"]
    assert "example.org" not in messages and "测试日报" not in messages
    row = answer["data"]
    assert row["origin"] == "ai_rules" and row["operator"] == "tester"
    path = "uploads/" + row["id"]
    assert client.get(path).json()["data"]["state"] == "checking"
    review_once(tmp_path)
    state = client.get(path).json()["data"]
    assert state["state"] == "pending" and not published
    assert set(state["source"]) == {"manifest.json", "rules.json"}
    assert json.loads(state["source"]["rules.json"])["links"] == "a.story[href]"
    for private in ("secret", "private", "仅本地", "真实标题", "联系方式", "test-key", "hidden"):
        assert private not in messages + json.dumps(state, ensure_ascii=False)
    assert "suggested_sample" not in client.get("uploads").json()["data"]["items"][0]
    approval = dict(decision="approve", sha256=row["sha256"], sample=state["suggested_sample"])
    assert client.post(path + "/review", json=approval).json()["code"] == 0
    review_once(tmp_path)
    result = client.get(path).json()["data"]["result"]
    assert result["state"] == "tested" and result["preview"][0]["title"] == "样本文字"
    assert not published

    # 选择器必须区分文章与下一页，样本中不能保留链接的真实路径。
    data.update(
        version="1.0.1",
        listing=data["listing"] + '<a class="next" href="/private-page2">下页</a>',
        second_listing='<a class="story" href="/1?token=private#repeat">重复</a><a class="story" href="/private-page3">新增</a>',
    )
    for link_index in (1, 0):
        result = {"links": link_index, "title": 1, "body": 0, "next": 2}
        response.content.iter_chunked.return_value.__aiter__.return_value = [
            json.dumps({"choices": [{"message": {"content": json.dumps(result)}}]}).encode()
        ]
        answer = client.post("collector-drafts", json=data).json()
        assert (answer["code"] == 0) == (link_index == 0)
    row = answer["data"]
    assert row["requires_check"]
    path = "uploads/" + row["id"]
    review_once(tmp_path)
    state = client.get(path).json()["data"]
    assert json.loads(state["source"]["rules.json"])["next"] == "a.next[href]"
    assert "private" not in json.dumps(state)
    approval["sha256"] = row["sha256"]
    assert client.post(path + "/review", json=approval).json()["code"] != 0
    approval["sample"] = state["suggested_sample"]
    assert client.post(path + "/review", json=approval).json()["code"] == 0
    review_once(tmp_path)
    result = client.get(path).json()["data"]["result"]
    assert result["state"] == "tested", result
    assert result["check"]["pages"] == 2 and result["check"]["articles"] == 2
    assert result["check"]["duplicate_count"] == 1 and not published


@pytest.mark.skipif(not PYTHON.is_file(), reason="未配置组件共享虚拟环境")
def test_full_rule_comparison(tmp_path, platform_api):
    """第四条以后仍检查漏采、误采和正文，失败制品不可发布。"""
    client, published, _ = platform_api
    sample = json.loads(SAMPLE.read_bytes())
    config = sample["config"]
    pages = config["samples"]["example_news"]
    expected = config["rule_expectations"]["articles"]
    for i in range(2, 6):
        url = f"https://example.org/{i}"
        expected[url] = {"title": f"文章{i}", "contains": "内容"}
        if i < 5:
            pages["https://example.org/page2"] += f'<a class="story" href="/{i}">阅读</a>'
            pages[url] = f"<article><h1>文章{i}</h1>内容</article>"
    pages["https://example.org/4"] = "<article><h1>错误</h1>缺失</article>"
    pages["https://example.org/page2"] += '<a class="story" href="/menu?token=private">导航</a>'
    row = client.post(
        "uploads", content=package("1.4.0"), headers={"content-type": "application/zip"}
    ).json()["data"]
    path = "uploads/" + row["id"]
    review_once(tmp_path)
    approval = dict(decision="approve", sha256=row["sha256"], sample=sample)
    assert client.post(path + "/review", json=approval).json()["code"] == 0
    review_once(tmp_path)
    result = client.get(path).json()["data"]["result"]
    assert result["state"] == "failed" and "private" not in json.dumps(result)
    check = result["check"]
    assert check["articles"] == 4 and check["expected_articles"] == 5
    assert {issue["reason"] for issue in check["issues"]} == {"标题不符", "正文缺少预期文字", "误采", "漏采"}
    assert not published and not client.get("catalog").json()["data"]["versions"]


@pytest.mark.skipif(not PYTHON.is_file(), reason="未配置组件共享虚拟环境")
def test_json_collector_review(platform_api, tmp_path, monkeypatch):
    """验证字段编号约束、脱敏、跨页去重及人工批准前后隔离。"""
    client, published, _ = platform_api
    monkeypatch.setattr(settings, "COLLECTOR_AI_MODEL_ID", "sample")
    db = MagicMock()
    db.agent_models.find_one = AsyncMock(return_value={"model": "mock"})
    monkeypatch.setattr(management, "get_mongodb", lambda: db)
    answer = {"url": 0, "title": 1, "body": 2}
    choose = AsyncMock(return_value=answer)
    monkeypatch.setattr(collector_draft, "choose_rules", choose)
    first = {
        "private_link": "/first?key=private",
        "title": "真实标题",
        "body": "真实正文",
        "token": "private",
    }
    listing = {"data": {"items": [first], "nextUrl": "?page=2"}}
    second = {
        "data": {
            "items": [
                dict(first, private_link="/first?key=private#duplicate"),
                dict(first, private_link="/second"),
            ]
        }
    }
    data = dict(
        template="json_feed",
        site="feed",
        name="日报",
        section="新闻",
        version="1.0.0",
        start="https://example.org/feed",
        listing=json.dumps(listing),
        second_listing=json.dumps(second),
        authorized=True,
    )
    for change in (
        {"listing": "["},
        {"listing": "{}"},
        {"listing": json.dumps([first])},
        {"authorized": False},
    ):
        assert client.post("collector-drafts", json={**data, **change}).json()["code"] != 0
    choose.assert_not_awaited()
    for invalid in (
        dict(answer, code="pass"),
        dict(answer, url=True),
        dict(answer, url=2),
        dict(answer, url=1, title=0),
        dict(answer, body=9),
    ):
        choose.return_value = invalid
        assert client.post("collector-drafts", json=data).json()["code"] != 0
    choose.return_value = answer
    for bad in ("https://other.org/post", "https://user@example.org/post", "//other.org/"):
        changed = {**data, "second_listing": json.dumps({"data": {"items": [dict(first, private_link=bad)]}})}
        assert client.post("collector-drafts", json=changed).json()["code"] != 0
    assert not list((tmp_path / "staging").glob("*/upload.json"))
    response = client.post("collector-drafts", json=data).json()
    assert response["code"] == 0, response
    row = response["data"]
    path = "uploads/" + row["id"]
    assert row["origin"] == "ai_json_feed"
    review_once(tmp_path)
    state = client.get(path).json()["data"]
    assert state["state"] == "pending" and not published
    assert not client.get("catalog").json()["data"]["versions"]
    assert set(state["source"]) == {"collector.py", "manifest.json"}
    assert json.loads(state["source"]["manifest.json"])["runtime"] == "python"
    messages = json.dumps(choose.await_args.args[1], ensure_ascii=False)
    assert "example.org" not in messages and "private_link" not in messages
    for private in ("真实正文", "真实标题", "key=private", "?page=2"):
        assert private not in messages + json.dumps(state, ensure_ascii=False)
    approval = dict(decision="approve", sha256=row["sha256"], sample=state["suggested_sample"])
    assert row["requires_check"] and row["sample_pages"] == 2
    expectations = approval["sample"]["config"].pop("article_expectations")
    assert client.post(path + "/review", json=approval).json()["code"] != 0
    approval["sample"]["config"]["article_expectations"] = expectations
    assert client.post(path + "/review", json=approval).json()["code"] == 0
    review_once(tmp_path)
    result = client.get(path).json()["data"]["result"]
    assert result["state"] == "tested", result
    assert [r["title"] for r in result["preview"]] == ["样本文章 1", "样本文章 2"]
    assert not published

    assert result["check"]["pages"] == 2 and result["check"]["articles"] == 2
    assert result["check"]["duplicate_count"] == 1 and not result["check"]["errors"]

    # 替换占位样本后，直接核对根数组中的链接、标题、正文和去重结果。
    sample_rows = [
        {"title": "海岸观测", "href": "/stories/7", "content": "第一篇全文"},
        {"title": "重复", "href": "/stories/7#top", "content": "重复文章"},
    ]
    choose.return_value = {"url": 1, "title": 0, "body": 2}
    data.update(site="simple_feed", listing=json.dumps(sample_rows), second_listing="")
    created = client.post("collector-drafts", json=data).json()["data"]
    path = "uploads/" + created["id"]
    review_once(tmp_path)
    state = client.get(path).json()["data"]
    approval.update(sha256=created["sha256"], sample=state["suggested_sample"])
    approval["sample"]["config"]["samples"]["simple_feed"][data["start"]] = data["listing"]
    approval["sample"]["config"]["article_expectations"]["articles"] = {
        "https://example.org/stories/7": {"title": "海岸观测", "contains": "第一篇全文"}
    }
    assert client.post(path + "/review", json=approval).json()["code"] == 0
    review_once(tmp_path)
    result = client.get(path).json()["data"]["result"]
    assert result["state"] == "tested", result
    (article,) = result["preview"]
    assert article["url"] == "https://example.org/stories/7"
    assert article["title"] == "海岸观测" and article["raw_content"] == "第一篇全文"
    assert not published

    assert result["check"]["articles"] == 1 and result["check"]["duplicate_count"] == 1

    # 第四条内容错误、第五条缺失、多出一条非预期地址，均不能通过。
    data.update(version="1.0.1")
    created = client.post("collector-drafts", json=data).json()["data"]
    path = "uploads/" + created["id"]
    review_once(tmp_path)
    state = client.get(path).json()["data"]
    sample = state["suggested_sample"]
    config = sample["config"]
    config["article_expectations"]["articles"] = {
        f"https://example.org/{i}": {"title": str(i), "contains": "正文"} for i in range(1, 6)
    }
    config["samples"]["simple_feed"][data["start"]] = json.dumps(
        [{"title": str(i), "href": f"/{i}", "content": "正文"} for i in range(1, 4)]
        + [
            {"title": "错误", "href": "/4", "content": "错误"},
            {"title": "多采", "href": "/6?token=private", "content": "内容"},
        ]
    )
    approval.update(sha256=created["sha256"], sample=sample)
    assert client.post(path + "/review", json=approval).json()["code"] == 0
    review_once(tmp_path)
    result = client.get(path).json()["data"]["result"]
    assert result["state"] == "failed" and "private" not in json.dumps(result)
    assert {issue["reason"] for issue in result["check"]["issues"]} == {
        "漏采",
        "误采",
        "标题不符",
        "正文缺少预期文字",
    }
    assert data["version"] not in client.get("catalog").json()["data"]["versions"]["collector_simple_feed"]
    assert not published


@pytest.mark.skipif(not PYTHON.is_file(), reason="未配置组件共享虚拟环境")
def test_json_html_review(platform_api, tmp_path, monkeypatch):
    """验证组合模板的匿名候选、列表翻页、独立详情、去重和失败拦截。"""
    client, published, _ = platform_api
    monkeypatch.setattr(settings, "COLLECTOR_AI_MODEL_ID", "sample")
    db = MagicMock()
    db.agent_models.find_one = AsyncMock(return_value={"model": "mock"})
    monkeypatch.setattr(management, "get_mongodb", lambda: db)
    mapping = {"url": 0, "title": 1, "body": 0}
    choose = AsyncMock(return_value=mapping)
    monkeypatch.setattr(collector_draft, "choose_rules", choose)
    first = {
        "data": {"rows": [{"private_url": "/private-1"}, {"private_url": "/private-2"}], "next": "?page=2"}
    }
    second = {
        "data": {
            "rows": [
                {"private_url": "/private-1#fragment"},
                {"private_url": "/private-3"},
                {"private_url": "/private-4"},
            ]
        }
    }
    data = dict(
        template="json_html",
        site="combo",
        name="组合站点",
        section="新闻",
        version="1.0.0",
        start="https://example.org/api",
        listing=json.dumps(first),
        second_listing=json.dumps(second),
        authorized=True,
        detail="<article><h1>真实标题</h1><p>敏感正文</p><script>private</script></article>",
    )
    assert client.post("collector-drafts", json={**data, "detail": ""}).json()["code"] != 0
    choose.assert_not_awaited()
    for invalid in (
        dict(mapping, url=1),
        dict(mapping, title=0),
        dict(mapping, body=True),
        dict(mapping, code="pass"),
    ):
        choose.return_value = invalid
        assert client.post("collector-drafts", json=data).json()["code"] != 0
    choose.return_value = mapping
    bad = {
        **data,
        "second_listing": json.dumps({"data": {"rows": [{"private_url": "https://other.org/item"}]}}),
    }
    assert client.post("collector-drafts", json=bad).json()["code"] != 0
    assert not client.get("uploads").json()["data"]["items"]
    for index, case in enumerate(("placeholder", "real", "missing", "broken")):
        data["version"] = f"1.0.{index}"
        answer = client.post("collector-drafts", json=data).json()
        assert answer["code"] == 0, answer
        row = answer["data"]
        assert row["origin"] == "ai_json_html" and row["sample_pages"] == 2
        path = "uploads/" + row["id"]
        review_once(tmp_path)
        state = client.get(path).json()["data"]
        assert state["state"] == "pending" and not published
        features = choose.await_args.args[1]
        assert set(features) == {"fields", "detail"} and "private_url" not in json.dumps(features)
        assert set(state["source"]) == {"manifest.json", "collector.py"}
        sample = state["suggested_sample"]
        config = sample["config"]
        expected = config["article_expectations"]
        pages = config["samples"]["combo"]
        assert len(expected["pages"]) == 2 and len(expected["articles"]) == 4 and len(pages) == 6
        for private in ("真实标题", "敏感正文", "private-1", "page=2", "<script>"):
            assert private not in json.dumps(sample, ensure_ascii=False) + json.dumps(
                features, ensure_ascii=False
            )
        if case != "placeholder":
            for n, url in enumerate(expected["articles"], 1):
                pages[url] = f"<article><h1>标题{n}</h1><p>正文<strong>{n}</strong></p></article>"
                expected["articles"][url] = {"title": f"标题{n}", "contains": f"正文{n}"}
            if case == "missing":
                pages.pop(url)
            if case == "broken":
                pages[url] = "<article>缺失标题</article>"
        approval = dict(decision="approve", sha256=row["sha256"], sample=sample)
        assert client.post(path + "/review", json=approval).json()["code"] == 0
        review_once(tmp_path)
        result = client.get(path).json()["data"]["result"]
        assert "check" in result, result
        check = result["check"]
        assert check["pages"] == 2 and check["detail_requests"] == check["unique_details"] == 4
        assert check["duplicate_count"] == 1
        if case in ("missing", "broken"):
            assert result["state"] == "failed" and check["errors"] == 1
            assert result["failure_code"] == "comparison" and result["request_stats"]["detail"] == 4
            assert check["issues"][0]["url"] == url
            assert data["version"] not in client.get("catalog").json()["data"]["versions"]["collector_combo"]
        else:
            assert result["state"] == "tested" and check["articles"] == 4 and check["errors"] == 0
            if case == "real":
                assert result["preview"][0]["title"] == "标题1"
                assert "<strong>1</strong>" in result["preview"][0]["raw_content"]
    failed = client.get(path).json()["data"]
    assert failed["can_retry"] and failed["suggested_sample"] == sample
    assert "collector.py" in failed["source"]
    assert all(
        "suggested_sample" not in r and "source" not in r
        for r in client.get("uploads").json()["data"]["items"]
    )
    retry = dict(approval, decision="retry")
    for invalid in (
        approval,
        dict(retry, sha256="0" * 64),
        dict(retry, sample={"config": {}}),
        dict(retry, sample=dict(sample, outputs={"unsafe": {"type": "reference"}})),
    ):
        assert client.post(path + "/review", json=invalid).json()["code"] != 0
    pages[url] = "<article><h1>标题4</h1><p>正文4</p></article>"
    answer = client.post(path + "/review", json=retry).json()
    assert answer["code"] == 0, answer
    child = answer["data"]
    assert child["retry_of"] == row["id"] and child["attempt"] == 2 and child["sha256"] == row["sha256"]
    assert child["sample_pages"] == 2 and child["origin"] == "ai_json_html"
    assert client.post(path + "/review", json=retry).json()["code"] != 0
    parent = client.get(path).json()["data"]
    assert parent["retry_id"] == child["id"] and parent["result"] == failed["result"]
    assert "can_retry" not in parent
    review_once(tmp_path)
    retry_path = "uploads/" + child["id"]
    assert client.get(retry_path).json()["data"]["state"] == "testing"
    review_once(tmp_path)
    retested = client.get(retry_path).json()["data"]
    assert retested["state"] == "tested", retested
    assert retested["result"]["check"]["errors"] == 0
    assert retested["result"]["request_stats"]["detail"] == 4
    assert retested["previous_trial"]["check"]["errors"] == 1
    assert retested["previous_trial"]["failure_code"] == "comparison"
    assert "preview" not in retested["previous_trial"]
    diff = retested["sample_changes"]
    assert diff["responses"]["modified"] == 1
    assert diff["responses"]["items"][0]["address"] == url
    assert not diff["expectations"]["items"] and not diff["options_changed"]
    assert "缺失标题" not in json.dumps(retested, ensure_ascii=False)
    assert all(
        "sample_changes" not in r and "previous_trial" not in r
        for r in client.get("uploads").json()["data"]["items"]
    )
    old_sample = tmp_path / "staging" / row["id"] / (failed["review"]["sample"] + ".json")
    old_sample.write_bytes(b"{}")
    archived = client.get(retry_path).json()["data"]
    assert archived["state"] == "tested" and "sample_changes" not in archived
    assert archived["comparison_error"] and "previous_trial" in archived
    assert client.post(retry_path + "/review", json=retry).json()["code"] != 0
    assert not published


def test_json_explicit_pagination(platform_api, tmp_path, monkeypatch):
    """验证分页参数、脱敏游标、重复停止及两页请求上限。"""
    client, published, _ = platform_api
    monkeypatch.setattr(settings, "COLLECTOR_AI_MODEL_ID", "sample")
    db = MagicMock()
    db.agent_models.find_one = AsyncMock(return_value={"model": "mock"})
    monkeypatch.setattr(management, "get_mongodb", lambda: db)
    choose = AsyncMock(return_value={"url": 0, "title": 1, "body": 2})
    monkeypatch.setattr(collector_draft, "choose_rules", choose)
    start = "https://example.org/api"
    first = {
        "data": {"items": [dict(url="/a", title="甲", body="正文")]},
        "meta": {"next_cursor": "private-marker"},
    }
    second = {"data": {"items": [dict(url="/b", title="乙", body="正文")]}}
    data = dict(
        template="json_feed",
        site="paged",
        name="分页",
        section="新闻",
        version="1.0.0",
        start=start,
        listing=json.dumps(first),
        second_listing=json.dumps(second),
        authorized=True,
    )
    page = dict(mode="page", param="p", start=0)
    offset = dict(mode="offset", param="offset", start=10, size_param="limit", size=10)
    cursor = dict(mode="cursor", param="after", cursor_path="meta.next_cursor")
    for invalid in (
        dict(page, param="api_key"),
        dict(offset, size_param="offset"),
        dict(page, param="p&q"),
        dict(cursor, cursor_path="meta.missing"),
        dict(cursor, cursor_path="data.items"),
        dict(cursor, start=0),
        dict(cursor, cursor_path="data"),
    ):
        assert client.post("collector-drafts", json=dict(data, pagination=invalid)).json()["code"] != 0
    assert (
        client.post("collector-drafts", json=dict(data, pagination=page, second_listing="")).json()["code"]
        != 0
    )
    for policy in (
        dict(stop="short", short_size=2),
        dict(stop="has_more", flag_path="meta.next_cursor"),
        dict(stop="is_end", flag_path="data.items"),
        dict(stop="is_end", flag_path="meta.done"),
        dict(stop="default", short_size=1),
    ):
        assert (
            client.post("collector-drafts", json=dict(data, pagination=cursor, policy=policy)).json()["code"]
            != 0
        )
    choose.assert_not_awaited()
    for index, (paging, queries) in enumerate(
        (
            (page, ["?p=0", "?p=1"]),
            (offset, ["?offset=10&limit=10", "?offset=20&limit=10"]),
            (cursor, ["", "?after=%E6%A0%B7%E6%9C%AC+%2B%2F%3D%26"]),
            (
                dict(cursor, size_param="limit", size=15),
                ["?limit=15", "?after=%E6%A0%B7%E6%9C%AC+%2B%2F%3D%26&limit=15"],
            ),
        )
    ):
        if index == 3:
            choose.return_value = {"url": 0, "title": 1, "body": 0}
            data.update(template="json_html", detail="<article><h1>标题</h1><p>正文</p></article>")
        answer = client.post(
            "collector-drafts", json=dict(data, pagination=paging, version=f"1.0.{index}")
        ).json()
        assert answer["code"] == 0, answer
        row = answer["data"]
        path = "uploads/" + row["id"]
        review_once(tmp_path)
        state = client.get(path).json()["data"]
        assert state["state"] == "pending", state
        assert "private-marker" not in json.dumps([state, choose.await_args.args[1]])
        assert "next_cursor" not in json.dumps(choose.await_args.args[1])
        sample = state["suggested_sample"]
        config = sample["config"]
        urls = config["article_expectations"]["pages"]
        assert urls == [start + q for q in queries]
        if index >= 2:
            config["page"] = 5
        if index == 2:
            pages = config["samples"]["paged"]
            last = json.loads(pages[urls[1]])
            last["meta"] = json.loads(pages[urls[0]])["meta"]
            pages[urls[1]] = json.dumps(last)
        approval = dict(decision="approve", sha256=row["sha256"], sample=sample)
        assert client.post(path + "/review", json=approval).json()["code"] == 0
        review_once(tmp_path)
        result = client.get(path).json()["data"]["result"]
        assert result["state"] == "tested", result
        assert result["check"]["pages"] == 2
    data["listing"] = json.dumps(
        dict(first, meta={"more": True, "done": False}, data={"items": [dict(url="/a"), dict(url="/a")]})
    )
    data["second_listing"] = json.dumps(dict(second, meta={"more": True, "done": False}))
    assert (
        client.post(
            "collector-drafts", json=dict(data, pagination=page, policy=dict(request_budget=3))
        ).json()["code"]
        != 0
    )
    for index, policy in enumerate(
        (
            dict(stop="short", short_size=2),
            dict(stop="has_more", flag_path="meta.more"),
            dict(stop="is_end", flag_path="meta.done"),
            dict(max_pages=2),
            dict(stop="default"),
            dict(stop="is_end", flag_path="meta.done"),
        )
    ):
        answer = client.post(
            "collector-drafts",
            json=dict(data, pagination=page, policy=dict(policy, request_budget=4), version=f"1.1.{index}"),
        ).json()
        assert answer["code"] == 0, answer
        row = answer["data"]
        path = "uploads/" + row["id"]
        review_once(tmp_path)
        sample = client.get(path).json()["data"]["suggested_sample"]
        config = sample["config"]
        assert row["policy"]["request_budget"] == 4
        extra = config["article_expectations"]["articles"]
        extra["https://example.org/extra"] = {"contains": "额外正文"}
        rejected = client.post(
            path + "/review", json=dict(decision="approve", sha256=row["sha256"], sample=sample)
        )
        assert "请求预算" in rejected.text
        del extra["https://example.org/extra"]
        config["page"] = 5
        if index == 5:
            url = config["article_expectations"]["pages"][1]
            doc = json.loads(config["samples"]["paged"][url])
            doc["data"]["items"].append({"url": "/extra"})
            config["samples"]["paged"][url] = json.dumps(doc)
        approval = dict(decision="approve", sha256=row["sha256"], sample=sample)
        assert client.post(path + "/review", json=approval).json()["code"] == 0
        review_once(tmp_path)
        result = client.get(path).json()["data"]["result"]
        stats = result["request_stats"]
        assert stats["offline"] and stats["sent"] == 0 and stats["listing"] == 2
        assert stats["detail"] == (1 if index == 5 else 2)
        assert stats["total"] == stats["detail"] + 2
        if index < 4:
            assert result["state"] == "tested", result
            assert result["check"]["pages"] == 2 and result["check"]["detail_requests"] == 2
        else:
            assert result["failure_code"] == ("list_budget" if index == 4 else "detail_budget")
            assert "预算" in result["message"] and "/extra" not in str(result)
            assert result["state"] == "failed", result
    assert not published


@pytest.mark.skipif(not PYTHON.is_file(), reason="未配置组件共享虚拟环境")
def test_fixed_list_parameters(platform_api, tmp_path, monkeypatch):
    """核对固定参数只在列表使用，单页和四种翻页都通过真实审核进程。"""
    client, published, _ = platform_api
    monkeypatch.setattr(settings, "COLLECTOR_AI_MODEL_ID", "sample")
    db = MagicMock()
    db.agent_models.find_one = AsyncMock(return_value={"model": "mock"})
    monkeypatch.setattr(management, "get_mongodb", lambda: db)
    choose = AsyncMock(return_value={"url": 0, "title": 1, "body": 2})
    monkeypatch.setattr(collector_draft, "choose_rules", choose)
    start = "https://example.org/feed"
    first = dict(
        items=[dict(url="/a", title="标题", body="正文")], next="?channel=public&p=2", cursor="private-cursor"
    )
    second = dict(items=[dict(url="/b", title="标题", body="正文")])
    params = [dict(name="channel", value="public"), dict(name="filter", value="科技 +/&=100%")]
    query = "?channel=public&filter=%E7%A7%91%E6%8A%80+%2B%2F%26%3D100%25"
    data = dict(
        template="json_feed",
        site="fixed",
        name="固定参数",
        section="新闻",
        version="1.0.0",
        authorized=True,
        start=start,
        listing=json.dumps(first),
        second_listing=json.dumps(second),
        fixed_params=params,
    )
    offset = dict(mode="offset", param="offset", start=0, size_param="limit", size=10)
    for key in (
        "api-key",
        "x-auth",
        "api_sign",
        "to_ken",
        "Cookie",
        "signature",
        "authorization",
        "sessionId",
        "page&x",
        "url",
        "accessKey",
        "CHANNEL",
        "Offset",
        "LIMIT",
    ):
        invalid = dict(data, pagination=offset, fixed_params=[*params, dict(name=key, value="public")])
        assert client.post("collector-drafts", json=invalid).json()["code"] != 0, key
    for value in ("", "%E4%B8%AD", "token=private", "Bearer private", "https://other.org", "a\nb", "a" * 129):
        assert (
            client.post(
                "collector-drafts", json=dict(data, fixed_params=[dict(name="q", value=value)])
            ).json()["code"]
            != 0
        )
    for invalid in (
        dict(template="rules", detail="<h1>标题</h1>"),
        dict(start=start + "?key=private"),
        dict(listing=json.dumps(dict(first, next="?%63hannel=other"))),
        dict(fixed_params=[dict(name="node", value="中" * 128)]),
    ):
        assert client.post("collector-drafts", json={**data, **invalid}).json()["code"] != 0
    choose.assert_not_awaited()
    requests = []
    for index, (paging, suffixes) in enumerate(
        (
            (None, [""]),
            (None, ["", ""]),
            (dict(mode="page", param="p", start=1), ["&p=1", "&p=2"]),
            (offset, ["&offset=0&limit=10", "&offset=10&limit=10"]),
            (
                dict(mode="cursor", param="after", cursor_path="cursor"),
                ["", "&after=%E6%A0%B7%E6%9C%AC+%2B%2F%3D%26"],
            ),
            (None, ["", ""]),
        )
    ):
        draft = dict(data, version=f"1.0.{index}", pagination=paging)
        if not index:
            draft["second_listing"] = ""
        if index >= 4:
            choose.return_value = {"url": 0, "title": 1, "body": 0}
            draft.update(template="json_html", detail="<article><h1>标题</h1><p>正文</p></article>")
        response = client.post("collector-drafts", json=draft).json()
        assert response["code"] == 0, response
        features = json.dumps(choose.await_args.args[1], ensure_ascii=False)
        assert all(x not in features for x in ("public", "filter", "科技", "private-cursor"))
        requests.append((response["data"], suffixes))
    review_once(tmp_path)
    for index, (row, suffixes) in enumerate(requests):
        path = "uploads/" + row["id"]
        state = client.get(path).json()["data"]
        assert state["state"] == "pending", state
        sample = state["suggested_sample"]
        config = sample["config"]
        expected = config["article_expectations"]
        urls = expected["pages"]
        pages = config["samples"]["fixed"]
        assert urls[0] == start + query + suffixes[0]
        assert "private-cursor" not in json.dumps(state)
        assert all("channel=" not in url for url in expected["articles"])
        if index in (1, 5):
            assert urls[1] == "https://example.org/__csi_sample_page_2__" + query
            # 模拟真实下一页返回同名参数，保持业务查询项的原始编码。
            doc = json.loads(pages[urls[0]])
            doc["next"] = "?%63hannel=" + ("public" if index == 1 else "changed") + "&p=2&tag=a%2Fb"
            pages[urls[0]] = json.dumps(doc)
            next_url = start + query + "&p=2&tag=a%2Fb"
            pages[next_url] = pages.pop(urls[1])
            urls[1] = next_url
        else:
            assert urls == [start + query + suffix for suffix in suffixes]
        approval = dict(decision="approve", sha256=row["sha256"], sample=sample)
        assert client.post(path + "/review", json=approval).json()["code"] == 0
    review_once(tmp_path)
    for index, (row, suffixes) in enumerate(requests):
        result = client.get("uploads/" + row["id"]).json()["data"]["result"]
        if index == 5:
            assert result["state"] == "failed" and result["failure_code"] == "pagination", result
            assert result["request_stats"]["listing"] == 1
        else:
            assert result["state"] == "tested", result
            assert result["request_stats"]["listing"] == len(suffixes)
            assert result["request_stats"]["detail"] == (2 if index == 4 else 0)
    assert not published


@pytest.mark.skipif(not PYTHON.is_file(), reason="未配置组件共享虚拟环境")
def test_post_and_initial_cursor(platform_api, tmp_path, monkeypatch):
    """离线核对同址 POST 的实际请求体、首游标、页序及独立详情。"""
    client, published, _ = platform_api
    monkeypatch.setattr(settings, "COLLECTOR_AI_MODEL_ID", "sample")
    db = MagicMock()
    db.agent_models.find_one = AsyncMock(return_value={"model": "mock"})
    monkeypatch.setattr(management, "get_mongodb", lambda: db)
    choose = AsyncMock(return_value={"url": 0, "title": 1, "body": 2})
    monkeypatch.setattr(collector_draft, "choose_rules", choose)
    start = "https://example.org/api"
    first = dict(items=[dict(url="/a", title="甲", body="正文")], meta={"after": "原始游标"})
    second = dict(items=[dict(url="/b", title="乙", body="正文")])
    cursor = dict(
        mode="cursor",
        param="after",
        cursor_path="meta.after",
        initial_cursor="",
        page_param="pageNum",
        start=1,
        size_param="pageSize",
        size=50,
    )
    params = [dict(name="lang", value="zh-CN"), dict(name="channel", value="科技", location="body")]
    data = dict(
        template="json_feed",
        method="POST",
        site="posted",
        name="接口",
        section="新闻",
        version="1.0.0",
        start=start,
        listing=json.dumps(first),
        second_listing=json.dumps(second),
        authorized=True,
        fixed_params=params,
        pagination=cursor,
    )
    for patch in (
        dict(method="GET"),
        dict(pagination=None),
        dict(template="rules"),
        dict(listing=json.dumps(first["items"])),
        dict(pagination=dict(cursor, initial_cursor="Bearer private")),
        dict(pagination=dict(cursor, initial_cursor="原始游标")),
        dict(pagination=dict(cursor, page_param="AFTER")),
        dict(pagination=dict(cursor, page_param="channel")),
        dict(pagination=dict(cursor, page_param="")),
        dict(pagination=dict(mode="page", initial_cursor="1", param="page", start=1)),
        dict(fixed_params=[dict(name="Cookie", value="secret", location="body")]),
    ):
        assert client.post("collector-drafts", json={**data, **patch}).json()["code"] != 0, patch
    choose.assert_not_awaited()
    drafts = []
    for i, patch in enumerate(
        (
            dict(method="GET", fixed_params=[], pagination=dict(cursor, initial_cursor=0)),
            dict(second_listing="", pagination=None),
            dict(pagination=dict(mode="offset", param="offset", start=0, size_param="limit", size=20)),
            {},
            {},
            dict(template="json_html", detail="<article><h1>标题</h1><p>正文</p></article>"),
        )
    ):
        if i == 5:
            choose.return_value = {"url": 0, "title": 1, "body": 0}
        result = client.post("collector-drafts", json={**data, **patch, "version": f"1.0.{i}"}).json()
        assert result["code"] == 0, result
        assert "科技" not in json.dumps(choose.await_args.args[1], ensure_ascii=False)
        drafts.append(result["data"])
    review_once(tmp_path)
    for i, row in enumerate(drafts):
        path = "uploads/" + row["id"]
        state = client.get(path).json()["data"]
        assert state["state"] == "pending", state
        sample = state["suggested_sample"]
        assert "原始游标" not in json.dumps(sample, ensure_ascii=False)
        config = sample["config"]
        pages = config["article_expectations"]["pages"]
        if not i:
            assert pages[0] == start + "?after=0&pageNum=1&pageSize=50"
        else:
            entries = config["samples"]["posted"][start + "?lang=zh-CN"]
            assert len(set(pages)) == len(entries) == (1 if i == 1 else 2)
            if i == 1:
                assert entries[0]["request"] == {"channel": "科技"}
            if i == 2:
                assert [entry["request"]["offset"] for entry in entries] == [0, 20]
            if i >= 3:
                assert entries[0]["request"] == dict(channel="科技", after="", pageNum=1, pageSize=50)
                assert entries[1]["request"] == dict(
                    channel="科技", after=entries[0]["response"]["meta"]["after"], pageNum=2, pageSize=50
                )
            if i == 3:
                pages.reverse()
            if i == 4:
                entries[1]["request"]["pageNum"] = 3
        approval = dict(decision="approve", sha256=row["sha256"], sample=sample)
        assert client.post(path + "/review", json=approval).json()["code"] == 0
    review_once(tmp_path)
    for i, row in enumerate(drafts):
        result = client.get("uploads/" + row["id"]).json()["data"]["result"]
        assert result["state"] == ("failed" if i in (3, 4) else "tested"), result
        assert result["request_stats"]["listing"] == (1 if i == 1 else 2)
        assert result["request_stats"]["detail"] == (2 if i == 5 else 0)
        assert result["request_stats"]["sent"] == 0
    assert not published
