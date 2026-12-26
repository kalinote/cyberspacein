from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Request, Response

from app.core.config import settings
from app.core.exceptions import BadRequestException, ForbiddenException
from app.core.security import create_component_token
from app.models.action.action import ActionInstanceModel, ActionInstanceNodeModel
from app.models.action.component_run import ComponentRunModel
from app.models.action.node import ActionNodeModel
from app.schemas.action.log import ComponentLogBatchRequest, ComponentLogBatchResponse
from app.schemas.action.sdk import (
    SDKAccountRequest,
    SDKMessageRequest,
    SDKFilesRequest,
    SDKAccountReportRequest,
    SDKComponentInitResponse,
    SDKHeartbeatRequest,
    SDKHeartbeatResponse,
    SDKResultRequest,
)
from app.schemas.constants import (
    LOCAL_BACKEND,
    ActionConfigIOTypeEnum,
    ActionFlowStatusEnum,
    ActionInstanceNodeStatusEnum,
    ComponentRunStatusEnum,
)
from app.schemas.component_signal import (
    ComponentSignalBatchRequest,
    ComponentSignalBatchResponse,
)
from app.schemas.response import ApiResponseSchema
from app.service.action import ActionInstanceService
from app.service.action.account.runtime import account_attempt, account_token_options, get_credentials, report_account_status
from app.service.action.account.service import USE_CREDENTIALS
from app.service.action.messaging import exchange_batch
from app.service.action.telegram import TELEGRAM_NODE_ID, VERIFY_STORAGE_ID, TelegramOptions
from app.service.action.log import ActionLogService
from app.service.component_signal.ingestion import ComponentSignalIngestionService
from app.service.files.graph import capabilities as file_capabilities, file_token_options
from app.service.files.ingest import exchange_files
from app.utils.dict_helper import unpack_dict


router = APIRouter(prefix="/sdk", tags=["行动SDK"])


@router.post(
    "/{component_run_id}/token",
    response_model=ApiResponseSchema[dict[str, Any]],
    summary="交换组件运行短期凭证",
)
async def exchange_component_token(component_run_id: str, request: Request):
    context = request.state.component_bootstrap_context
    component_run = await ComponentRunModel.find_one({"_id": component_run_id})
    if component_run is None:
        return ApiResponseSchema.error(code=240417, message="组件运行实例不存在")
    if getattr(component_run, "execution_backend", None) != LOCAL_BACKEND:
        return ApiResponseSchema.error(code=240420, message="旧平台已关闭，禁止签发组件执行凭证")
    return ApiResponseSchema.success(
        data={
            "component_token": create_component_token(
                context.action_id,
                context.node_instance_id,
                component_run_id,
                **await account_token_options(component_run),
                **file_token_options(component_run),
            ),
            "attempt": component_run.attempt,
        }
    )


