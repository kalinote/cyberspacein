"""app.service.component 对外部 Crawlab 调用的测试（HTTP 使用 mock）。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.service.component import service as component_svc
from app.models.action.component_run import ComponentRunModel


@pytest.mark.asyncio
@pytest.mark.usefixtures("legacy_crawlab")
async def test_legacy_task_reference_routes_to_crawlab(monkeypatch):
    """旧记录仅有派发引用时，查询和取消使用相同的远程任务 ID。"""
    run = ComponentRunModel.model_construct(
        id="run-1", action_id="a", node_instance_id="n", component_id="c",
        dispatch_ref="component-run:run-1:task-1",
    )
    assert run.execution_backend == "crawlab"
    get = AsyncMock(return_value={"code": 0, "data": {"status": "running", "param": "隐藏"}})
    post = AsyncMock(return_value={"code": 0})
    monkeypatch.setattr("app.service.component.backends.async_get", get)
    monkeypatch.setattr("app.service.component.backends.async_post", post)
    assert await component_svc.inspect_component_run(run) == "running"
    assert await component_svc.cancel_component_run(run)
    assert get.await_args.args[0].endswith("/tasks/task-1")
    assert post.await_args.args[0].endswith("/tasks/task-1/cancel")
    assert run.platform_task_id is None


@pytest.mark.asyncio
async def test_frozen_platform_handles_all_operations(monkeypatch):
    """已注册的其他执行平台独立处理派发、查询和取消。"""
    backend = AsyncMock()
    backend.submit.return_value = {"task_id": "task-2"}
    backend.inspect.return_value = "running"
    backend.cancel.return_value = True
    monkeypatch.setitem(component_svc.BACKENDS, "test", backend)
    run = SimpleNamespace(execution_backend="test", platform_task_id="task-2")
    receipt = await component_svc.run_component("c", "cmd", ["arg"], 3, execution_backend="test")
    assert receipt == {"task_id": "task-2"}
    assert await component_svc.inspect_component_run(run) == "running"
    assert await component_svc.cancel_component_run(run)
    backend.submit.assert_awaited_once_with("c", "cmd", ["arg"], 3)
    backend.inspect.assert_awaited_once_with("task-2")
    backend.cancel.assert_awaited_once_with("task-2")


@pytest.mark.asyncio
async def test_unknown_backend_and_unconfirmed_task_never_call_crawlab(monkeypatch):
    """未知平台和本地占位引用都不能误操作 Crawlab。"""
    backend = AsyncMock()
    monkeypatch.setitem(component_svc.BACKENDS, "crawlab", backend)
    assert await component_svc.run_component("c", "cmd", [], execution_backend="unknown") is None
    for run in (
        SimpleNamespace(id="run", execution_backend="unknown", platform_task_id="task"),
        SimpleNamespace(id="run", platform_task_id=None, dispatch_ref="component-run:run"),
    ):
        assert await component_svc.inspect_component_run(run) is None
        assert not await component_svc.cancel_component_run(run)
    assert backend.mock_calls == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("legacy_crawlab")
async def test_crawlab_dispatch_uses_node_command_and_priority(monkeypatch):
    """验证派发请求明确覆盖平台默认命令，并透传参数顺序和优先级。"""
    post = AsyncMock(return_value={"data": {"_id": "task-1"}})
    monkeypatch.setattr("app.service.component.backends.async_post", post)
    result = await component_svc.run_component(
        "component-1", "csi-component", ["run", "main:run", "--component-run-id", "run-1"],
        priority=7,
    )
    assert result == {"_id": "task-1"}
    post.assert_awaited_once()
    assert post.await_args.args[0].endswith("/spiders/component-1/run")
    assert post.await_args.kwargs["data"] == {
        "cmd": "csi-component",
        "param": "run main:run --component-run-id run-1",
        "mode": "random",
        "priority": 7,
    }


@pytest.mark.asyncio
@pytest.mark.usefixtures("legacy_crawlab")
async def test_get_components_success(monkeypatch: pytest.MonkeyPatch) -> None:
    # 正常返回 unwrap_response 解包后的 data 字段
    monkeypatch.setattr(
        "app.service.component.backends.async_get",
        AsyncMock(return_value={"data": {"list": []}}),
    )
    out = await component_svc.get_components(page=1, page_size=10)
    assert out == {"list": []}


@pytest.mark.asyncio
@pytest.mark.usefixtures("legacy_crawlab")
async def test_get_components_exception_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    # 请求异常时返回 None
    monkeypatch.setattr(
        "app.service.component.backends.async_get",
        AsyncMock(side_effect=RuntimeError("network")),
    )
    out = await component_svc.get_components()
    assert out is None
