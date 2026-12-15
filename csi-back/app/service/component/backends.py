"""组件执行平台接口和 Crawlab 适配器。"""

import re
from typing import Any, Protocol
from urllib.parse import quote

from loguru import logger

from app.core.config import settings
from app.schemas.constants import CRAWLAB_BACKEND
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
    """兼容旧组件目录，暂时从 Crawlab 读取资源和统计。"""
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


BACKENDS: dict[str, ExecutionBackend] = {CRAWLAB_BACKEND: CrawlabBackend()}