async def _build_io(
    node_instance: ActionInstanceNodeModel,
    definition: ActionNodeModel | None = None,
) -> tuple[dict, dict]:
    """从行动执行计划和队列绑定构造组件输入输出。"""
    binding_by_queue = {}
    if any(
        value.type == ActionConfigIOTypeEnum.REFERENCE
        for value in node_instance.inputs.values()
    ):
        action_nodes = await ActionInstanceNodeModel.find(
            {"action_id": node_instance.action_id}
        ).to_list()
        binding_by_queue = {
            binding.queue_name: binding
            for action_node in action_nodes
            for binding in action_node.reference_queue_bindings.values()
        }
    inputs: dict[str, Any] = {}
    for value in node_instance.inputs.values():
        input_payload = {"type": value.type.value, "value": value.value}
        if value.type == ActionConfigIOTypeEnum.REFERENCE:
            queue_names = (
                value.value
                if isinstance(value.value, list)
                else [value.value]
            )
            streams = []
            for queue_name in queue_names:
                if not isinstance(queue_name, str):
                    continue
                binding = binding_by_queue.get(queue_name)
                if binding is None:
                    continue
                streams.append(
                    {
                        "queue_name": binding.queue_name,
                        "stream_id": binding.stream_id,
                        "protocol": binding.protocol_version.value,
                        "expected_producer_ids": binding.expected_producer_ids,
                    }
                )
            if streams:
                input_payload["streams"] = streams
        inputs[value.key] = input_payload

    outputs: dict[str, Any] = {}
    action_instance = await ActionInstanceModel.find_one({"_id": node_instance.action_id})
    if action_instance:
        handle_queues: dict[str, list[str]] = {}
        handle_streams: dict[str, list[dict[str, Any]]] = {}
        for binding in node_instance.reference_queue_bindings.values():
            handle_queues.setdefault(
                binding.source_port_id,
                [],
            ).append(binding.queue_name)
            handle_streams.setdefault(
                binding.source_port_id,
                [],
            ).append(
                {
                    "queue_name": binding.queue_name,
                    "stream_id": binding.stream_id,
                    "protocol": binding.protocol_version.value,
                }
            )
        for handle_id, queue_names in handle_queues.items():
            snapshot_handle, handle = await (
                ActionInstanceService.resolve_node_handle_definition(
                    definition,
                    handle_id,
                )
            )
            handle_name = (
                handle.handle_name
                if handle
                else snapshot_handle.relabel
                if snapshot_handle and snapshot_handle.relabel
                else handle_id
            )
            if handle_name:
                outputs[handle_name] = {
                    "type": "reference",
                    "value": queue_names,
                    "streams": handle_streams[handle_id],
                }
    if definition:
        for source_handle in getattr(definition, "handles", []):
            if source_handle.type != "source":
                continue
            snapshot_handle, handle_definition = await (
                ActionInstanceService.resolve_node_handle_definition(
                    definition,
                    source_handle.id,
                )
            )
            handle_type = getattr(handle_definition, "type", None)
            handle_type = getattr(handle_type, "value", handle_type)
            if handle_type is None and snapshot_handle is not None:
                handle_type = snapshot_handle.data_type or "value"
            if handle_type != "value":
                continue
            if handle_definition:
                handle_name = handle_definition.handle_name
            elif snapshot_handle:
                handle_name = (
                    snapshot_handle.handle_name
                    or snapshot_handle.relabel
                    or snapshot_handle.port_id
                    or snapshot_handle.id
                )
            else:
                handle_name = None
            if handle_name:
                outputs.setdefault(
                    handle_name,
                    {"type": "value", "value": None},
                )
    for value in node_instance.outputs.values():
        if value.type != ActionConfigIOTypeEnum.REFERENCE:
            outputs[value.key] = {"type": value.type.value, "value": value.value}
    return inputs, outputs


