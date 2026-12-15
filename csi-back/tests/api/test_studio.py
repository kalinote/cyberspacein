"""共享工作台的业务约束与实际编译路径。"""

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.api.v1.endpoints import component_lab as lab, metrics, studio
from app.models.action.blueprint import ActionBlueprintModel
from app.schemas.action.execution import NodeExecutionSpec
from app.service.action.compiler import BlueprintCompiler
from app.service import studio_metrics


def test_rule_groups():
    """验证组间或、组内与及排除条件的解析。"""
    rule = studio.Rule(
        name="组合",
        groups=[
            [
                {"field": "title", "value": "新闻"},
                {"field": "platform", "value": "甲", "exclude": True},
            ],
            [{"value": "其他"}],
        ],
    )
    query = studio.rule_query(rule)["bool"]
    assert query["minimum_should_match"] == 1
    assert len(query["should"]) == 2
    assert query["should"][0]["bool"]["must_not"][0]["multi_match"]["fields"] == [
        "platform"
    ]
    with pytest.raises(ValueError):
        studio.rule_query(studio.Rule(name="空", groups=[[]]))


@pytest.mark.asyncio
async def test_parent_cycle_and_delete_protection(monkeypatch):
    """已有子级不能循环引用也不能直接删除上级。"""
    store = SimpleNamespace(find_one=AsyncMock(return_value={"parent": "a"}))
    monkeypatch.setattr(
        studio, "get_mongodb", lambda: SimpleNamespace(intel_targets=store)
    )
    target = studio.Target(id="a", name="甲", type="组织", parent="b")
    assert (await studio.save_target(target)).code == 240409
    target.parent = ""
    target.deleted = True
    assert (await studio.save_target(target)).code == 240423


@pytest.mark.asyncio
@pytest.mark.parametrize("review", [True, False])
async def test_match_preserves_decision(monkeypatch, review):
    """规则只在首次匹配时写入，已拒绝的关联不会被覆盖。"""
    links = SimpleNamespace(
        bulk_write=AsyncMock(return_value=SimpleNamespace(upserted_count=1))
    )
    monkeypatch.setattr(
        studio, "get_mongodb", lambda: SimpleNamespace(intel_links=links)
    )
    monkeypatch.setattr(studio, "audit", AsyncMock())
    item = {
        "kind": "article",
        "key": "x",
        "identity": "source",
        "crawled_at": "2026-12-01",
    }
    stored = {**item, "target": "a", "state": "rejected", "_id": "old"}
    monkeypatch.setattr(studio, "target_links", AsyncMock(side_effect=[[], [stored]]))
    search = AsyncMock(return_value=[item])
    monkeypatch.setattr(studio, "search_entities", search)
    rule = studio.Rule(name="自动", groups=[[{"value": "甲"}]], review=review)
    target = {"_id": "a", "rules": [rule.model_dump()]}
    assert await studio.match_target(target) == 1
    assert search.await_args.args[2] == 1000
    assert await studio.match_target(target) == 0
    links.bulk_write.assert_awaited_once()
    operation = links.bulk_write.await_args.args[0][0]
    assert operation._filter == {"_id": "a:article:source:source"}
    assert list(operation._doc) == ["$setOnInsert"]
    assert operation._doc["$setOnInsert"]["state"] == (
        "pending" if review else "linked"
    )


@pytest.mark.asyncio
async def test_versions_and_highlights(monkeypatch):
    """合并同平台版本，保留跨平台同编号与无来源的不同文档。"""
    hits = []
    for key, platform, source in [
        ("new", "甲", "1"),
        ("old", "甲", "1"),
        ("other", "乙", "1"),
        ("x", "甲", None),
        ("y", "甲", None),
    ]:
        hits.append(
            {
                "_index": "article",
                "_id": key,
                "_source": {
                    "platform": platform,
                    "source_id": source,
                    "crawled_at": "2026-12-14T06:30:00+08:00",
                    "publish_at": None,
                },
                "highlight": {"title": ["<hit>甲</hit>"]},
            }
        )
    es = SimpleNamespace(search=AsyncMock(return_value={"hits": {"hits": hits}}))
    monkeypatch.setattr(studio, "get_es", lambda: es)
    rows = await studio.search_entities(["article"], {}, 1000, matching=True)
    assert [r["key"] for r in rows] == ["new", "other", "x", "y"]
    assert rows[0]["matches"]["title"] == "<hit>甲</hit>"
    assert rows[0]["date"] is None
    assert rows[0]["crawled_at"].startswith("2026-12-13T22:30")
    assert (
        es.search.await_args.kwargs["body"]["sort"][0]["crawled_at"]["order"] == "desc"
    )


