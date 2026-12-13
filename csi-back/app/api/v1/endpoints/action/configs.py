from typing import List, Literal
from fastapi import APIRouter, Depends
from app.models.action.accounts import AccountModel
from app.models.action.configs import ActionNodesHandleConfigModel
from app.models.action.node import ActionNodeModel
from app.models.action.blueprint import ActionBlueprintModel
from app.models.action.blueprint_revision import ActionBlueprintRevisionModel
from app.models.action.sandbox import SandboxModel
from app.schemas.constants import ActionNodeTypeEnum
from app.schemas.action.configs import (
    HandleDisplayUpdate,
    ActionConfigsStatisticsResponse,
    ActionHandleOptionResponse,
    ActionNodesHandleConfigAllResponse,
    ActionNodesHandleConfigRequest,
    ActionNodesHandleConfigResponse,
)
from app.schemas.general import PageParamsSchema, PageResponseSchema
from app.schemas.response import ApiResponseSchema
from app.service.action import ActionInstanceService
from app.service.action.node_options import collect_node_handle_options
from app.utils.id_lib import generate_id
from app.utils.dict_helper import pack_dict, unpack_dict

router = APIRouter(prefix="/configs", tags=["节点配置"])


@router.get("/statistics", response_model=ApiResponseSchema[ActionConfigsStatisticsResponse], summary="获取节点配置统计信息")
async def get_node_configs_statistics():
    node_count = await ActionNodeModel.find(ActionNodeModel.is_deleted == False).count()
    handle_count = await ActionNodesHandleConfigModel.find_all().count()
    account_count = await AccountModel.find(AccountModel.is_deleted == False).count()
    container_count = await SandboxModel.find_all().count()

    statistics = ActionConfigsStatisticsResponse(
        node_count=node_count,
        handle_count=handle_count,
        account_count=account_count,
        container_count=container_count,
    )

    return ApiResponseSchema.success(data=statistics)


@router.get("/handles/all", response_model=ApiResponseSchema[List[ActionNodesHandleConfigAllResponse]], summary="获取所有节点配置handle列表")
async def get_all_node_configs_handles():
    handles = await ActionNodesHandleConfigModel.find_all().to_list()
    results = []
    for handle in handles:
        results.append(ActionNodesHandleConfigAllResponse(
            id=handle.id,
            label=handle.label
        ))
    return ApiResponseSchema.success(data=results)


@router.get(
    "/handles/options",
    response_model=ApiResponseSchema[List[ActionHandleOptionResponse]],
    summary="获取蓝图IO节点可选择的Handle配置",
)
async def get_node_handle_options(
    direction: Literal["source", "target"],
):
    """按端口方向聚合有效节点使用的动态Handle配置。"""
    options_by_direction = await collect_node_handle_options([direction])
    return ApiResponseSchema.success(data=options_by_direction[direction])


@router.get("/handles", response_model=PageResponseSchema[ActionNodesHandleConfigResponse], summary="获取节点配置handle列表")
async def get_node_configs_handles(
    params: PageParamsSchema = Depends()
):
    skip = (params.page - 1) * params.page_size
    total = await ActionNodesHandleConfigModel.find_all().count()
    handles = await ActionNodesHandleConfigModel.find_all().skip(skip).limit(params.page_size).to_list()
    results = []
    for handle in handles:
        results.append(ActionNodesHandleConfigResponse(
            id=handle.id,
            handle_name=handle.handle_name,
            type=handle.type,
            label=handle.label,
            color=handle.color,
            other_compatible_interfaces=handle.other_compatible_interfaces,
            custom_style=unpack_dict(handle.custom_style)
        ))
    return PageResponseSchema.create(results, total, params.page, params.page_size)


