"""验证安全模式在各实体读取入口生效，并限定在当前请求。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.endpoints import article, forum, overview, platform, post, search, studio, timeline
from app.core.safe_mode import safe_mode
from app.middleware.response import ResponseMiddleware
from app.schemas.evidence import EvidenceEntityRef
from app.service import evidence, search as search_service


HEADERS = {"X-Safe-Mode": "1"}
FILTER = {"term": {"nsfw": False}}


@pytest.fixture
def client_es(monkeypatch):
    """挂载实际路由和中间件，用内存替身记录检索条件。"""
    app = FastAPI()
    app.add_middleware(ResponseMiddleware)
    es = SimpleNamespace(get=AsyncMock(), search=AsyncMock(return_value={
        "hits": {"total": {"value": 0}, "hits": []}
    }))
    for endpoint in [article, forum, post, search, overview, timeline, platform]:
        monkeypatch.setattr(endpoint, "get_es", lambda: es)
        app.include_router(endpoint.router)
    monkeypatch.setattr(search_service, "embed_query_async", AsyncMock(return_value=[0.1]))
    monkeypatch.setattr(forum.PlatformModel, "find_one", AsyncMock(return_value=None))
    with TestClient(app) as client:
        yield client, es


@pytest.mark.parametrize("mode", ["keyword", "vector", "hybrid"])
def test_search_overrides_template_only_in_safe_request(client_es, mode):
    """关键词、向量和混合检索均在分页之前覆盖原筛选条件。"""
    client, es = client_es
    params = {"keywords": "测试", "search_mode": mode, "nsfw": True}
    result = client.post("/search/entity", json=params, headers=HEADERS)
    assert result.json()["code"] == 0
    assert "X-Safe-Mode" in result.headers["vary"]
    assert es.search.await_count == (2 if mode == "hybrid" else 1)
    for call in es.search.await_args_list:
        query = call.kwargs["body"]["query"]
        clauses = query["knn"]["filter"] if "knn" in query else query
        assert FILTER in clauses["bool"]["must"]
        assert {"term": {"nsfw": True}} not in clauses["bool"]["must"]
    client.post("/search/entity", json={"nsfw": True})
    assert es.search.await_args.kwargs["body"]["query"]["bool"]["filter"] == [{"term": {"nsfw": True}}]


@pytest.mark.parametrize("path", [
    "/article/detail/a", "/forum/detail/a", "/post/detail/a", "/timeline/post/a/diff-compare"
])
def test_direct_read_blocks_restricted_and_unknown(client_es, path):
    """安全模式下详情和版本对比不会泄露标题与正文。"""
    client, es = client_es
    for flags in ({"nsfw": True}, {}, {"nsfw": None}):
        es.get.return_value = {"_source": {**flags, "title": "测试标题", "raw_content": "原文"}}
        response = client.get(path, headers=HEADERS).json()
        assert response["code"] == 240451 and response["data"] is None
    if "diff-compare" in path:
        assert "nsfw" in es.get.await_args.kwargs["_source_includes"]
        es.get.return_value = {"_source": {"nsfw": False, "raw_content": "可见内容"}}
        assert client.get(path, headers=HEADERS).json()["data"]["raw_content"] == "可见内容"


@pytest.mark.parametrize("path", [
    "/overview/latest-intelligence", "/forum/comments?platform=test&source_id=a", "/timeline/forum/a",
])
def test_filter_before_aggregation_and_pagination(client_es, path):
    """独立列表保留原始查询并预先限制可见内容。"""
    client, es = client_es
    assert client.get(path, headers=HEADERS).json()["code"] == 0
    query = es.search.await_args.kwargs["body"]["query"]["bool"]
    assert query["filter"] == [FILTER]
    assert query["must"]


def test_platform_tag_blocks_detail(client_es):
    """平台直接访问使用独立标签，并忽略大小写和空白。"""
    client, _ = client_es
    platform.PlatformModel.find_one.return_value = SimpleNamespace(tags=["测试", " nsfw "])
    response = client.get("/platform/detail/a", headers=HEADERS).json()
    assert response["code"] == 240451 and response["data"] is None


@pytest.mark.asyncio
async def test_studio_rechecks_cached_titles(monkeypatch):
    """已缓存的关联标题也需验证，索引不可用时仅保留非实体记录。"""
    db = Mock()
    rows = [{"kind": kind, "identity": key, "key": key, "state": "linked", "label": key}
            for kind, key in [("post", "safe"), ("post", "hidden"), ("wiki", "wiki")]]
    db.intel_links.find.return_value.sort.return_value.to_list = AsyncMock(return_value=rows)
    es = SimpleNamespace(search=AsyncMock(return_value={
        "hits": {"hits": [{"_index": "post", "_id": "safe", "_source": {}}]}
    }))
    monkeypatch.setattr(studio, "get_mongodb", lambda: db)
    monkeypatch.setattr(studio, "get_es", lambda: es)
    token = safe_mode.set(True)
    try:
        assert await studio.target_links({}, check_visibility=True) == [rows[0], rows[2]]
        body = es.search.await_args.kwargs["body"]
        assert body["query"]["bool"]["filter"] == [FILTER]
        assert "clean_content" not in body["_source"]
        es.search.side_effect = RuntimeError("索引不可用")
        assert await studio.target_links({}, check_visibility=True) == [rows[2]]
        db.intel_links.bulk_write.assert_not_called()
    finally:
        safe_mode.reset(token)


@pytest.mark.asyncio
async def test_evidence_preserves_reference_without_content(monkeypatch):
    """受限证据只保留节点标识，避免将标题和正文返回给图预览。"""
    ref = EvidenceEntityRef(entity_type="article", uuid="a")
    source = {"nsfw": True, "title": "原始标题", "clean_content": "原文"}
    es = SimpleNamespace(get=AsyncMock(return_value={"_source": source}))
    monkeypatch.setattr(evidence, "get_es", lambda: es)
    monkeypatch.setattr(evidence, "require_content_access", AsyncMock())
    token = safe_mode.set(True)
    try:
        result = await evidence.read_entity(ref, None)
        assert result["uuid"] == "a" and result["missing"]
        assert "clean_content" not in result and result["title"] != source["title"]
        assert "nsfw" in es.get.await_args.kwargs["_source_includes"]
    finally:
        safe_mode.reset(token)
