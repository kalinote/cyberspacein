"""A03 至 A05 的真实存储回归。"""

import pytest

from app.core.exceptions import ForbiddenException
from app.core.safe_mode import safe_mode
from app.service.analyst.access import AnalysisScope, session_filter, tool_permissions
from app.service.analyst.utils.entity_modify import commit_entity, preview_entity


@pytest.mark.asyncio
async def test_atomic_edits_and_safe_content(database, isolated_index):
    """验证脚本删除、数组、版本冲突和安全内容的真实存储结果。"""
    es, index = isolated_index
    original = {
        "tags": ["甲"], "keywords": ["原有"], "nsfw": False,
        "entities": {"person": ["甲"], "company": ["乙"]},
        "raw_content": "采集原文", "safe_raw_content": "<p>初版</p>",
    }
    await es.index(index=index, id="a", document=original)
    changes = [
        {"field": "tags", "action": "remove"},
        {"field": "entities.person", "action": "remove"},
        {"field": "keywords", "action": "append", "value": "新增"},
        {"field": "keywords", "action": "remove", "value": "原有"},
    ]
    preview = await preview_entity("article", "a", changes, "验收")
    assert (await commit_entity(preview, "user", "op1")).status == "success"
    assert (await commit_entity(preview, "user", "op2")).status == "conflict"
    doc = (await es.get(index=index, id="a"))["_source"]
    assert doc["entities"] == {"company": ["乙"]} and "tags" not in doc
    assert doc["keywords"] == ["新增"]
    safe = await preview_entity("article", "a", [
        {"field": "safe_raw_content", "action": "set", "value": '<p onclick="test">安全修订</p>'},
    ], "验收")
    assert safe["diff"][0]["after"] == "<p>安全修订</p>"
    receipt = await commit_entity(safe, "user", "op3")
    assert receipt.status == "success"
    assert (await commit_entity(safe, "user", "op4")).status == "conflict"
    edit = await database.safe_content_edits.find_one({"_id": "article:a"})
    assert edit["operation_id"] == "op3" and edit["version"] == receipt.revision
    assert edit["content"] == "<p>安全修订</p>" and edit["updated_by"] == "user"
    assert (await es.get(index=index, id="a"))["_source"] == doc
    preview = await preview_entity("article", "a", [changes[2]], "模拟并发")
    await es.update(index=index, id="a", doc={"keywords": ["他人修改"]})
    assert (await commit_entity(preview, "user", "op5")).status == "conflict"
    assert (await es.get(index=index, id="a"))["_source"]["keywords"] == ["他人修改"]


@pytest.mark.asyncio
async def test_resource_visibility_and_search(database):
    """同一查询约束总数和正文，验证无归属、非成员、撤权和安全模式。"""
    read = "operation:content:article:read"
    actor = AnalysisScope("u", frozenset({read}), ("shared", "main"), ("shared",))
    await database.nanobot_sessions.insert_many([
        {"_id": "mine", "workspace_id": "main", "owner_user_id": "u", "safe_mode": False},
        {"_id": "other", "workspace_id": "main", "owner_user_id": "x", "safe_mode": True},
        {"_id": "shared", "workspace_id": "shared", "owner_user_id": "x", "safe_mode": True,
         "required_permissions": [read]},
        {"_id": "legacy", "workspace_id": "shared", "initiator_user_id": "u"},
        {"_id": "outside", "workspace_id": "private", "owner_user_id": "u"},
    ])
    assert set(await database.nanobot_sessions.distinct("_id", session_filter(actor=actor))) == {"mine", "shared"}
    token = safe_mode.set(True)
    try:
        assert await database.nanobot_sessions.distinct("_id", session_filter(actor=actor)) == ["shared"]
        revoked = AnalysisScope("u", frozenset(), actor.workspaces, actor.shared)
        assert await database.nanobot_sessions.count_documents(session_filter(actor=revoked)) == 0
    finally:
        safe_mode.reset(token)
    params = {"entity_type": ["forum", "post", "article"]}
    assert tool_permissions(actor, "search_entities", params) == {read}
    assert params["entity_type"] == ["article"]
    with pytest.raises(ForbiddenException):
        tool_permissions(actor, "get_entity", {"entity_type": "post"})
    with pytest.raises(ForbiddenException):
        tool_permissions(actor, "modify_entity", {"entity_type": "article", "modifications": [{"field": "tags"}]})
