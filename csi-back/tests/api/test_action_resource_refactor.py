from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.api.v1.endpoints.action import configs as configs_endpoint
from app.api.v1.endpoints.action import resource as resource_endpoint
from app.models.action.configs import ActionNodesHandleConfigModel
from app.models.action.node import ActionNodeInputModel, ActionNodeModel
from app.schemas.action.execution import NativeNodeExtensionSpec, NodeExecutionSpec
from app.schemas.action.configs import ActionHandleOptionResponse
from app.schemas.action.node import ActionNode
from app.schemas.action.node import EncapsulatedNodeReferenceResponse
from app.schemas.constants import (
    ActionExecutionDriverEnum,
    ActionConfigIOTypeEnum,
    ActionNodeDefinitionOriginEnum,
    ActionNodeInputTypeEnum,
    ActionNodeKindEnum,
    ActionNodeTypeEnum,
)
from app.service.action import ActionInstanceService, node_model_to_response
from app.service.action.node_options import apply_blueprint_io_handle_options
from app.service.native_nodes.contracts import BackendNativeNodeDefinition
from app.service.native_nodes.registry import BackendNativeDefinitionRegistry
from app.service.encapsulated_node import EncapsulatedNodeReferencedError


class _SortableQuery:
    def __init__(self, values):
        self.values = values

    def sort(self, *_args):
        return self

    async def to_list(self):
        return self.values


def _native_request() -> ActionNode:
    return ActionNode(
        name="伪造原生节点",
        description="不允许通过通用接口创建",
        type=ActionNodeTypeEnum.PROCESSOR,
        node_kind=ActionNodeKindEnum.BACKEND_NATIVE,
        execution=NodeExecutionSpec(
            driver=ActionExecutionDriverEnum.BACKEND_NATIVE,
            handler="test.native",
        ),
        extension=NativeNodeExtensionSpec(),
        definition_origin=ActionNodeDefinitionOriginEnum.BACKEND_BUILTIN,
        version="1",
        handles=[],
        inputs=[],
        related_components=[],
    )


@pytest.mark.asyncio
async def test_key_value_input_can_serialize_for_native_resource(
    monkeypatch,
) -> None:
    query = SimpleNamespace(to_list=AsyncMock(return_value=[]))
    monkeypatch.setattr(
        ActionNodesHandleConfigModel,
        "find",
        lambda *_args, **_kwargs: query,
    )
    monkeypatch.setattr(
        ActionNodesHandleConfigModel,
        "id",
        "id",
        raising=False,
    )
    node = ActionNodeModel.model_construct(
        id="native-projection",
        name="原生节点",
        description="原生节点",
        type=ActionNodeTypeEnum.PROCESSOR.value,
        node_kind=ActionNodeKindEnum.BACKEND_NATIVE,
        execution=NodeExecutionSpec(
            driver=ActionExecutionDriverEnum.BACKEND_NATIVE,
            handler="test.native",
        ),
        extension=NativeNodeExtensionSpec(),
        definition_origin=ActionNodeDefinitionOriginEnum.BACKEND_BUILTIN,
        builtin_key="test.native",
        version="1",
        handles=[],
        inputs=[
            ActionNodeInputModel(
                id="input-mapping",
                name="input_mapping",
                type="key-value",
                position="center",
                label="输入映射",
                description="输入映射",
                required=False,
                default={},
                options=[],
                custom_style=[],
                custom_props=[],
            )
        ],
        default_configs=[],
        related_components=[],
    )

    response = await node_model_to_response(node)

    assert response.inputs[0].type == ActionNodeInputTypeEnum.KEY_VALUE


