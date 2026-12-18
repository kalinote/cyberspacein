"""验证分析实体字段白名单、删除语义、并发版本和读回。"""

from unittest.mock import AsyncMock

import pytest
from elasticsearch.exceptions import ConflictError, NotFoundError

from app.service.analyst.utils import entity_modify as em


def test_exact_patch_without_source_mutation():
    """嵌套删除保留兄弟字段，显式 null、删除、数组元素移除严格区分。"""
    source = {"tags": ["旧"], "keywords": ["甲"], "entities": {"person": ["甲"], "company": ["乙"]}}
    patch = em.apply_modifications_to_source(source, [
        {"field": "tags", "action": "remove"},
        {"field": "keywords", "action": "set", "value": None},
        {"field": "entities.person", "action": "remove"},
        {"field": "entities.company", "action": "append", "value": "丙"},
        {"field": "entities.company", "action": "append", "value": "丙"},
        {"field": "entities.company", "action": "remove", "value": "乙"},
    ])
    assert patch["deleted"] == ["tags"]
    assert patch["set"] == {"keywords": None, "entities": {"company": ["丙"]}}
    assert source["entities"]["person"] == ["甲"]
    assert patch["diff"][0]["deleted"] and not patch["diff"][1]["deleted"]


@pytest.mark.parametrize("change", [
    {"field": "title", "action": "set", "value": "新标题"},
    {"field": "entities..person", "action": "remove"},
    {"field": "entities.person", "action": "set", "value": 123},
    {"field": "tags", "action": "append", "value": None},
    {"field": "tags", "action": "remove", "value": None},
    {"field": "nsfw", "action": "set", "value": False},
    {"field": "keywords", "action": "append", "value": "NSFW"},
])
def test_refuse_unapproved_paths_and_invalid_operations(change):
    """保护原始数据、安全属性及数组结构。"""
    with pytest.raises(ValueError):
        em.apply_modifications_to_source({"nsfw": False, "tags": ["x"]}, [change])


@pytest.mark.asyncio
async def test_conflict_and_missing_receipt(monkeypatch):
    """并发覆盖与无法读回必须返回不同的业务结果。"""
    client = AsyncMock()
    monkeypatch.setattr(em, "get_es", lambda: client)
    client.get.return_value = {"_seq_no": 42, "_primary_term": 5, "_source": {"tags": ["x"]}}
    changes = [{"field": "tags", "action": "remove"}]
    preview = await em.preview_entity("article", "u1", changes, "修订")
    client.update.side_effect = ConflictError("冲突", None, None)
    assert (await em.commit_entity(preview, "user", "op")).status == "conflict"
    assert client.update.call_args.kwargs["if_seq_no"] == 42
    assert client.update.call_args.kwargs["if_primary_term"] == 5
    assert client.update.call_args.kwargs["script"]["params"]["deleted"] == ["tags"]
    client.update.side_effect = None
    client.update.return_value = {"_seq_no": 43, "_primary_term": 5}
    assert (await em.commit_entity(preview, "user", "op")).status == "unknown"
    client.get.side_effect = NotFoundError("不存在", None, None)
    with pytest.raises(ValueError, match="不存在"):
        await em.preview_entity("article", "u1", changes, "修订")
