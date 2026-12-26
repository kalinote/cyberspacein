"""验证统一媒体归档对已有图的可重复迁移。"""

from copy import deepcopy

import pytest

from app.service.files.graph import HTML, MEDIA, VERIFY
from scripts.migrate_media_nodes import plan_changes


@pytest.fixture
def original():
    """提供同时含表单、实例配置、模板参数和队列边的旧图。"""
    definitions = {
        "h": {"_id": "h", "related_components": [HTML], "inputs": [
            {"name": "safe_raw_content"}, {"name": "media_localization"}, {"name": "base_url_field"},
        ]},
        "m": {"_id": "m", "related_components": [MEDIA], "inputs": [{"name": "max_workers", "default": 4}],
              "version": "1.0.0", "type": "processor",
              "handles": [{"id": "in", "handle_name": "data_in"}, {"id": "out", "handle_name": "data_out"}]},
        "v": {"_id": "v", "related_components": [VERIFY]},
    }
    node = {"id": "html", "data": {"definition_id": "h", "form_data": [
        {"key": "media_localization", "value": True}, {"key": "base_url_field", "value": "page"},
        {"key": "safe_raw_content", "value": True},
    ], "instance_config": {}}, "position": {"x": 100, "y": 20}}
    store = {"id": "end", "data": {"definition_id": "v"}, "position": {"x": 500, "y": 25}}
    bp = {"_id": "1", "name": "每日测试", "template": {"params": ["page"]}, "graph": {
        "nodes": [node, store], "edges": [{"id": "edge", "source": "html", "target": "end",
                                          "sourceHandle": "out", "targetHandle": "in"}]}}
    return definitions, bp


def test_preserve_legacy_form_and_retry(original):
    """表单值可迁移，旧定义和蓝图没有原地变更，再次预演不重复插入。"""
    definitions, bp = original
    before = deepcopy(original)
    plan = plan_changes(definitions, [bp])
    assert before == original
    assert set(plan["action_nodes"]) == {"h", "m"}
    assert set(plan["action_blueprints"]["1"]) == {"graph"}
    graph = plan["action_blueprints"]["1"]["graph"]
    html, target, media = graph["nodes"]
    assert html["data"]["form_data"] == [{"key": "safe_raw_content", "value": True}]
    assert html["position"]["x"] < media["position"]["x"] < target["position"]["x"]
    assert media["data"]["instance_config"]["base_url_field"] == "page"
    assert media["data"]["instance_config"]["max_workers"] == 4
    assert [(e["source"], e["target"]) for e in graph["edges"]] == [("html", media["id"]), (media["id"], "end")]
    for key, fields in plan["action_nodes"].items():
        definitions[key].update(fields)
    assert not any(plan_changes(definitions, [{**bp, "graph": graph}]).values())


def test_explicitly_disabled_and_mixed_outputs(original):
    """实例值覆盖表单，保留关闭选择，无法确定分支时整批不改。"""
    definitions, bp = original
    config = bp["graph"]["nodes"][0]["data"]["instance_config"]
    config["media_localization"] = False
    graph = plan_changes(definitions, [bp])["action_blueprints"]["1"]["graph"]
    assert len(graph["nodes"]) == 2 and graph["edges"] == bp["graph"]["edges"]
    assert graph["nodes"][0]["data"]["instance_config"] == {}
    config["media_localization"] = True
    bp["graph"]["edges"].append(deepcopy(bp["graph"]["edges"][0]))
    with pytest.raises(ValueError, match="单一标准队列"):
        plan_changes(definitions, [bp])