@pytest.mark.asyncio
async def test_entity_analysis_model_options_are_built_in_real_time(
    monkeypatch,
) -> None:
    model_input = SimpleNamespace(name="model_config_id", options=[])
    node_response = SimpleNamespace(
        builtin_key="entity.content_analysis",
        inputs=[model_input],
    )
    monkeypatch.setattr(
        ActionNodeModel,
        "find",
        staticmethod(lambda _query: _SortableQuery([object()])),
    )
    monkeypatch.setattr(
        resource_endpoint,
        "node_model_to_response",
        AsyncMock(return_value=node_response),
    )
    monkeypatch.setattr(
        resource_endpoint,
        "collect_node_handle_options",
        AsyncMock(return_value={"source": [], "target": []}),
    )
    monkeypatch.setattr(
        resource_endpoint,
        "apply_blueprint_io_handle_options",
        lambda *_args: None,
    )
    monkeypatch.setattr(
        resource_endpoint.AgentModelConfigModel,
        "find_all",
        staticmethod(
            lambda: _SortableQuery(
                [
                    SimpleNamespace(id="model-1", name="模型一"),
                    SimpleNamespace(id="model-2", name="模型二"),
                ]
            )
        ),
    )

    response = await resource_endpoint.get_actions(panel=True)

    assert response.code == 0
    assert [
        option.model_dump()
        for option in model_input.options
    ] == [
        {"label": "模型一", "value": "model-1"},
        {"label": "模型二", "value": "model-2"},
    ]


@pytest.mark.asyncio
async def test_handle_options_are_derived_from_active_node_usage(
    monkeypatch,
) -> None:
    nodes_query = SimpleNamespace(
        to_list=AsyncMock(
            return_value=[
                SimpleNamespace(
                    builtin_key=None,
                    handles=[
                        SimpleNamespace(
                            id="definition.input",
                            handle_config_id="data-in",
                            interface_type_id="custom.value",
                            compatible_interface_type_ids=["builtin.value"],
                            type="target",
                        )
                    ],
                )
            ]
        )
    )
    configs_query = SimpleNamespace(
        to_list=AsyncMock(
            return_value=[
                SimpleNamespace(
                    id="data-in",
                    handle_name="data_in",
                    label="通用数据输入",
                    type=ActionConfigIOTypeEnum.VALUE,
                    color="#409eff",
                    other_compatible_interfaces=[],
                )
            ]
        )
    )
    monkeypatch.setattr(
        ActionNodeModel,
        "find",
        staticmethod(lambda _query: nodes_query),
    )
    monkeypatch.setattr(
        ActionNodesHandleConfigModel,
        "find",
        staticmethod(lambda _query: configs_query),
    )

    response = await configs_endpoint.get_node_handle_options("target")

    assert response.code == 0
    assert response.data[0].id == "data-in"
    assert response.data[0].interface_type_id == "custom.value"
    assert response.data[0].direction == "target"


@pytest.mark.asyncio
async def test_handle_options_include_reference_configs(monkeypatch) -> None:
    nodes_query = SimpleNamespace(
        to_list=AsyncMock(
            return_value=[
                SimpleNamespace(
                    builtin_key=None,
                    handles=[
                        SimpleNamespace(
                            id="definition.reference",
                            handle_config_id="reference-in",
                            interface_type_id="custom.reference",
                            compatible_interface_type_ids=[],
                            type="target",
                        )
                    ],
                )
            ]
        )
    )
    configs_query = SimpleNamespace(
        to_list=AsyncMock(
            return_value=[
                SimpleNamespace(
                    id="reference-in",
                    handle_name="reference_in",
                    label="引用输入",
                    type=ActionConfigIOTypeEnum.REFERENCE,
                    color="#7c3aed",
                    other_compatible_interfaces=[],
                )
            ]
        )
    )
    monkeypatch.setattr(
        ActionNodeModel,
        "find",
        staticmethod(lambda _query: nodes_query),
    )
    monkeypatch.setattr(
        ActionNodesHandleConfigModel,
        "find",
        staticmethod(lambda _query: configs_query),
    )

    response = await configs_endpoint.get_node_handle_options("target")

    assert response.code == 0
    assert response.data[0].data_type == ActionConfigIOTypeEnum.REFERENCE