@router.get(
    "/{component_run_id}/init",
    response_model=ApiResponseSchema[SDKComponentInitResponse],
    summary="获取组件运行上下文",
)
async def get_component_init(component_run_id: str):
    component_run = await ComponentRunModel.find_one({"_id": component_run_id})
    if component_run is None:
        return ApiResponseSchema.error(code=240417, message="组件运行实例不存在")
    if component_run.status not in {
        ComponentRunStatusEnum.DISPATCHED,
        ComponentRunStatusEnum.RUNNING,
    } or component_run.cancel_requested:
        return ApiResponseSchema.error(code=240420, message="组件运行实例已结束")
    if getattr(component_run, "execution_backend", None) != LOCAL_BACKEND:
        return ApiResponseSchema.error(code=240420, message="旧平台已关闭，禁止初始化旧组件运行")
    node_instance = await ActionInstanceNodeModel.find_one(
        {"_id": component_run.node_instance_id, "action_id": component_run.action_id}
    )
    if node_instance is None:
        return ApiResponseSchema.error(code=240417, message="节点实例不存在")
    action = await ActionInstanceModel.find_one(
        {
            "_id": component_run.action_id,
            "status": {
                "$in": [
                    ActionFlowStatusEnum.RUNNING,
                    ActionFlowStatusEnum.PAUSED,
                ]
            },
        }
    )
    if (
        action is None
        or node_instance.status != ActionInstanceNodeStatusEnum.RUNNING
        or node_instance.finalization_claimed
    ):
        return ApiResponseSchema.error(code=240420, message="组件运行实例已结束")
    definition = await ActionInstanceService.get_instance_node_definition(
        node_instance
    )
    if definition is None:
        return ApiResponseSchema.error(code=240418, message="节点定义不存在")
    config = unpack_dict(node_instance.configs) or {}
    inputs, outputs = await _build_io(node_instance, definition)

    now = datetime.now()
    started_at = component_run.started_at or now
    lease_expires_at = now + timedelta(seconds=settings.COMPONENT_LEASE_SECONDS)
    claim = await ComponentRunModel.find_one(
        {
            "_id": component_run_id,
            "status": {
                "$in": [
                    ComponentRunStatusEnum.DISPATCHED,
                    ComponentRunStatusEnum.RUNNING,
                ]
            },
            "cancel_requested": {"$ne": True},
        }
    ).update(
        {
            "$set": {
                "status": ComponentRunStatusEnum.RUNNING,
                "started_at": started_at,
                "last_heartbeat_at": now,
                "lease_expires_at": lease_expires_at,
                "updated_at": now,
            }
        }
    )
    if not claim or getattr(claim, "modified_count", 0) != 1:
        return ApiResponseSchema.error(code=240420, message="组件运行实例已结束")
    component_run.status = ComponentRunStatusEnum.RUNNING
    component_run.started_at = started_at
    component_run.last_heartbeat_at = now
    component_run.lease_expires_at = lease_expires_at
    await ActionInstanceService.activate_component_reference_outputs(
        component_run_id
    )
    component_run = await ComponentRunModel.find_one({"_id": component_run_id})
    node_instance = await ActionInstanceNodeModel.find_one(
        {
            "_id": node_instance.id,
            "action_id": action.id,
        }
    )
    action = await ActionInstanceModel.find_one(
        {
            "_id": action.id,
            "status": {
                "$in": [
                    ActionFlowStatusEnum.RUNNING,
                    ActionFlowStatusEnum.PAUSED,
                ]
            },
        }
    )
    if (
        component_run is None
        or component_run.status != ComponentRunStatusEnum.RUNNING
        or component_run.cancel_requested
        or node_instance is None
        or node_instance.status != ActionInstanceNodeStatusEnum.RUNNING
        or node_instance.finalization_claimed
        or action is None
    ):
        return ApiResponseSchema.error(code=240420, message="组件运行实例已结束")

    instance_config = getattr(node_instance, "instance_config", {}) or {}
    telegram = getattr(node_instance, "definition_id", None) == TELEGRAM_NODE_ID
    if telegram:
        if inputs or set(component_run.collector_releases) != {"telegram"}:
            raise ForbiddenException("Telegram 运行快照与专用节点不匹配")
        if (instance_config.get("telegram_mode") == "media_backfill"
                and (outputs or "candidates" not in (file_capabilities(component_run) or {}).get("operations", []))):
            raise ForbiddenException("补采缺少文件能力或连接了业务队列")
        config = {k: v for k, v in instance_config.items() if k in TelegramOptions.model_fields}
        config.update(platforms=["telegram"], crawler_type="default")
    feedback = bool(account_attempt(component_run) and instance_config.get("account_id"))
    return ApiResponseSchema.success(
        data=SDKComponentInitResponse(
            action_id=component_run.action_id,
            node_instance_id=node_instance.id,
            component_run_id=component_run.id,
            component_id=component_run.component_id,
            attempt=component_run.attempt,
            files=file_capabilities(component_run),
            messaging=telegram or component_run.component_id == VERIFY_STORAGE_ID,
            credential_access=feedback and instance_config.get("account_operation") == USE_CREDENTIALS,
            account_feedback=feedback,
            config=config,
            inputs=inputs,
            outputs=outputs,
            heartbeat_interval=settings.COMPONENT_HEARTBEAT_INTERVAL_SECONDS,
            lease_seconds=settings.COMPONENT_LEASE_SECONDS,
            timeout_seconds=component_run.timeout_seconds,
            reference_consumer_ack_timeout_seconds=(
                settings.REFERENCE_CONSUMER_ACK_TIMEOUT_SECONDS
            ),
            reference_consumer_ack_safety_margin_seconds=(
                settings.REFERENCE_CONSUMER_ACK_SAFETY_MARGIN_SECONDS
            ),
        )
    )