@pytest.mark.asyncio
async def test_pending_upgrade(monkeypatch):
    """再次匹配只更新待审旧版，防止较早采集结果覆盖新版本。"""
    links = SimpleNamespace(
        bulk_write=AsyncMock(return_value=SimpleNamespace(upserted_count=0))
    )
    monkeypatch.setattr(
        studio, "get_mongodb", lambda: SimpleNamespace(intel_links=links)
    )
    row = {
        "_id": "link",
        "target": "a",
        "kind": "article",
        "key": "old",
        "identity": "s",
        "state": "pending",
        "crawled_at": "2026-01-01",
    }
    monkeypatch.setattr(studio, "target_links", AsyncMock(return_value=[row]))
    hits = [
        [{"kind": "article", "identity": "s", "key": key, "crawled_at": date}]
        for key, date in [("new", "2026-02-01"), ("older", "2025-10-01")]
    ]
    monkeypatch.setattr(studio, "search_entities", AsyncMock(side_effect=hits))
    rule = studio.Rule(name="甲", groups=[[{"value": "甲"}]]).model_dump()
    assert await studio.match_target({"_id": "a", "rules": [rule, rule]}) == 0
    op = links.bulk_write.await_args.args[0][0]
    assert op._filter == {"_id": "link", "state": "pending", "key": "old"}
    assert op._doc["$set"]["key"] == "new"


@pytest.mark.asyncio
async def test_review_checks_snapshot(monkeypatch):
    """批量审核跳过版本已变的候选。"""
    from unittest.mock import MagicMock

    links, targets = MagicMock(), MagicMock()
    links.find.return_value.__aiter__.return_value = [
        {"_id": "1", "target": "a", "key": "v1"},
        {"_id": "2", "target": "a", "key": "v2"},
    ]
    targets.find.return_value.__aiter__.return_value = [{"_id": "a"}]
    links.update_many = AsyncMock(return_value=SimpleNamespace(modified_count=1))
    monkeypatch.setattr(
        studio,
        "get_mongodb",
        lambda: SimpleNamespace(intel_targets=targets, intel_links=links),
    )
    monkeypatch.setattr(studio, "audit", AsyncMock())
    response = await studio.review_links(
        studio.Review(rows={"1": "v1", "2": "v1"}, state="linked")
    )
    assert response.data == 1
    assert links.update_many.await_args.args[0] == {
        "state": "pending",
        "$or": [{"_id": "1", "key": "v1"}],
    }


@pytest.mark.asyncio
async def test_lab_isolation(monkeypatch):
    """调试不调用正式执行服务，不能跨实例停止普通任务。"""
    store = SimpleNamespace(
        insert_one=AsyncMock(), find_one=AsyncMock(return_value=None)
    )
    monkeypatch.setattr(lab, "get_mongodb", lambda: SimpleNamespace(lab_runs=store))
    monkeypatch.setattr(lab, "audit", AsyncMock())
    monkeypatch.setattr(lab.ActionInstanceService, "init", AsyncMock())
    monkeypatch.setattr(lab.ActionInstanceService, "stop", AsyncMock())
    data = lab.Launch(
        component=lab.PURE, config={"field": "items"}, inputs={"items": [1, 2]}
    )
    assert (await lab.launch(data)).code == 0
    assert store.insert_one.await_args.args[0]["output"] == {"items": [1, 2]}
    data.component = "other"
    assert (await lab.launch(data)).code != 0
    assert (await lab.stop("ordinary")).code != 0
    lab.ActionInstanceService.init.assert_not_awaited()
    lab.ActionInstanceService.stop.assert_not_awaited()