@router.post("/handles", response_model=ApiResponseSchema[ActionNodesHandleConfigResponse], summary="创建节点配置handle")
async def create_node_configs_handle(data: ActionNodesHandleConfigRequest):
    handle_id = generate_id(data.handle_name + data.type.value)

    if await ActionNodesHandleConfigModel.find_one({"_id": handle_id}):
        return ApiResponseSchema.error(code=240901, message=f"节点配置handle已存在，ID: {handle_id}")

    handle_model = ActionNodesHandleConfigModel(
        id=handle_id,
        handle_name=data.handle_name,
        type=data.type,
        label=data.label,
        color=data.color,
        other_compatible_interfaces=data.other_compatible_interfaces,
        custom_style=pack_dict(data.custom_style)
    )
    await handle_model.insert()

    await ActionInstanceService._clear_cache("handle", handle_id)
    await ActionInstanceService._clear_cache("handle_name", data.handle_name)

    return ApiResponseSchema.success(data=ActionNodesHandleConfigResponse(
        id=handle_id,
        handle_name=data.handle_name,
        type=data.type,
        label=data.label,
        color=data.color,
        other_compatible_interfaces=data.other_compatible_interfaces,
        custom_style=unpack_dict(data.custom_style)
    ))

@router.get("/filter/node_type", response_model=ApiResponseSchema[List[dict[str, str]]], summary="获取节点类型过滤列表")
async def get_node_type_filter_list():
    data = [{e.label: e.value} for e in ActionNodeTypeEnum]
    return ApiResponseSchema.success(data=data)


@router.patch("/handles/{handle_id}", response_model=ApiResponseSchema[None], summary="编辑接口展示属性")
async def update_handle(handle_id: str, data: HandleDisplayUpdate):
    """保留接口标识、类型和连接兼容规则。"""
    fields = {
        "label": data.label.strip(),
        "color": data.color,
        "custom_style": [entry.model_dump() for entry in pack_dict(data.custom_style)],
    }
    result = await ActionNodesHandleConfigModel.get_motor_collection().update_one(
        {"_id": handle_id}, {"$set": fields}
    )
    if not result.matched_count:
        return ApiResponseSchema.error(code=240409, message="接口不存在或已删除")
    await ActionInstanceService._clear_cache("handle", handle_id)
    return ApiResponseSchema.success(message="接口已更新")


@router.delete("/handles/{handle_id}", response_model=ApiResponseSchema[None], summary="删除未引用的节点接口")
async def delete_handle(handle_id: str):
    """检查节点、兼容接口和蓝图引用后删除接口。

    Args:
        handle_id: 连接点配置 ID。

    Returns:
        删除结果或仍在引用该接口的资源类型。
    """
    fields = ("handle_config_id", "interface_type_id", "compatible_interface_type_ids")
    if await ActionNodesHandleConfigModel.find_one({"other_compatible_interfaces": handle_id}):
        return ApiResponseSchema.error(code=240423, message="其他接口仍引用此兼容配置")
    if await ActionNodeModel.find_one({
        "is_deleted": {"$ne": True},
        "$or": [{f"handles.{key}": handle_id} for key in (*fields, "id")],
    }):
        return ApiResponseSchema.error(code=240423, message="节点仍在使用此接口")
    for model, graph, interface in (
        (ActionBlueprintModel, "graph", "interface"),
        (ActionBlueprintRevisionModel, "graph_snapshot", "interface_snapshot"),
    ):
        paths = [f"{interface}.{side}.{key}" for side in ("inputs", "outputs") for key in fields]
        paths.append(f"{graph}.nodes.data.instance_config.public_handle_config_id")
        if await model.find_one({"$or": [{path: handle_id} for path in paths]}):
            return ApiResponseSchema.error(code=240423, message="蓝图或已发布版本仍在使用此接口")
    removed = await ActionNodesHandleConfigModel.get_motor_collection().find_one_and_delete(
        {"_id": handle_id}, projection={"handle_name": 1}
    )
    if not removed:
        return ApiResponseSchema.error(code=240409, message="接口不存在或已删除")
    await ActionInstanceService._clear_cache("handle", handle_id)
    await ActionInstanceService._clear_cache("handle_name", removed["handle_name"])
    return ApiResponseSchema.success(message="接口已删除")