@router.post(
    "/{component_run_id}/heartbeat",
    response_model=ApiResponseSchema[SDKHeartbeatResponse],
    summary="上报组件运行心跳",
)
async def heartbeat(component_run_id: str, data: SDKHeartbeatRequest):
    component_run = await ComponentRunModel.find_one({"_id": component_run_id})
    if component_run is None:
        return ApiResponseSchema.error(code=240417, message="组件运行实例不存在")
    if component_run.status not in {
        ComponentRunStatusEnum.DISPATCHED,
        ComponentRunStatusEnum.RUNNING,
    } or (getattr(component_run, "execution_backend", None) != LOCAL_BACKEND):
        return ApiResponseSchema.success(
            data=SDKHeartbeatResponse(
                command="cancel",
                lease_expires_at=(
                    component_run.lease_expires_at or datetime.now()
                ).replace(tzinfo=timezone.utc).isoformat(),
            )
        )
    now = datetime.now()
    lease_expires_at = now + timedelta(seconds=settings.COMPONENT_LEASE_SECONDS)
    claim = await ComponentRunModel.find_one(
        {
            "_id": component_run_id,
            "status": {
                "$in": [
                    ComponentRunStatusEnum.DISPATCHED,
                    ComponentRunStatusEnum.RUNNING,
                ]
            },
        }
    ).update(
        {
            "$set": {
                "progress": data.progress,
                "last_heartbeat_at": now,
                "lease_expires_at": lease_expires_at,
                "updated_at": now,
            }
        }
    )
    if not claim or getattr(claim, "modified_count", 0) != 1:
        current = await ComponentRunModel.find_one({"_id": component_run_id})
        return ApiResponseSchema.success(
            data=SDKHeartbeatResponse(
                command="cancel",
                lease_expires_at=(
                    getattr(current, "lease_expires_at", None) or now
                ).replace(tzinfo=timezone.utc).isoformat(),
            )
        )
    component_run = await ComponentRunModel.find_one({"_id": component_run_id})
    if component_run is None:
        return ApiResponseSchema.error(code=240417, message="组件运行实例不存在")
    active_runs = await ComponentRunModel.find(
        {"node_instance_id": component_run.node_instance_id}
    ).to_list()
    average_progress = (
        sum(run.progress for run in active_runs) / len(active_runs)
        if active_runs
        else data.progress
    )
    await ActionInstanceService.update_progress(
        component_run.node_instance_id, average_progress
    )
    refreshed = create_component_token(
        component_run.action_id,
        component_run.node_instance_id,
        component_run.id,
        **await account_token_options(component_run),
        **file_token_options(component_run),
    )
    return ApiResponseSchema.success(
        data=SDKHeartbeatResponse(
            command="cancel" if component_run.cancel_requested else "continue",
            lease_expires_at=lease_expires_at.replace(tzinfo=timezone.utc).isoformat(),
            component_token=refreshed,
        )
    )


@router.post("/{component_run_id}/files/upload", summary="按单次授权上传私有采集文件")
async def upload_media(component_run_id: str, attempt: int, request: Request, response: Response):
    """仅传输一次性意图对应的原始字节，禁止重定向和任意对象定位。"""
    from app.service.files.telegram_media import upload

    context = request.state.component_context
    if context.component_run_id != component_run_id:
        raise ForbiddenException("文件请求的运行身份不一致")
    response.headers["Cache-Control"] = "no-store"
    return ApiResponseSchema.success(data=await upload(context, attempt, request))


@router.post("/{component_run_id}/files/candidates", summary="领取当前会话的媒体位置")
@router.post("/{component_run_id}/files/resolve", summary="确认文件复用与上传意图")
@router.post("/{component_run_id}/files/register", summary="登记文件清单")
@router.post("/{component_run_id}/files/status", summary="登记未归档位置")
@router.post("/{component_run_id}/files/prepare", summary="准备实体文件引用")
@router.post("/{component_run_id}/files/commit", summary="确认已写实体和文件引用")
@router.post("/{component_run_id}/files/receipts", summary="核对本轮文件回执")
async def file_batch(component_run_id: str, data: SDKFilesRequest, request: Request, response: Response):
    """从已经匹配的固定路径确认操作种类，不能通过请求载荷提升权限。"""
    context = request.state.component_context
    if context.component_run_id != component_run_id:
        raise ForbiddenException("文件请求的运行身份不一致")
    operation = request.scope["route"].path.rsplit("/", 1)[-1]
    response.headers["Cache-Control"] = "no-store"
    return ApiResponseSchema.success(data=await exchange_files(context, operation, data))


