"""调度中心读取与审核边界。"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, AsyncMock

import pytest

from app.api.v1.endpoints.action import management
from app.core.config import settings
from app.service.component.trial_comparison import compare_samples
from app.core.route_permissions import ROUTE_PERMISSIONS


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    """把所有写操作限制到临时目录。"""
    monkeypatch.setattr(settings, "LOCAL_COMPONENT_CATALOG", str(tmp_path / "catalog.json"))
    monkeypatch.setattr(settings, "LOCAL_COMPONENT_INBOX", str(tmp_path))
    return tmp_path


class Upload:
    def __init__(self, payload):
        """模拟已鉴权的上传请求。"""
        self.state = SimpleNamespace(auth_context=SimpleNamespace(user=SimpleNamespace(id="admin")))
        self.payload = payload

    async def stream(self):
        """将 ZIP 文件头拆到两个块内。"""
        yield self.payload[:2]
        yield self.payload[2:]


@pytest.mark.asyncio
async def test_bound_review(inbox):
    """审核只能绑定校验后的摘要，禁止生产输出和重复决定。"""
    request = Upload(b"PK\x03\x04sample")
    record = (await management.upload_package(request)).data
    upload_id = record["id"]
    job = inbox / upload_id
    body = management.Review(sha256=record["sha256"], decision="approve", sample={"config": {}})
    assert (await management.review_upload(upload_id, body, request)).code != 0
    (job / "inspection.json").write_text(json.dumps({"state": "pending"}))
    (job / "source.json").write_text('{"main.py":"pass"}')
    assert (await management.review_detail(upload_id)).data["source"] == {"main.py": "pass"}
    assert "source" not in (await management.uploads()).data["items"][0]
    for bad in (
        {"sha256": "a" * 64},
        {"sample": {"outputs": {"a": "b"}}},
        {"sample": {"inputs": {"k": {"type": "reference"}}}},
    ):
        assert (await management.review_upload(upload_id, body.model_copy(update=bad), request)).code != 0
    assert (await management.review_upload(upload_id, body, request)).code == 0
    assert (await management.review_upload(upload_id, body, request)).code != 0
    assert (await management.review_detail(upload_id)).data["state"] == "testing"
    assert (await management.review_detail("../" + upload_id)).code != 0


@pytest.mark.asyncio
async def test_invalid_upload(inbox, monkeypatch):
    """关闭收件箱、格式不匹配和超限上传不产生暂存文件。"""
    monkeypatch.setattr(management, "MAX_PACKAGE", 6)
    assert (await management.upload_package(Upload(b"PK\x03\x04abc"))).code != 0
    assert (await management.upload_package(Upload(b"abc"))).code != 0
    monkeypatch.setattr(settings, "LOCAL_COMPONENT_INBOX", "")
    assert (await management.upload_package(Upload(b"PK\x03\x04"))).code != 0
    assert not list(inbox.iterdir())


@pytest.mark.asyncio
async def test_runs_and_permissions(monkeypatch):
    """确认分页、过滤、最小投影与管理权限分离。"""
    db = MagicMock()
    monkeypatch.setattr(management, "get_mongodb", lambda: db)
    for phase, collection in [("waiting", db.action_instance_nodes), ("running", db.component_runs)]:
        collection.aggregate.return_value.to_list = AsyncMock(return_value=[{"id": i} for i in range(31)])
        result = await management.runtime_runs(phase, "local", "a.*", 2)
        assert result.data["more"] and len(result.data["items"]) == 30
        pipeline = collection.aggregate.call_args.args[0]
        assert {"$skip": 30} in pipeline
        if phase == "running":
            assert pipeline[-1]["$project"]["request_stats"] == "$outputs.request_stats"
            export = pipeline[-1]["$project"]["output_file"]["$cond"]
            assert export[1:] == ["$outputs.output_file", "$$REMOVE"]
            assert {"$eq": ["$execution_backend", "local"]} in export[0]["$and"]
        assert pipeline[4]["$match"]["action.visibility"] == {"$ne": "embedded"}
        assert "outputs" not in pipeline[-1]["$project"]
        assert "configs" not in pipeline[-1]["$project"]
    routes = [item for item in ROUTE_PERMISSIONS if item.path.startswith("/action/local/uploads")]
    routes.extend(item for item in ROUTE_PERMISSIONS if item.path == "/action/local/collector-drafts")
    assert len(routes) == 5
    assert all(item.permission == "operation:action:local-component:update" for item in routes)


@pytest.mark.asyncio
async def test_retry_race(inbox):
    """同一失败记录的并发复测只登记一次，保留上次结果和本次审核约束。"""
    request = Upload(b"PK\x03\x04sample")
    record = (await management.upload_package(request)).data
    folder = inbox / record["id"]
    inspection = dict(
        state="pending",
        sha256=record["sha256"],
        environment="a" * 64,
        manifest={"type": "collector", "runtime": "python"},
    )
    (folder / "inspection.json").write_text(json.dumps(inspection))
    (folder / "source.json").write_text('{"collector.py":"pass"}')
    body = management.Review(sha256=record["sha256"], decision="approve", sample={"config": {"page": 2}})
    assert (await management.review_upload(folder.name, body, request)).code == 0
    (folder / "claimed").touch()
    (folder / "result.json").write_text('{"state":"failed"}')
    retry = body.model_copy(update={"decision": "retry"})
    replies = await asyncio.gather(*(management.review_upload(folder.name, retry, request) for _ in range(4)))
    success = [r.data for r in replies if r.code == 0]
    assert len(success) == 1
    child = inbox / success[0]["id"]
    assert child.is_dir() and len(list(inbox.iterdir())) == 2
    assert success[0]["retry_environment"] == inspection["environment"]
    assert (child / "package.zip").read_bytes() == request.payload
    assert (folder / "result.json").read_text() == '{"state":"failed"}'
    assert (await management.review_detail(folder.name)).data["retry_id"] == child.name


@pytest.mark.parametrize("runtime,key", [("python", "article_expectations"), ("rules", "rule_expectations")])
def test_trial_sample_comparison(runtime, key):
    """同路径不同分页保留独立页序，报告只含摘要、字段类别与脱敏地址。"""
    first = "https://example.org/news?p=private1"
    second = "https://example.org/news?p=private2"
    article = "https://example.org/story#private"
    manifest = dict(runtime=runtime, id="demo")
    before = {
        "inputs": {"private": False},
        "config": {
            "samples": {
                "demo": {
                    first: "private",
                    second: "[]",
                    article: "old",
                    "https://user:private@example.org/": "old",
                }
            },
            key: {"pages": [first, second], "articles": {article: {"title": "private", "contains": "old"}}},
        },
    }
    after = {
        "inputs": {"private": 0},
        "config": {
            "samples": {
                "demo": {first: "new", second: "[]", article: "old", "https://example.org/new": "private"}
            },
            key: {"pages": [second, first], "articles": {article: {"title": "new"}}},
        },
    }
    diff = compare_samples(before, after, manifest)
    assert diff["options_changed"] and diff["pages_changed"] and diff["removed_checks"] == 1
    responses = diff["responses"]
    assert responses["added"] == responses["removed"] == responses["modified"] == 1
    changed = next(item for item in responses["items"] if item["action"] == "modified")
    assert changed["address"] == "https://example.org/news" and (
        changed["before_page"],
        changed["after_page"],
    ) == (1, 2)
    assert diff["expectations"]["items"][0]["fields"] == ["title", "contains"]
    assert "private" not in json.dumps(diff)
    clean = compare_samples(before, before, manifest)
    assert clean["removed_checks"] == 0 and not clean["options_changed"] and not clean["responses"]["items"]


def test_trial_sample_limit():
    """只保留前二十处变化，完整统计包含结构化离线响应。"""
    samples = {f"https://example.org/{n}": [{"request": {"a": 1}, "response": {}}] for n in range(30)}
    summary = compare_samples(
        {}, {"config": {"samples": {"demo": samples}}}, {"id": "demo", "runtime": "python"}
    )
    assert summary["responses"]["added"] == 30
    assert len(summary["responses"]["items"]) == 20


@pytest.mark.asyncio
async def test_adjacent_trial_comparison(inbox):
    """连续两次复测仅读取相邻记录，历史关联错误时仍保留当前结果。"""
    request = Upload(b"PK\x03\x04demo")
    row = (await management.upload_package(request)).data
    inspection = dict(
        state="pending",
        sha256=row["sha256"],
        environment="a" * 64,
        manifest={"type": "collector", "id": "demo", "runtime": "python"},
    )
    paths = []
    for index in range(3):
        sample = {
            "config": {"samples": {"demo": {"https://example.org/news": "old" if not index else "new"}}}
        }
        if index:
            body = management.Review(sha256=row["sha256"], decision="retry", sample=sample)
            row = (await management.review_upload(row["id"], body, request)).data
        folder = inbox / row["id"]
        paths.append(folder)
        (folder / "inspection.json").write_text(json.dumps(inspection))
        (folder / "source.json").write_text('{"collector.py":"pass"}')
        if not index:
            body = management.Review(sha256=row["sha256"], decision="approve", sample=sample)
            assert (await management.review_upload(row["id"], body, request)).code == 0
        (folder / "claimed").touch()
        (folder / "result.json").write_text(
            json.dumps({"state": "failed" if index < 2 else "tested", "message": str(index)})
        )
    assert (await management.review_detail(paths[1].name)).data["sample_changes"]["responses"][
        "modified"
    ] == 1
    (paths[0] / "result.json").write_bytes(b"{}")
    latest = (await management.review_detail(paths[2].name)).data
    assert latest["previous_trial"] == {"message": "1"}
    assert not latest["sample_changes"]["responses"]["items"]
    (paths[1] / "inspection.json").write_text(json.dumps(dict(inspection, environment="b" * 64)))
    latest = (await management.review_detail(paths[2].name)).data
    assert latest["comparison_error"] and latest["state"] == "tested"
    assert "previous_trial" not in latest and "sample_changes" not in latest
