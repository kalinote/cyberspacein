"""共享工作台的业务约束与实际编译路径。"""

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import BackgroundTasks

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
        update_one=AsyncMock(
            side_effect=[
                SimpleNamespace(upserted_id="new"),
                SimpleNamespace(upserted_id=None),
            ]
        )
    )
    monkeypatch.setattr(
        studio, "get_mongodb", lambda: SimpleNamespace(intel_links=links)
    )
    monkeypatch.setattr(studio, "audit", AsyncMock())
    monkeypatch.setattr(
        studio,
        "search_entities",
        AsyncMock(return_value=[{"kind": "article", "key": "x"}]),
    )
    rule = studio.Rule(name="自动", groups=[[{"value": "甲"}]], review=review)
    target = {"_id": "a", "rules": [rule.model_dump()]}
    assert await studio.match_target(target) == 1
    assert await studio.match_target(target) == 0
    query, update = links.update_one.await_args.args
    assert query == {"_id": "a:article:x"}
    assert list(update) == ["$setOnInsert"]
    assert update["$setOnInsert"]["state"] == ("pending" if review else "linked")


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
    tasks = BackgroundTasks()
    data = lab.Launch(
        component=lab.PURE, config={"field": "items"}, inputs={"items": [1, 2]}
    )
    assert (await lab.launch(data, tasks)).code == 0
    assert store.insert_one.await_args.args[0]["output"] == {"items": [1, 2]}
    data.component = "other"
    assert (await lab.launch(data, tasks)).code != 0
    assert (await lab.stop("ordinary")).code != 0
    lab.ActionInstanceService.init.assert_not_awaited()
    lab.ActionInstanceService.stop.assert_not_awaited()
    assert not tasks.tasks


@pytest.mark.asyncio
async def test_standalone_compiles_one_component(monkeypatch):
    """仅将选定组件编入副本，不插入用户蓝图。"""
    monkeypatch.setattr(lab, "settings", SimpleNamespace(LAB_COMPONENT_IDS="only"))
    monkeypatch.setattr(lab, "audit", AsyncMock())
    monkeypatch.setattr(
        lab,
        "get_mongodb",
        lambda: SimpleNamespace(lab_runs=SimpleNamespace(insert_one=AsyncMock())),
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
    tasks = BackgroundTasks()
    data = lab.Launch(component="denied", mode="formal", node="node")
    assert (await lab.launch(data, tasks)).code != 0
    data.component = "only"
    result = await lab.launch(data, tasks)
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
    assert tasks.tasks[0].args == ("run",)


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