@router.post("/{component_run_id}/messaging", summary="核验消息批次、暂存与入库确认")
async def messaging_batch(component_run_id: str, data: SDKMessageRequest, request: Request, response: Response):
    """从本轮组件令牌关联生产者与入库节点，不接受调用方指定账号或库表。"""
    context = request.state.component_context
    if context.component_run_id != component_run_id or context.claims.get("message_attempt") != data.attempt:
        raise ForbiddenException("消息执行身份或运行次数不匹配")
    response.headers["Cache-Control"] = "no-store"
    return ApiResponseSchema.success(data=await exchange_batch(context, data))


@router.post(
    "/{component_run_id}/account/credentials",
    response_model=ApiResponseSchema[dict[str, Any]],
    summary="获取已绑定站点的应用与账号凭据",
)
async def get_bound_credentials(
    component_run_id: str, data: SDKAccountRequest, request: Request, response: Response,
):
    """只接受带有本轮范围的组件凭证。"""
    context = request.state.component_context
    if context.component_run_id != component_run_id:
        raise ForbiddenException("组件凭证与当前运行不匹配")
    response.headers["Cache-Control"] = "no-store"
    return ApiResponseSchema.success(data=await get_credentials(context, data))


@router.post(
    "/{component_run_id}/account/report",
    response_model=ApiResponseSchema[dict[str, Any]],
    summary="反馈冻结账号的站点访问状态",
)
async def report_bound_account(
    component_run_id: str, data: SDKAccountReportRequest, request: Request, response: Response,
):
    """反馈专用范围不能调用账号管理接口或覆盖会话。"""
    context = request.state.component_context
    if context.component_run_id != component_run_id:
        raise ForbiddenException("组件凭证与当前运行不匹配")
    response.headers["Cache-Control"] = "no-store"
    return ApiResponseSchema.success(data=await report_account_status(context, data))


@router.post(
    "/{component_run_id}/log-batches",
    response_model=ApiResponseSchema[ComponentLogBatchResponse],
    summary="批量提交组件运行日志",
)
async def submit_logs(component_run_id: str, batch: ComponentLogBatchRequest):
    component_run = await ComponentRunModel.find_one({"_id": component_run_id})
    if component_run is None:
        return ApiResponseSchema.error(code=240417, message="组件运行实例不存在")
    result = await ActionLogService.ingest(component_run, batch)
    return ApiResponseSchema.success(data=result)


@router.post(
    "/{component_run_id}/signals",
    response_model=ApiResponseSchema[ComponentSignalBatchResponse],
    summary="批量提交组件资源信号",
)
async def submit_signals(
    component_run_id: str,
    batch: ComponentSignalBatchRequest,
    request: Request,
):
    context = request.state.component_context
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > settings.COMPONENT_SIGNAL_MAX_REQUEST_BYTES:
                raise BadRequestException("组件信号请求大小超过限制")
        except ValueError as exc:
            raise BadRequestException("Content-Length 请求头格式无效") from exc
    if (
        len(batch.model_dump_json().encode("utf-8"))
        > settings.COMPONENT_SIGNAL_MAX_REQUEST_BYTES
    ):
        raise BadRequestException("组件信号请求大小超过限制")
    try:
        result = await ComponentSignalIngestionService().ingest_batch(
            context,
            batch,
        )
    except PermissionError as exc:
        raise ForbiddenException(str(exc)) from exc
    except ValueError as exc:
        raise BadRequestException(str(exc)) from exc
    return ApiResponseSchema.success(data=result)


@router.post(
    "/{component_run_id}/result",
    response_model=ApiResponseSchema[dict[str, Any]],
    summary="提交组件运行结果",
)
async def submit_result(component_run_id: str, result: SDKResultRequest):
    accepted = await ActionInstanceService.finish_component_run(component_run_id, result)
    if not accepted:
        return ApiResponseSchema.error(code=240419, message="组件运行结果未被接受")
    return ApiResponseSchema.success(data={"accepted": True})
