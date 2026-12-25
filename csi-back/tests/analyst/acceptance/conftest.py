"""分析验收仅使用本次测试生成的库、索引和会话编号。"""

import os
from uuid import uuid4

import pytest
from beanie import init_beanie
from elasticsearch import AsyncElasticsearch
from motor.motor_asyncio import AsyncIOMotorClient

from app.core.config import settings
from app.db import mongodb
from app.models import get_all_models
from app.service import safe_content
from app.service.analyst.utils import entity_modify


@pytest.fixture
async def database(monkeypatch):
    """使用独立库和真实唯一索引，结束时只清理本次生成的库。"""
    if os.environ.get("CSI_ANALYSIS_ACCEPTANCE") != "1":
        pytest.skip("需显式开启独立存储验收")
    options = {"serverSelectionTimeoutMS": 5000}
    if settings.MONGODB_USERNAME and settings.MONGODB_PASSWORD:
        options.update(username=settings.MONGODB_USERNAME, password=settings.MONGODB_PASSWORD)
    client = AsyncIOMotorClient(settings.MONGODB_URL, **options)
    name = f"csi_analysis_test_{uuid4().hex}"
    db = client[name]
    monkeypatch.setattr(mongodb, "mongodb_db", db)
    models = get_all_models()
    # Beanie 把集合连接绑定到模型类。验收库关闭后必须恢复原绑定，避免污染后续行动测试。
    for model in models:
        monkeypatch.setattr(model, "_document_settings", model._document_settings)
    try:
        await init_beanie(database=db, document_models=models)
        yield db
    finally:
        if db.name == name and name.startswith("csi_analysis_test_"):
            await client.drop_database(name)
        client.close()


@pytest.fixture
async def isolated_index(database, monkeypatch):
    """强制将所有读写映射到新建的临时索引。"""
    name = f"csi_analysis_test_{uuid4().hex}"
    client = AsyncElasticsearch(
        hosts=[settings.ELASTICSEARCH_URL],
        basic_auth=(settings.ELASTICSEARCH_USER, settings.ELASTICSEARCH_PASSWORD)
        if settings.ELASTICSEARCH_USER else None,
        verify_certs=False, ssl_show_warn=False, max_retries=0,
    )

    class Index:
        async def get(self, *, index, **kwargs):
            """仅从隔离索引按编号读回。"""
            assert index == "article"
            return await client.get(index=name, **kwargs)

        async def update(self, *, index, **kwargs):
            """仅更新隔离索引内的测试实体。"""
            assert index == "article"
            return await client.update(index=name, **kwargs)

    created = False
    try:
        await client.indices.create(index=name, settings={"number_of_replicas": 0})
        created = True
        monkeypatch.setattr(entity_modify, "get_es", Index)
        monkeypatch.setattr(safe_content, "get_es", Index)
        yield client, name
    finally:
        if created and name.startswith("csi_analysis_test_"):
            await client.indices.delete(index=name)
        await client.close()


@pytest.fixture
async def runtime(database, monkeypatch, tmp_path):
    """实际装配引擎和 Worker，仅使用固定模型响应，所有业务写入在随机库中。"""
    from app.core.config import settings
    from app.models.auth.user import UserModel
    from app.service.analyst import service
    from app.service.nanobot.providers.base import LLMResponse

    for name in ("user", "reviewer"):
        await UserModel(_id=name, username=name, display_name="验收账号", password_hash="不可用", is_system=True).insert()
    tools = ["evidence_create", "evidence_read", "get_current_time", "modify_entity", "write_todos"]
    await database.nanobot_workspaces.insert_one({
        "_id": "space", "name": "验收", "model_config_ids": ["model"], "prompt_template_ids": ["template"],
        "enabled_tools": tools,
    })
    await database.nanobot_agents.insert_one({
        "_id": "agent", "workspace_id": "space", "name": "引擎", "model_config_id": "model",
        "prompt_template_id": "template", "tools": tools,
    })
    await database.agent_models.insert_one({
        "_id": "model", "name": "验收模型", "model": "fixture", "base_url": "http://127.0.0.1:1", "api_key": "invalid",
    })
    await database.agent_prompt_templates.insert_one({
        "_id": "template", "name": "模板", "description": "验收", "system_prompt": "仅用于隔离验收", "user_prompt": "分析",
    })
    monkeypatch.setattr(settings, "NANOBOT_RUNTIME_POLL_SECONDS", 0.1)
    monkeypatch.setattr(settings, "NANOBOT_AGENT_MAX_PARALLEL_SESSIONS", 0)
    monkeypatch.setattr(settings, "NANOBOT_RUNTIME_MAX_ATTEMPTS", 1)
    monkeypatch.setattr(service, "_SANDBOX_ROOT", tmp_path, raising=False)
    responses, calls = [], []

    async def simulate(provider, **kwargs):
        """响应序列一旦耗尽立即失败，检测意外重复调用。"""
        calls.append(list(kwargs["messages"]))
        assert responses, "模型不应重复执行"
        response = responses.pop(0)
        if isinstance(response, str):
            response = LLMResponse(response, usage={"prompt_tokens": 5, "completion_tokens": 3})
        if kwargs.get("on_content_delta") and response.content and response.finish_reason != "error":
            await kwargs["on_content_delta"](response.content)
        return response

    for method in ("chat_stream_with_retry", "chat_with_retry"):
        monkeypatch.setattr(service.OpenAICompatProvider, method, simulate)
    yield responses, calls


@pytest.fixture
async def sample(database):
    """固定两个可定位来源、一条反证和一个待验证假设。"""
    await database.wiki_pages.insert_one({
        "_id": "page", "title": "活动", "revision": 2,
        "content_tree": {"section": "main", "content": "活动于五月启动。", "children": []},
    })
    await database.evidence_chains.insert_one({
        "_id": "chain", "deleted": False, "revision": 3, "edges": [],
        "nodes": [{"id": "n", "label": "四月已开始筹备", "description": "筹备并非正式启动"}],
    })
    return {
        "type": "report", "version": 1, "summary": "报道显示活动于五月启动，筹备日期有别。",
        "conclusions": [
            {"id": "f1", "kind": "fact", "text": "五月启动", "verification": "核对原文",
             "evidence": [{"kind": "wiki", "id": "page", "version": "2", "field": "content",
                           "section": "main", "offset": 3, "quote": "五月启动"}]},
            {"id": "i1", "kind": "inference", "text": "活动可能有筹备期", "confidence": "medium",
             "reasoning": "标注日期与正文日期不同，筹备不等于启动",
             "evidence": [{"kind": "evidence", "id": "chain", "node_id": "n", "version": "3",
                           "field": "label", "offset": 0, "quote": "四月"}],
             "counterevidence": [{"kind": "evidence", "id": "chain", "node_id": "n", "version": "3",
                                   "field": "description", "offset": 0, "quote": "筹备并非正式启动"}]},
            {"id": "h1", "kind": "hypothesis", "text": "也许更早开始筹备",
             "gap": "未找到正式时间表", "next_action": "查找公告"},
        ],
        "uncertainties": ["未找到筹备日"], "recommendations": ["核对公告"],
    }
