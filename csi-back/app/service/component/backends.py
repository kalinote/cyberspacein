"""组件执行平台接口和 Crawlab 适配器。"""

import re
from datetime import datetime, timedelta
from typing import Any, Protocol
from urllib.parse import quote

from loguru import logger

from app.core.config import settings
from app.models.action.component_run import ComponentRunModel
from app.schemas.constants import COLLECTOR_COMPONENT_ID, CRAWLAB_BACKEND, LOCAL_BACKEND, ComponentRunStatusEnum
from app.utils.async_fetch import async_get, async_post, unwrap_response


class ExecutionBackend(Protocol):
    """按运行快照选择平台，平台异常不能触发跨平台重派。"""

    async def submit(
        self, component_id: str, command: str, command_args: list[str], priority: int
    ) -> Any:
        """返回平台受理回执，未取得回执时返回 None。"""
        ...

    async def inspect(self, task_id: str) -> str | None:
        """只读查询平台状态，无法确认时返回 None。"""
        ...

    async def cancel(self, task_id: str) -> bool:
        """请求终止平台任务并返回受理结果。"""
        ...


async def get_components(page: int = 1, page_size: int = 10):
    """仅在启用兼容模式时读取旧资源目录和统计。"""
    if not settings.CRAWLAB_ENABLED:
        return None
    try:
        response = await async_get(
            settings.CRAWLAB_BASE_URL + "/spiders",
            params={"page": page, "size": page_size, "sort": "[]", "stats": "true"},
            headers={"Authorization": settings.CRAWLAB_TOKEN},
        )
        return unwrap_response(response)
    except Exception as exc:
        logger.error(f"获取组件失败: {exc}")
        return None


class CrawlabBackend:
    """封装 Crawlab 任务接口，配置在每次调用时读取。"""

    async def submit(
        self, component_id: str, command: str, command_args: list[str], priority: int
    ) -> Any:
        """按节点命令和行动优先级提交组件。"""
        if not settings.CRAWLAB_ENABLED:
            return None
        try:
            response = await async_post(
                settings.CRAWLAB_BASE_URL + f"/spiders/{quote(component_id, safe='')}/run",
                data={
                    "cmd": command,
                    "param": " ".join(command_args),
                    "mode": "random",
                    "priority": priority,
                },
                headers={"Authorization": settings.CRAWLAB_TOKEN},
            )
            receipt = unwrap_response(response)
            # 随机派发只绑定唯一的任务，不能把批量回执的第一项当作本次任务。
            ids = receipt.get("task_ids") if isinstance(receipt, dict) else receipt
            if isinstance(ids, list):
                if len(ids) != 1:
                    return {}
                task = ids[0]
                if isinstance(task, dict):
                    task = task.get("task_id") or task.get("_id") or task.get("id")
                if isinstance(task, str) and task.strip():
                    return {"task_id": task.strip()}
                return {}
            if isinstance(receipt, str) and re.fullmatch(r"[0-9a-fA-F]{24}", receipt):
                return {"task_id": receipt}
            return receipt
        except Exception as exc:
            logger.error(f"运行组件失败: {exc}")
            return None

    async def inspect(self, task_id: str) -> str | None:
        """仅返回任务状态，避免暴露命令中的启动凭据。"""
        if not settings.CRAWLAB_ENABLED:
            return None
        try:
            response = await async_get(
                settings.CRAWLAB_BASE_URL + f"/tasks/{quote(task_id, safe='')}",
                headers={"Authorization": settings.CRAWLAB_TOKEN},
                timeout=5,
            )
            if not isinstance(response, dict) or response.get("code") not in {None, 0, 200}:
                return None
            data = unwrap_response(response)
            status = data.get("status") if isinstance(data, dict) else None
            return status if isinstance(status, str) and status else None
        except Exception as exc:
            logger.error(f"查询平台任务失败: {task_id}, 错误: {exc}")
            return None

    async def cancel(self, task_id: str) -> bool:
        """请求 Crawlab 停止任务，保持旧接口的响应判定。"""
        if not settings.CRAWLAB_ENABLED:
            return False
        try:
            response = await async_post(
                settings.CRAWLAB_BASE_URL + f"/tasks/{quote(task_id, safe='')}/cancel",
                data={},
                headers={"Authorization": settings.CRAWLAB_TOKEN},
                timeout=5,
            )
            if response is None or (
                isinstance(response, dict) and response.get("code") not in {None, 0, 200}
            ):
                logger.error(f"停止组件平台任务失败: {task_id}")
                return False
            return True
        except Exception as exc:
            logger.error(f"停止组件平台任务失败: {task_id}, 错误: {exc}")
            return False


class LocalBackend:
    """以组件运行记录作为本机队列，执行进程只领取已经派发的记录。"""

    async def submit(self, component_id: str, command: str, command_args: list[str], priority: int):
        """原子写入本机任务引用，不保存蓝图命令或启动凭证。"""
        if not settings.LOCAL_COMPONENT_CATALOG or len(settings.LOCAL_EXECUTOR_TOKEN) < 32:
            return None
        if command_args[-2:-1] != ["--component-run-id"]:
            return None
        run_id = command_args[-1]
        now = datetime.now()
        query = {"_id": run_id, "component_id": component_id, "execution_backend": LOCAL_BACKEND,
                 "cancel_requested": False, "local_release.sha256": {"$type": "string"}}
        if component_id == COLLECTOR_COMPONENT_ID:
            del query["local_release.sha256"]
            query["collector_releases"] = {"$type": "object", "$ne": {}}
        claim = await ComponentRunModel.find_one({**query, "status": ComponentRunStatusEnum.CREATED}).update(
            {"$set": {
                "status": ComponentRunStatusEnum.DISPATCHED,
                "platform_task_id": run_id,
                "dispatch_ref": f"local:{run_id}",
                "local_priority": priority,
                "lease_expires_at": now + timedelta(seconds=settings.COMPONENT_BOOTSTRAP_EXPIRE_SECONDS),
                "updated_at": now,
            }}
        )
        if not claim or claim.modified_count != 1:
            if not await ComponentRunModel.find_one({
                **query, "status": {"$in": [ComponentRunStatusEnum.DISPATCHED, ComponentRunStatusEnum.RUNNING]}
            }):
                return None
        return {"_id": run_id}

    async def inspect(self, task_id: str) -> str | None:
        """查询本机任务的权威状态。"""
        run = await ComponentRunModel.find_one({"_id": task_id, "execution_backend": LOCAL_BACKEND})
        return run.status.value if run else None

    async def cancel(self, task_id: str) -> bool:
        """阻止后续领取，由执行服务终止已启动的子进程。"""
        result = await ComponentRunModel.find_one(
            {"_id": task_id, "execution_backend": LOCAL_BACKEND}
        ).update({"$set": {"cancel_requested": True, "updated_at": datetime.now()}})
        return bool(result and result.matched_count)


BACKENDS: dict[str, ExecutionBackend] = {CRAWLAB_BACKEND: CrawlabBackend(), LOCAL_BACKEND: LocalBackend()}
