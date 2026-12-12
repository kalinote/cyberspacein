"""验证贴文沿用既有实体版本查询和差异对比契约。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from app.api.v1.endpoints import timeline as endpoint
from app.schemas.constants import EntityType


@pytest.fixture
def timeline_client(monkeypatch):
    """使用独立时间线路由和索引客户端隔离实际数据库。"""
    es = SimpleNamespace(search=AsyncMock(), get=AsyncMock())
    monkeypatch.setattr(endpoint, "get_es", lambda: es)
    app = FastAPI()
    app.include_router(endpoint.router, prefix="/api/v1")
    return TestClient(app), es


@pytest.mark.parametrize("entity_type", ["article", "forum", "post"])
def test_timeline_preserves_existing_history_query(timeline_client, entity_type):
    """三种实体沿用相同的来源标识、分页和采集时间排序规则。"""
    client, es = timeline_client
    es.search.return_value = {
        "hits": {
            "total": {"value": 2},
            "hits": [{"_id": "version-old", "_source": {
                "entity_type": entity_type, "source_id": "same-source",
                "crawled_at": "2026-10-16T08:00:00Z", "last_edit_at": None,
                "title": None if entity_type == "post" else "原有标题",
                "clean_content": "修改前的正文",
            }}],
        },
    }
    response = client.get(f"/api/v1/timeline/{entity_type}/same-source?page=2&page_size=1")
    assert response.status_code == 200
    body = response.json()
    assert (body["total"], body["page"], body["page_size"], body["total_pages"]) == (2, 2, 1, 2)
    item = body["items"][0]
    assert item["uuid"] == "version-old"
    assert item["entity_type"] == entity_type
    assert item["source_id"] == "same-source"
    assert item["title"] == ("" if entity_type == "post" else "原有标题")
    assert item["clean_content"] == "修改前的正文"
    assert item["last_edit_at"] == "2026-10-16T08:00:00Z"
    es.search.assert_awaited_once_with(index=entity_type, body={
        "query": {"bool": {
            "filter": [{"term": {"source_id.keyword": "same-source"}}],
            "must_not": [{"term": {"thread_type": "featured"}}],
        }},
        "sort": [{"crawled_at": {"order": "desc", "missing": "_last"}}],
        "from": 1, "size": 1,
    })


def test_post_timeline_returns_each_stored_version(timeline_client):
    """同一贴文的多个 UUID 分别返回，不把数据结构版本号当成内容版本。"""
    client, es = timeline_client
    es.search.return_value = {"hits": {"total": {"value": 2}, "hits": [
        {"_id": uuid, "_source": {
            "entity_type": "post", "source_id": "same-post", "data_version": 1,
            "crawled_at": timestamp, "clean_content": content,
        }}
        for uuid, timestamp, content in (
            ("new-version", "2026-10-18T08:00:00Z", "修改后的正文"),
            ("old-version", "2026-10-16T08:00:00Z", "修改前的正文"),
        )
    ]}}
    response = client.get("/api/v1/timeline/post/same-post")
    assert response.status_code == 200
    items = response.json()["items"]
    assert [item["uuid"] for item in items] == ["new-version", "old-version"]
    assert [item["clean_content"] for item in items] == ["修改后的正文", "修改前的正文"]


@pytest.mark.parametrize("entity_type", ["article", "forum", "post"])
def test_timeline_diff_reads_selected_version(timeline_client, entity_type):
    """版本对比读取指定 UUID 的原始内容，保留没有编辑时间时的时间回退。"""
    client, es = timeline_client
    es.get.return_value = {"_source": {
        "title": None if entity_type == "post" else "原有标题",
        "raw_content": '{"text":"修改前的正文"}',
        "last_edit_at": None, "crawled_at": "2026-10-16T08:00:00Z",
    }}
    response = client.get(f"/api/v1/timeline/{entity_type}/old-version/diff-compare")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["raw_content"] == '{"text":"修改前的正文"}'
    assert data["title"] == ("" if entity_type == "post" else "原有标题")
    assert data["last_edit_at"] == "2026-10-16T08:00:00Z"
    es.get.assert_awaited_once_with(
        index=entity_type, id="old-version",
        _source_includes=["raw_content", "last_edit_at", "title", "update_at", "crawled_at"],
    )


def test_media_only_post_allows_empty_comparison_content(timeline_client):
    """只有媒体且正文为空的贴文仍可打开版本对比。"""
    client, es = timeline_client
    es.get.return_value = {"_source": {"title": None, "raw_content": None}}
    response = client.get("/api/v1/timeline/post/media-version/diff-compare")
    assert response.status_code == 200
    assert response.json()["data"] == {"title": "", "raw_content": "", "last_edit_at": None}


def test_timeline_rejects_platform(timeline_client):
    """时间线支持贴文，拒绝平台类型。"""
    client, es = timeline_client
    assert EntityType("post") == EntityType.POST
    response = client.get("/api/v1/timeline/platform/source-1")
    assert response.status_code == 422
    es.search.assert_not_awaited()