@pytest.mark.asyncio
async def test_standalone_compiles_one_component(monkeypatch):
    """仅将选定组件编入副本，不插入用户蓝图。"""
    monkeypatch.setattr(lab, "settings", SimpleNamespace(LAB_COMPONENT_IDS="only"))
    history = Mock()
    history.insert = AsyncMock()
    history.audit = AsyncMock()
    history.request = AsyncMock(return_value=SimpleNamespace(modified_count=1))
    monkeypatch.setattr(lab, "audit", history.audit)
    monkeypatch.setattr(
        lab,
        "get_mongodb",
        lambda: SimpleNamespace(
            lab_runs=SimpleNamespace(insert_one=history.insert),
            action_instances=SimpleNamespace(update_one=history.request),
        ),
    )
    monkeypatch.setattr(ActionBlueprintModel, "get_motor_collection", Mock())
    node = lab.ActionNodeModel.model_construct(
        id="node",
        name="测试",
        type="input",
        description="",
        version="1",
        related_components=["only", "another"],
        handles=[],
        inputs=[],
        execution=NodeExecutionSpec(driver="component", handler="component"),
    )
    monkeypatch.setattr(lab.ActionNodeModel, "find_one", AsyncMock(return_value=node))
    monkeypatch.setattr(
        lab.ActionInstanceService, "init", AsyncMock(return_value=(True, "run"))
    )
    data = lab.Launch(component="denied", mode="formal", node="node")
    assert (await lab.launch(data)).code != 0
    data.component = "only"
    result = await lab.launch(data)
    assert result.data == "run"
    kwargs = lab.ActionInstanceService.init.await_args.kwargs
    plan = BlueprintCompiler.compile(
        kwargs["_lab_blueprint"].graph,
        {"node": kwargs["_lab_definition"]},
        "standalone",
    )
    assert node.related_components == ["only", "another"]
    assert len(plan.nodes) == 1
    assert plan.nodes[0].execution.config["component"]["component_ids"] == ["only"]
    assert not kwargs.get("request_start")
    assert [entry[0] for entry in history.mock_calls] == ["insert", "audit", "request"]
    assert history.request.await_args.args[0]["_id"] == "run"
    assert history.request.await_args.args[1]["$set"]["start_requested"] is True


@pytest.mark.asyncio
async def test_call_records_only_usage(monkeypatch):
    """采集缓存和子任务用量，不落地响应内容。"""
    calls = SimpleNamespace(insert_one=AsyncMock())
    monkeypatch.setattr(
        studio_metrics, "get_mongodb", lambda: SimpleNamespace(studio_calls=calls)
    )
    monkeypatch.setattr(studio_metrics, "get_current_run_id", lambda: "run")
    spec = SimpleNamespace(model="model", session_key="sub:session:child")
    response = SimpleNamespace(
        usage={"prompt_tokens": 12, "cached_tokens": 5, "completion_tokens": 3},
        content="正文",
        tool_calls=[1],
    )
    await studio_metrics.record_call(spec, response)
    record = calls.insert_one.await_args.args[0]
    assert record["child"] == spec.session_key
    assert record["input"] == 12 and record["cached"] == 5 and record["tools"] == 1
    assert "content" not in record
    assert (
        await metrics.metrics(datetime.now(), datetime.now() - timedelta(days=1))
    ).code != 0


@pytest.mark.asyncio
async def test_lab_run_history_and_retry(monkeypatch):
    """普通行动历史过滤工作台任务，直接重试也应引导用户复用输入。"""
    from app.api.v1.endpoints.action import instance

    source = SimpleNamespace(trigger_key="component-lab:test")
    monkeypatch.setattr(
        instance.ActionInstanceModel, "find_one", AsyncMock(return_value=source)
    )
    monkeypatch.setattr(instance.ActionInstanceModel, "_document_settings", object())
    excluded = instance._build_history_filters()["trigger_key"]["$not"]
    assert excluded.match(source.trigger_key)
    assert not excluded.match("schedule:test")
    ok, message = await lab.ActionInstanceService.retry("test")
    assert not ok and "组件工作台" in message
