"""行动组件调用与运行服务。"""

from datetime import datetime, timedelta
from loguru import logger
from app.core.config import settings
from app.models.action.action import ActionInstanceModel
from app.models.action.component_run import ComponentRunModel
from app.schemas.constants import CRAWLAB_BACKEND, LOCAL_BACKEND, ActionFlowStatusEnum, ComponentRunStatusEnum
from app.service.component.backends import BACKENDS, get_components as get_components

logger = logger.bind(name=__name__)


async def run_component(
    component_id: str,
    command: str,
    command_args: list[str],
    priority: int = 5,
    *,
    execution_backend: str = CRAWLAB_BACKEND,
):
    """按指定平台提交组件，兼容未指定平台的旧入口。"""
    backend = BACKENDS.get(execution_backend)
    if backend is None:
        logger.error(f"未注册的组件执行平台: {execution_backend}")
        return None
    return await backend.submit(component_id, command, command_args, priority)


def _platform_task_id(component_run: ComponentRunModel) -> str | None:
    """优先使用独立任务 ID，兼容仅在派发引用中保存任务 ID 的旧记录。"""
    if component_run.platform_task_id:
        return component_run.platform_task_id
    _, separator, task_id = (component_run.dispatch_ref or "").rpartition(":")
    if separator and task_id and task_id != component_run.id:
        return task_id
    return None


async def inspect_component_run(component_run: ComponentRunModel) -> str | None:
    """查询实际执行平台状态，不改变 CSI 的业务终态。"""
    backend = BACKENDS.get(getattr(component_run, "execution_backend", CRAWLAB_BACKEND))
    task_id = _platform_task_id(component_run)
    if backend is None or not task_id:
        return None
    return await backend.inspect(task_id)


async def cancel_component_run(component_run: ComponentRunModel) -> bool:
    """按运行记录冻结的平台取消任务，禁止回退到其他平台。"""
    backend = BACKENDS.get(getattr(component_run, "execution_backend", CRAWLAB_BACKEND))
    task_id = _platform_task_id(component_run)
    if backend is None or not task_id:
        logger.warning(f"组件运行缺少可用平台或任务 ID，无法主动停止: {component_run.id}")
        return False
    return await backend.cancel(task_id)


async def dispatch_component_run(
    component_run: ComponentRunModel,
    command: str,
    command_args: list[str],
    priority: int = 5,
) -> bool:
    """原子领取组件运行，并将平台回执关联到该运行。"""
    action = await ActionInstanceModel.find_one({"_id": component_run.action_id})
    if action is not None and action.status == ActionFlowStatusEnum.PAUSED:
        return False
    if action is None or action.status != ActionFlowStatusEnum.RUNNING:
        component_run.status = ComponentRunStatusEnum.CANCELLED
        component_run.cancel_requested = True
        component_run.error_message = "行动已结束，组件不再派发"
        component_run.finished_at = datetime.now()
        component_run.updated_at = datetime.now()
        await component_run.save()
        return False
    execution_backend = getattr(component_run, "execution_backend", CRAWLAB_BACKEND)
    if execution_backend == LOCAL_BACKEND:
        result = await run_component(
            component_run.component_id, "", ["--component-run-id", component_run.id],
            priority=priority, execution_backend=execution_backend,
        )
        if result is None:
            now = datetime.now()
            await ComponentRunModel.find_one({
                "_id": component_run.id, "execution_backend": LOCAL_BACKEND,
                "status": ComponentRunStatusEnum.CREATED, "cancel_requested": False,
            }).update({"$set": {
                "status": ComponentRunStatusEnum.FAILED, "finished_at": now, "updated_at": now,
                "error_message": "本机执行未启用或组件发布快照无效",
            }})
        return result is not None
    if not settings.CRAWLAB_ENABLED:
        logger.error(f"组件运行 {component_run.id} 依赖非本机执行平台，已拦截派发")
        return False
    # 仅旧的 Crawlab 记录允许缺少平台字段，拒绝使用过期快照领取其他平台的任务。
    platform_filter = (
        {"$or": [{"execution_backend": CRAWLAB_BACKEND}, {"execution_backend": {"$exists": False}}]}
        if execution_backend == CRAWLAB_BACKEND
        else {"execution_backend": execution_backend}
    )
    dispatch_key = f"component-run:{component_run.id}"
    now = datetime.now()
    claim = await ComponentRunModel.find_one(
        {
            "_id": component_run.id,
            "status": ComponentRunStatusEnum.CREATED,
            "cancel_requested": False,
            **platform_filter,
        }
    ).update(
        {
            "$set": {
                "status": ComponentRunStatusEnum.DISPATCHED,
                "dispatch_ref": dispatch_key,
                "execution_backend": execution_backend,
                "lease_expires_at": now
                + timedelta(
                    seconds=settings.COMPONENT_BOOTSTRAP_EXPIRE_SECONDS
                ),
                "updated_at": now,
            }
        }
    )
    if not claim or getattr(claim, "modified_count", 0) != 1:
        current = await ComponentRunModel.find_one({"_id": component_run.id})
        return bool(
            current
            and current.status
            in {ComponentRunStatusEnum.DISPATCHED, ComponentRunStatusEnum.RUNNING}
        )

    result = await run_component(
        component_run.component_id,
        command,
        command_args,
        priority=priority,
        execution_backend=execution_backend,
    )
    component_run = await ComponentRunModel.find_one({"_id": component_run.id})
    if component_run is None:
        return False
    if result is None:
        now = datetime.now()
        await ComponentRunModel.find_one(
            {
                "_id": component_run.id,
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
                    "status": ComponentRunStatusEnum.FAILED,
                    "error_message": (
                        "Crawlab 未接受组件运行任务"
                        if execution_backend == CRAWLAB_BACKEND
                        else f"组件执行平台未接受任务: {execution_backend}"
                    ),
                    "finished_at": now,
                    "updated_at": now,
                }
            }
        )
        return False
    update_fields = {"updated_at": datetime.now()}
    if isinstance(result, dict):
        platform_ref = result.get("_id") or result.get("id") or result.get("task_id")
        if isinstance(platform_ref, (str, int)) and not isinstance(platform_ref, bool) and platform_ref:
            platform_ref = str(platform_ref)
            update_fields.update(
                {
                    "platform_task_id": platform_ref,
                    "dispatch_ref": f"{dispatch_key}:{platform_ref}",
                }
            )
    if "platform_task_id" not in update_fields:
        logger.warning(f"平台回执缺少唯一任务 ID，无法主动查询或停止: {component_run.id}")
    await ComponentRunModel.find_one({"_id": component_run.id}).update(
        {"$set": update_fields}
    )
    component_run = await ComponentRunModel.find_one({"_id": component_run.id})
    if component_run is None:
        return False
    if (
        component_run.cancel_requested
        or component_run.status
        not in {ComponentRunStatusEnum.DISPATCHED, ComponentRunStatusEnum.RUNNING}
    ):
        await cancel_component_run(component_run)
        return False
    return True
