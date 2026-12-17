"""行动组件的本机派发和取消。"""

from datetime import datetime, timedelta

from app.core.config import settings
from app.models.action.action import ActionInstanceModel
from app.models.action.component_run import ComponentRunModel
from app.schemas.constants import (
    COLLECTOR_COMPONENT_ID,
    LOCAL_BACKEND,
    ActionFlowStatusEnum,
    ComponentRunStatusEnum,
)


async def cancel_component_run(component_run: ComponentRunModel) -> bool:
    """仅通知本机执行器终止当前运行，禁止对历史平台记录发出指令。"""
    if component_run.execution_backend != LOCAL_BACKEND:
        return False
    result = await ComponentRunModel.find_one(
        {"_id": component_run.id, "execution_backend": LOCAL_BACKEND}
    ).update({"$set": {"cancel_requested": True, "updated_at": datetime.now()}})
    return bool(result and result.matched_count)


async def dispatch_component_run(
    component_run: ComponentRunModel,
    *,
    priority: int = 5,
) -> bool | None:
    """原子派发组件，暂停时返回 None 保留待派发记录，失败时返回 False。"""
    if component_run.execution_backend != LOCAL_BACKEND:
        return False
    action = await ActionInstanceModel.find_one({"_id": component_run.action_id})
    if action is not None and action.status == ActionFlowStatusEnum.PAUSED:
        return None
    if action is None or action.status != ActionFlowStatusEnum.RUNNING:
        component_run.status = ComponentRunStatusEnum.CANCELLED
        component_run.cancel_requested = True
        component_run.error_message = "行动已结束，组件不再派发"
        component_run.finished_at = datetime.now()
        component_run.updated_at = datetime.now()
        await component_run.save()
        return False
    now = datetime.now()
    pending = {
        "_id": component_run.id,
        "execution_backend": LOCAL_BACKEND,
        "component_id": component_run.component_id,
        "cancel_requested": False,
    }
    if settings.LOCAL_COMPONENT_CATALOG and len(settings.LOCAL_EXECUTOR_TOKEN) >= 32:
        query = dict(pending)
        if component_run.component_id == COLLECTOR_COMPONENT_ID:
            query["collector_releases"] = {"$type": "object", "$ne": {}}
        else:
            query["local_release.sha256"] = {"$type": "string"}
        claim = await ComponentRunModel.find_one(
            {**query, "status": ComponentRunStatusEnum.CREATED}
        ).update({"$set": {
            "status": ComponentRunStatusEnum.DISPATCHED,
            "platform_task_id": component_run.id,
            "dispatch_ref": f"local:{component_run.id}",
            "local_priority": priority,
            "lease_expires_at": now + timedelta(seconds=settings.COMPONENT_BOOTSTRAP_EXPIRE_SECONDS),
            "updated_at": now,
        }})
        if claim and claim.modified_count == 1:
            return True
        # 并发恢复时另一调度请求可能已经完成派发。
        if await ComponentRunModel.find_one({
            **query, "status": {"$in": [ComponentRunStatusEnum.DISPATCHED, ComponentRunStatusEnum.RUNNING]}
        }):
            return True
    await ComponentRunModel.find_one({**pending, "status": ComponentRunStatusEnum.CREATED}).update(
        {"$set": {
            "status": ComponentRunStatusEnum.FAILED, "finished_at": now, "updated_at": now,
            "error_message": "本机执行未启用或组件发布快照无效",
        }}
    )
    return False
