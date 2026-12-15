"""独立行动运行时，负责行动启动、节点恢复和队列维护。"""

import asyncio
from collections.abc import Awaitable, Callable
from uuid import uuid4

from loguru import logger

from app.core.config import settings
from app.service.action import ActionInstanceService
from app.service.action.schedule import ActionScheduleService, utc_now


async def _periodic(stop_event: asyncio.Event, interval: float, *jobs: Callable[[], Awaitable[int]]) -> None:
    """依次运行同组巡检，各任务失败时保留下一项和下一轮执行机会。"""
    while not stop_event.is_set():
        for job in jobs:
            if stop_event.is_set():
                return
            try:
                await job()
            except Exception as exc:
                logger.exception(f"行动后台任务 {job.__name__} 执行失败: {exc}")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
        except TimeoutError:
            pass


async def monitor_schedules(stop_event: asyncio.Event) -> None:
    """计划扫描独立运行，仅在扫描成功后刷新原有调度心跳。"""
    while not stop_event.is_set():
        scan_at = utc_now()
        try:
            triggered = await ActionScheduleService.scan_due_schedules(scan_at)
            await ActionScheduleService.heartbeat(scan_at)
            if triggered:
                logger.info(f"调度扫描完成，处理 {triggered} 个计划")
        except Exception as exc:
            logger.exception(f"行动调度扫描失败: {exc}")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=settings.ACTION_SCHEDULER_POLL_SECONDS)
        except TimeoutError:
            pass


async def monitor_reference_bridges(stop_event: asyncio.Event) -> None:
    """并发推进可恢复的 Reference 父子队列桥接。"""
    from app.service.reference_bridge import ReferenceBridgeService

    worker_id = f"reference-bridge:{uuid4()}"
    tasks: set[asyncio.Task] = set()
    try:
        while not stop_event.is_set():
            try:
                for task in tuple(tasks):
                    if not task.done():
                        continue
                    tasks.remove(task)
                    try:
                        task.result()
                    except asyncio.CancelledError:
                        pass
                    except Exception as exc:
                        logger.error(f"Reference桥接执行失败: {exc}")

                while len(tasks) < 16 and not stop_event.is_set():
                    bridge = await ReferenceBridgeService.claim(
                        worker_id=worker_id
                    )
                    if bridge is None:
                        break
                    tasks.add(
                        asyncio.create_task(
                            ReferenceBridgeService.run_claimed(
                                bridge_id=bridge.id,
                                worker_id=worker_id,
                                lease_token=bridge.lease_token,
                            )
                        )
                    )

                await ActionInstanceService.finalize_reference_actions()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error(f"Reference桥接巡检失败: {exc}")
            await asyncio.sleep(0.1)
    finally:
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


async def run_action_runtime(stop_event: asyncio.Event) -> None:
    """并发推进独立循环，退出时先回收所有巡检和桥接任务。

    Args:
        stop_event: 调度进程收到退出信号后设置的事件。
    """
    interval = settings.ACTION_TIMEOUT_CHECK_INTERVAL_SECONDS
    async with asyncio.TaskGroup() as group:
        tasks = [
            group.create_task(monitor_schedules(stop_event), name="计划扫描"),
            group.create_task(
                _periodic(stop_event, min(interval, 1.0), ActionScheduleService.recover_ready_actions),
                name="行动启动",
            ),
            group.create_task(
                _periodic(stop_event, min(interval, 1.0), ActionInstanceService.consume_runtime_events),
                name="运行事件",
            ),
            group.create_task(
                _periodic(
                    stop_event,
                    interval,
                    ActionInstanceService.expire_stale_actions,
                    ActionInstanceService.expire_stale_component_runs,
                    ActionInstanceService.reconcile_node_executions,
                    ActionInstanceService.reconcile_ready_nodes,
                ),
                name="超时与节点恢复",
            ),
            group.create_task(
                _periodic(
                    stop_event,
                    interval,
                    ActionInstanceService.retry_open_reference_aborts,
                    ActionInstanceService.retry_failed_queue_cleanup,
                ),
                name="队列维护",
            ),
            group.create_task(monitor_reference_bridges(stop_event), name="父子行动桥接"),
        ]
        await stop_event.wait()
        # 先停止领取，给正在写入的启动状态和派发回执留出完成时间。
        _, unfinished = await asyncio.wait(tasks, timeout=5)
        for task in unfinished:
            task.cancel()
