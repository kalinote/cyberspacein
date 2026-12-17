"""派发与取消只作用于本机已发布的运行。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.service.component import service
from app.models.action.component_run import ComponentRunModel


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", [None, "historical", "unknown"])
async def test_non_local_records_cannot_execute(monkeypatch, backend):
    """历史记录即使有平台任务标识也不允许派发和取消。"""
    run = ComponentRunModel.model_construct(
        id="run-1", action_id="a", component_id="c", platform_task_id="old",
        **({"execution_backend": backend} if backend else {}),
    )
    find = MagicMock()
    monkeypatch.setattr(ComponentRunModel, "find_one", find)
    assert not await service.dispatch_component_run(run)
    assert not await service.cancel_component_run(run)
    find.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("claimed", [True, False])
async def test_dispatch_claim_and_lease(monkeypatch, claimed):
    """失去派发权时只确认已有运行，不重新创建运行或重复派发。"""
    run = SimpleNamespace(id="r", component_id="c", action_id="a", execution_backend="local")
    monkeypatch.setattr(service.settings, "LOCAL_COMPONENT_CATALOG", "catalog.json")
    monkeypatch.setattr(service.settings, "LOCAL_EXECUTOR_TOKEN", "x" * 40)
    monkeypatch.setattr(service.ActionInstanceModel, "find_one", AsyncMock(return_value=SimpleNamespace(status="running")))
    write = AsyncMock(return_value=SimpleNamespace(modified_count=int(claimed)))
    current = AsyncMock(return_value=run)
    find = MagicMock(side_effect=[SimpleNamespace(update=write)] + ([] if claimed else [current()]))
    monkeypatch.setattr(ComponentRunModel, "find_one", find)
    assert await service.dispatch_component_run(run, priority=7)
    assert find.call_count == (1 if claimed else 2)
    assert find.call_args_list[0].args[0]["execution_backend"] == "local"
    update = write.await_args.args[0]["$set"]
    assert update["local_priority"] == 7 and update["lease_expires_at"] > update["updated_at"]
    assert update["platform_task_id"] == run.id
