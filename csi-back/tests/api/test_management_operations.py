"""管理页面写入、删除保护与修订冲突回归测试。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from pydantic import ValidationError
from pymongo.errors import DuplicateKeyError

from app.api.v1.endpoints import platform
from app.api.v1.endpoints.action import configs, instance, resource
from app.schemas.action.configs import HandleDisplayUpdate
from app.schemas.general import PageParamsSchema
from app.service import safe_content


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["article", "forum"])
async def test_save_revision_and_detect_conflict(monkeypatch, kind):
    """验证安全修订隔离、清洗、版本冲突和审计字段。"""
    edits = SimpleNamespace(find_one=AsyncMock(return_value=None), update_one=AsyncMock())
    source = {"safe_raw_content": "<p>采集内容</p>"}
    es = SimpleNamespace(get=AsyncMock(return_value={"_source": source}))
    monkeypatch.setattr(safe_content, "get_es", lambda: es)
    monkeypatch.setattr(safe_content, "get_mongodb", lambda: SimpleNamespace(safe_content_edits=edits))
    request = Mock()
    request.state.auth_context.user.id = "user1"
    initial = await safe_content.read_safe_content(kind, "u1", source)
    edit = safe_content.SafeContentEdit(
        content='<p style="color:red">人工内容</p>', version=initial["safe_content_version"],
    )
    response = await safe_content.save_safe_content(kind, "u1", edit, request)
    assert response.code == 0
    assert response.data["safe_raw_content"] == "<p>人工内容</p>"
    query, update = edits.update_one.await_args.args
    assert query == {"_id": f"{kind}:u1", "version": edit.version}
    assert update["$set"]["updated_by"] == "user1"
    assert source["safe_raw_content"] == "<p>采集内容</p>"
    edits.find_one.return_value = update["$set"]
    assert await safe_content.read_safe_content(kind, "u1", {}) == response.data
    assert (await safe_content.save_safe_content(kind, "u1", edit, request)).code == 240409
    edits.update_one.assert_awaited_once()
    edit.version = response.data["safe_content_version"]
    edits.update_one.side_effect = DuplicateKeyError("冲突")
    assert (await safe_content.save_safe_content(kind, "u1", edit, request)).code == 240409


@pytest.mark.asyncio
@pytest.mark.parametrize("accounts,expected", [([True], 0), ([None, None], 1), ([None, True], 2)])
async def test_platform_deletion(monkeypatch, accounts, expected):
    """有账号时阻止删除，并处理并发绑定。"""
    collection = SimpleNamespace(update_one=AsyncMock(return_value=SimpleNamespace(matched_count=1)))
    monkeypatch.setattr(platform.AccountModel, "find_one", AsyncMock(side_effect=accounts))
    monkeypatch.setattr(platform.PlatformModel, "get_motor_collection", lambda: collection)
    response = await platform.delete_platform("p1")
    assert (response.code == 0) == (expected == 1)
    assert collection.update_one.await_count == expected
    if expected:
        assert collection.update_one.await_args_list[0].args[1]["$set"]["is_deleted"] is True
    if expected == 2:
        assert collection.update_one.await_args.args[1]["$set"]["is_deleted"] is False


@pytest.mark.asyncio
async def test_handle_edit_and_reference_guard(monkeypatch):
    """阻止更改接口身份，保留被引用的接口并清除删除缓存。"""
    with pytest.raises(ValidationError):
        HandleDisplayUpdate(label="标签", color="#336699", handle_name="改名")
    store = SimpleNamespace(update_one=AsyncMock(), find_one_and_delete=AsyncMock(return_value={"handle_name": "a"}))
    monkeypatch.setattr(configs.ActionNodesHandleConfigModel, "get_motor_collection", lambda: store)
    monkeypatch.setattr(configs.ActionInstanceService, "_clear_cache", AsyncMock())
    change = HandleDisplayUpdate(label=" 标签 ", color="#336699", custom_style={"width": "3px"})
    assert (await configs.update_handle("h", change)).code == 0
    fields = store.update_one.await_args.args[1]["$set"]
    assert fields["label"] == "标签"
    assert fields["custom_style"] == [{"key": "width", "value": "3px"}]
    assert set(fields) == {"label", "color", "custom_style"}
    for model in (configs.ActionNodesHandleConfigModel, configs.ActionNodeModel,
                  configs.ActionBlueprintModel, configs.ActionBlueprintRevisionModel):
        monkeypatch.setattr(model, "find_one", AsyncMock(return_value=True))
        assert (await configs.delete_handle("h")).code == 240423
        store.find_one_and_delete.assert_not_awaited()
        model.find_one.return_value = None
    assert (await configs.delete_handle("h")).code == 0
    configs.ActionInstanceService._clear_cache.assert_any_await("handle_name", "a")


@pytest.mark.asyncio
async def test_history_delete_guards_and_scope(monkeypatch):
    """根行动删除前检查队列、组件、对账和日志清理结果。"""
    root = SimpleNamespace(visibility="embedded", parent_action_id="p", delete=AsyncMock())
    actions = instance.ActionInstanceModel
    monkeypatch.setattr(actions, "find_one", AsyncMock(return_value=root))
    assert (await instance.delete_action_instance("a")).code == 240423
    root.visibility, root.parent_action_id = "normal", None
    for checks in ([root, True], [root, None, True]):
        actions.find_one.side_effect = checks
        assert (await instance.delete_action_instance("a")).code == 240423
    actions.find_one.side_effect = [root, None, None] * 8
    monkeypatch.setattr(actions, "distinct", AsyncMock(return_value=["a", "child"]))
    models = (instance.ComponentRunModel, instance.DebugOutputRunModel, instance.EntityContentAnalysisRunModel,
              instance.ReferenceBridgeModel, instance.ActionNodeExecutionModel)
    for model in models:
        monkeypatch.setattr(model, "find_one", AsyncMock(return_value=True))
        assert (await instance.delete_action_instance("a")).code == 240423
        model.find_one.return_value = None
    es = SimpleNamespace(delete_by_query=AsyncMock(side_effect=[{"timed_out": True}, {}]))
    monkeypatch.setattr(instance, "get_es", lambda: es)
    assert (await instance.delete_action_instance("a")).code != 0
    root.delete.assert_not_awaited()
    for model in (*models, instance.ActionInstanceNodeModel, actions):
        monkeypatch.setattr(model, "find", Mock(return_value=SimpleNamespace(delete=AsyncMock())))
    assert (await instance.delete_action_instance("a")).code == 0
    assert es.delete_by_query.await_args.kwargs["query"] == {"terms": {"action_id": ["a", "child"]}}
    instance.ComponentRunModel.find.assert_called_once_with({"action_id": {"$in": ["a", "child"]}})
    root.delete.assert_awaited_once()


@pytest.mark.asyncio
async def test_component_without_runs(monkeypatch):
    """未运行过的组件也能查看详情。"""
    db = MagicMock()
    db.local_components.find.return_value.__aiter__.return_value = [{"_id": "collector_demo"}]
    db.component_runs.aggregate.return_value.__aiter__.return_value = []
    monkeypatch.setattr(resource, "get_mongodb", lambda: db)
    page = await resource.get_base_components(PageParamsSchema())
    assert page.items[0].total_runs == 0
    assert page.items[0].last_run_at is None