def test_blueprint_io_node_response_contains_dynamic_handle_options() -> None:
    input_item = SimpleNamespace(
        name="public_handle_config_id",
        options=[],
        custom_props={"clearable": True},
    )
    nodes = [
        SimpleNamespace(
            builtin_key="blueprint.input",
            inputs=[input_item],
        )
    ]
    option = ActionHandleOptionResponse(
        id="reference-in",
        handle_name="reference_in",
        label="引用输入",
        direction="target",
        data_type=ActionConfigIOTypeEnum.REFERENCE,
        interface_type_id="custom.reference",
        compatible_interface_type_ids=["builtin.value"],
        color="#7c3aed",
    )

    apply_blueprint_io_handle_options(nodes, {"target": [option]})

    assert input_item.options[0].label == "引用输入（reference_in）"
    assert input_item.options[0].value == "reference-in"
    assert input_item.custom_props["clearable"] is True
    assert input_item.custom_props["option_metadata"]["reference-in"] == {
        "id": "reference-in",
        "handle_name": "reference_in",
        "label": "引用输入",
        "direction": "target",
        "data_type": "reference",
        "interface_type_id": "custom.reference",
        "compatible_interface_type_ids": ["builtin.value"],
        "color": "#7c3aed",
    }


@pytest.mark.asyncio
async def test_generic_create_rejects_backend_native_node() -> None:
    response = await resource_endpoint.create_node(_native_request())

    assert response.code == 240425
    assert "只能创建普通节点" in response.message


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("operation", "message"),
    [
        ("update", "不能通过通用接口修改"),
        ("delete", "不能通过通用接口删除"),
    ],
)
async def test_generic_mutations_reject_system_resources(
    monkeypatch,
    operation,
    message,
) -> None:
    node = SimpleNamespace(
        definition_origin=ActionNodeDefinitionOriginEnum.BACKEND_BUILTIN,
        update=AsyncMock(),
    )
    monkeypatch.setattr(ActionNodeModel, "find_one", AsyncMock(return_value=node))

    if operation == "update":
        response = await resource_endpoint.update_node(
            "builtin-1",
            _native_request(),
        )
    else:
        response = await resource_endpoint.delete_node("builtin-1")

    assert response.code == 240425
    assert message in response.message
    node.update.assert_not_awaited()


@pytest.mark.asyncio
async def test_enabled_endpoint_only_accepts_backend_builtin(monkeypatch) -> None:
    node = SimpleNamespace(
        definition_origin=ActionNodeDefinitionOriginEnum.USER,
        update=AsyncMock(),
    )
    monkeypatch.setattr(ActionNodeModel, "find_one", AsyncMock(return_value=node))

    response = await resource_endpoint.set_native_node_enabled(
        "ordinary-1",
        resource_endpoint.NativeNodeEnabledRequest(enabled=False),
        SimpleNamespace(state=SimpleNamespace(auth_context=None)),
    )

    assert response.code == 240425
    node.update.assert_not_awaited()


@pytest.mark.asyncio
async def test_encapsulated_delete_returns_structured_references(
    monkeypatch,
) -> None:
    reference = EncapsulatedNodeReferenceResponse(
        blueprint_id="parent-1",
        blueprint_name="父蓝图",
        blueprint_version="1.0",
        instance_count=2,
        instance_ids=["node-a", "node-b"],
    )
    monkeypatch.setattr(
        resource_endpoint,
        "delete_encapsulated_node_version",
        AsyncMock(side_effect=EncapsulatedNodeReferencedError([reference])),
    )

    response = await resource_endpoint.delete_encapsulated_node("encapsulated-v2")

    assert response.code == 240423
    assert response.data.references[0].blueprint_id == "parent-1"
    assert response.data.references[0].instance_count == 2


@pytest.mark.asyncio
async def test_definition_sync_preserves_disabled_projection(monkeypatch) -> None:
    existing = SimpleNamespace(
        id="projection-1",
        enabled=False,
        update=AsyncMock(),
    )
    monkeypatch.setattr(
        ActionNodeModel,
        "find_one",
        AsyncMock(side_effect=[existing, existing]),
    )
    registry = BackendNativeDefinitionRegistry()
    definition = BackendNativeNodeDefinition(
        builtin_key="test.sync.disabled",
        definition_version=1,
        name="禁用投影",
        description="测试同步保留禁用状态",
        handler="test.handler",
        category="processor",
        extension=NativeNodeExtensionSpec(),
    )
    registry._definitions[(definition.builtin_key, 1)] = definition

    projections = await registry.sync_projections()

    update_fields = existing.update.await_args.args[0]["$set"]
    assert "enabled" not in update_fields
    assert projections == [existing]
    assert existing.enabled is False


