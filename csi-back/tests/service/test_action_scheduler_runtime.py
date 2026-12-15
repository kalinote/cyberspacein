"""独立调度进程的启动恢复、故障隔离与停机回归。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from app.models.action.action import ActionInstanceModel
from app.scheduler import __main__ as scheduler
from app.scheduler import runtime
from app.service.action import ActionInstanceService
from app.service.action import schedule
from app.service.action.schedule import ActionScheduleService
from app.service.reference_bridge import ReferenceBridgeService


@pytest.mark.asyncio
async def test_recover_rotates_after_bad_record_and_accepts_only_start_requests(monkeypatch):
    """坏记录不能饿死下一批，只有独立请求或旧计划可以进入启动队列。"""
    monkeypatch.setattr(schedule, "settings", SimpleNamespace(ACTION_SCHEDULER_BATCH_SIZE=2))
    monkeypatch.setattr(ActionScheduleService, "_start_cursor", None)
    collection = Mock()
    rows = collection.find.return_value.sort.return_value.limit.return_value
    rows.to_list = AsyncMock(side_effect=[
        [{"_id": "a"}, {"_id": "b"}], [{"_id": "c"}], [{"_id": "a"}],
    ])
    monkeypatch.setattr(ActionInstanceModel, "get_motor_collection", Mock(return_value=collection))
    start = AsyncMock(side_effect=[ValueError("无效快照"), True, False, True])
    monkeypatch.setattr(ActionInstanceService, "start", start)
    assert await ActionScheduleService.recover_ready_actions() == 1
    assert await ActionScheduleService.recover_ready_actions() == 0
    assert await ActionScheduleService.recover_ready_actions() == 1
    first, second, third = collection.find.call_args_list
    assert first.args[0] == {
        "status": "ready", "reference_queue_lifecycle": "active",
        "is_deleted": {"$ne": True}, "invocation_mode": "standalone",
        "visibility": "normal", "parent_action_id": None,
        "$or": [
            {"start_requested": True},
            {"start_requested": {"$exists": False}, "schedule_id": {"$type": "string"}},
        ],
    }
    assert second.args[0]["_id"] == {"$gt": "b"}
    assert third == first
    assert start.await_args_list == [call(key, pending_only=True) for key in "abca"]


@pytest.mark.asyncio
async def test_scheduler_runs_maintenance_during_blocked_scan_and_stops_bridges(monkeypatch):
    """计划阻塞和超时巡检报错均不能阻止启动、事件消费及桥接回收。"""
    stop = asyncio.Event()
    blocked = asyncio.Event()
    bridge_started = asyncio.Event()
    bridge_cancelled = asyncio.Event()

    async def hold_bridge(**kwargs):
        """持有模拟桥接直到调度器关闭，并确认释放。"""
        try:
            bridge_started.set()
            await blocked.wait()
        finally:
            bridge_cancelled.set()

    scan_queue = asyncio.Queue(maxsize=1)
    scan_queue.put_nowait("模拟慢扫描")
    scan = AsyncMock(side_effect=scan_queue.put)
    monkeypatch.setattr(ActionScheduleService, "scan_due_schedules", scan)
    monkeypatch.setattr(ActionScheduleService, "heartbeat", AsyncMock())
    monkeypatch.setattr(ActionScheduleService, "recover_ready_actions", AsyncMock(return_value=1))
    for method in (
        "expire_stale_actions", "expire_stale_component_runs", "reconcile_node_executions",
        "reconcile_ready_nodes", "consume_runtime_events", "retry_open_reference_aborts",
        "retry_failed_queue_cleanup", "finalize_reference_actions",
    ):
        monkeypatch.setattr(
            ActionInstanceService, method,
            AsyncMock(spec=getattr(ActionInstanceService, method), return_value=0),
        )
    ActionInstanceService.expire_stale_actions.side_effect = RuntimeError("模拟巡检异常")
    bridge = SimpleNamespace(id="bridge", lease_token="lease")
    monkeypatch.setattr(ReferenceBridgeService, "claim", AsyncMock(side_effect=[bridge, None]))
    monkeypatch.setattr(ReferenceBridgeService, "run_claimed", hold_bridge)
    task = asyncio.create_task(runtime.run_action_runtime(stop))
    try:
        await asyncio.wait_for(bridge_started.wait(), timeout=2)
        scan.assert_awaited_once()
        ActionScheduleService.heartbeat.assert_not_awaited()
        ActionScheduleService.recover_ready_actions.assert_awaited()
        ActionInstanceService.reconcile_ready_nodes.assert_awaited()
        ActionInstanceService.consume_runtime_events.assert_awaited()
        ActionInstanceService.retry_failed_queue_cleanup.assert_awaited()
    finally:
        stop.set()
        scan_queue.get_nowait()
        await asyncio.wait_for(task, timeout=2)
    assert bridge_cancelled.is_set()
    ActionScheduleService.heartbeat.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_start", [False, True])
async def test_scheduler_owns_workers_and_closes_connections(monkeypatch, fail_start):
    """正常退出和第二个消费者启动失败时均先停止消费者，再关闭数据库连接。"""
    history = Mock()
    for module, name in (
        ("app.scheduler.__main__", "mongodb"),
        ("app.scheduler.__main__", "redis"),
        ("app.db.elasticsearch", "elasticsearch"),
        ("app.db.rabbitmq", "rabbitmq"),
    ):
        for operation in ("init", "close"):
            method = f"{operation}_{name}"
            callback = AsyncMock()
            history.attach_mock(callback, method)
            monkeypatch.setattr(f"{module}.{method}", callback)
    monkeypatch.setattr("app.service.native_nodes.register_builtin_native_nodes", Mock())
    monkeypatch.setattr("app.service.alert_source_bootstrap.register_builtin_alert_sources", Mock())
    monkeypatch.setattr("app.service.action.log.ActionLogService.ensure_storage", AsyncMock())
    monkeypatch.setattr(asyncio.get_running_loop(), "add_signal_handler", Mock())
    for module, name, label in (
        ("entity_content_analysis_runtime", "EntityContentAnalysisRuntimeWorker", "analysis"),
        ("debug_output_runtime", "DebugOutputRuntimeWorker", "debug"),
    ):
        worker = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
        history.attach_mock(worker.start, f"start_{label}")
        history.attach_mock(worker.stop, f"stop_{label}")
        monkeypatch.setattr(f"app.service.{module}.{name}", Mock(return_value=worker))
    if fail_start:
        history.start_debug.side_effect = RuntimeError("模拟消费者启动失败")
    run = AsyncMock()
    monkeypatch.setattr(runtime, "run_action_runtime", run)
    if fail_start:
        with pytest.raises(RuntimeError, match="模拟消费者启动失败"):
            await scheduler.run_scheduler()
        run.assert_not_awaited()
    else:
        await scheduler.run_scheduler()
        run.assert_awaited_once()
    assert history.mock_calls == [
        call.init_mongodb(), call.init_redis(), call.init_elasticsearch(), call.init_rabbitmq(),
        call.start_analysis(), call.start_debug(), call.stop_debug(), call.stop_analysis(),
        call.close_rabbitmq(), call.close_elasticsearch(), call.close_redis(), call.close_mongodb(),
    ]