@pytest.mark.asyncio
async def test_native_toggle_records_operator_and_clears_cache(monkeypatch) -> None:
    node = SimpleNamespace(
        definition_origin=ActionNodeDefinitionOriginEnum.BACKEND_BUILTIN,
        update=AsyncMock(),
    )
    updated = SimpleNamespace(id="builtin-1")
    clear_cache = AsyncMock()
    monkeypatch.setattr(ActionNodeModel, "find_one", AsyncMock(return_value=node))
    monkeypatch.setattr(ActionNodeModel, "get", AsyncMock(return_value=updated))
    monkeypatch.setattr(ActionNodeModel, "enabled", "enabled", raising=False)
    monkeypatch.setattr(ActionNodeModel, "disabled_at", "disabled_at", raising=False)
    monkeypatch.setattr(ActionNodeModel, "disabled_by", "disabled_by", raising=False)
    monkeypatch.setattr(ActionNodeModel, "updated_at", "updated_at", raising=False)
    monkeypatch.setattr(ActionInstanceService, "_clear_cache", clear_cache)
    monkeypatch.setattr(
        resource_endpoint,
        "node_model_to_response",
        AsyncMock(return_value={"id": "builtin-1", "enabled": False}),
    )

    response = await resource_endpoint.set_native_node_enabled(
        "builtin-1",
        resource_endpoint.NativeNodeEnabledRequest(enabled=False),
        SimpleNamespace(
            state=SimpleNamespace(
                auth_context=SimpleNamespace(user=SimpleNamespace(id="user-1"))
            )
        ),
    )

    fields = node.update.await_args.args[0].query["$set"]
    assert fields["enabled"] is False
    assert fields["disabled_by"] == "user-1"
    assert fields["disabled_at"] is not None
    clear_cache.assert_awaited_once_with("node", "builtin-1")
    assert response.code == 0


@pytest.mark.asyncio
async def test_local_resource_directory(monkeypatch):
    """资源页按开关切换，统一展示采集入口，不向旧平台补发查询。"""
    legacy = AsyncMock(return_value=[{"_id":"old","name":"旧入口"}])
    monkeypatch.setattr(resource_endpoint,"get_components",legacy)
    monkeypatch.setattr(resource_endpoint.settings, "CRAWLAB_ENABLED", True)
    monkeypatch.setattr(resource_endpoint.settings,"LOCAL_COMPONENT_RESOURCES",False)
    params = resource_endpoint.PageParamsSchema(page_size=1)
    assert (await resource_endpoint.get_base_components(params)).items[0].id=="old"
    monkeypatch.setattr(resource_endpoint.settings, "CRAWLAB_ENABLED", False)

    async def rows(items):
        """模拟数据库游标。"""
        for item in items:
            yield item

    db=SimpleNamespace(
        local_components=SimpleNamespace(find=lambda match, fields: rows([
            {"_id":"collector_a"},{"_id":"collector_b"},
            {"_id":"demo","release":{"version":"1.0.0"},"versions":{"1_0_0":{"manifest":{"name":"演示"}}}},
        ])),
        component_runs=SimpleNamespace(aggregate=lambda pipeline: rows([
            {"_id":"demo","total":3,"status":"succeeded","duration":1320}
        ])),
    )
    monkeypatch.setattr(resource_endpoint,"get_mongodb",lambda:db)
    first=await resource_endpoint.get_base_components(params)
    assert first.total==2 and first.items[0].id==resource_endpoint.COLLECTOR_COMPONENT_ID
    assert first.items[0].total_runs==0
    params.page=2
    second=(await resource_endpoint.get_base_components(params)).items[0]
    assert (second.name,second.total_runs,second.status,second.average_runtime)==("演示",3,"finished",1.32)
    legacy.assert_awaited_once()
