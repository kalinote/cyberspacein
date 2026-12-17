"""本机执行服务的领取、取消和退出确认。"""

import asyncio
import json
from datetime import datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.core.config import settings
from app.db.mongodb import get_mongodb
from app.db.redis import get_redis
from app.models.action.action import ActionInstanceModel
from app.models.action.component_run import ComponentRunModel
from app.schemas.action.sdk import SDKResultRequest
from app.schemas.constants import LOCAL_BACKEND, ActionFlowStatusEnum, ComponentRunStatusEnum as Status
from app.schemas.response import ApiResponseSchema
from app.service.action import ActionInstanceService
from app.service.component.auth import issue_component_bootstrap
from app.service.component.catalog import LEGACY_DEFAULT, active_releases, read_catalog

router = APIRouter(prefix="/local", tags=["本机组件执行"])
_HEARTBEAT = f"{settings.AUTH_REDIS_NAMESPACE}:local-executor:heartbeat"


class ProcessReport(BaseModel):
    claim_id: str = Field(pattern="^[a-f0-9]{32}$")
    exit_code: int | None = None
    error: Literal["组件制品或共享环境校验失败", "组件进程启动失败", "执行服务关闭"] | None = None


class WorkerPoll(BaseModel):
    environment: str = Field(pattern="^[a-f0-9]{64}$")
    capacity: int = Field(ge=1, le=32)
    reports: list[ProcessReport] = Field(default_factory=list, max_length=32)
    draining: bool = False


class Publication(BaseModel):
    component_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,100}$")
    operation: Literal["activate", "disable", "crawlab"]
    expected_revision: int = Field(ge=0)
    version: str | None = Field(default=None, pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


@router.get("/catalog", summary="查看本机组件审核、试跑和发布历史")
async def local_catalog():
    """发布账户可以查看候选版本和当前发布修订号。"""
    if not settings.LOCAL_COMPONENT_CATALOG:
        return ApiResponseSchema.error(240425, "未启用本机组件")
    try:
        versions = (
            {}
            if settings.LOCAL_COMPONENT_INBOX and not Path(settings.LOCAL_COMPONENT_CATALOG).exists()
            else await asyncio.to_thread(read_catalog)
        )
    except ValueError as exc:
        return ApiResponseSchema.error(240425, str(exc))
    published = await get_mongodb().local_components.find({}).to_list(length=None)
    return ApiResponseSchema.success(
        data={
            "versions": versions,
            "published": published,
            "crawlab_enabled": settings.CRAWLAB_ENABLED,
            "legacy_collectors": sorted(LEGACY_DEFAULT) if settings.CRAWLAB_ENABLED else [],
        }
    )


@router.post("/publish", summary="发布、回滚或停用本机组件")
async def publish_component(body: Publication, request: Request):
    """核对候选版本与在线环境，以修订号进行条件切换并同时追加审计。

    Args:
        body: 操作目标和管理员查看目录时的修订号。
        request: 已通过发布权限校验的请求。
    """
    if not settings.LOCAL_COMPONENT_CATALOG:
        return ApiResponseSchema.error(240425, "未启用本机组件")
    if body.operation == "crawlab" and not settings.CRAWLAB_ENABLED:
        return ApiResponseSchema.error(240425, "旧平台已关闭，请发布经过审核的本机版本")
    collection = get_mongodb().local_components
    current = await collection.find_one({"_id": body.component_id})
    if (current or {}).get("revision", 0) != body.expected_revision:
        return ApiResponseSchema.error(240425, "发布记录已变化，请刷新")
    if (
        body.operation == "crawlab"
        and body.component_id.startswith("collector_")
        and body.component_id.removeprefix("collector_") not in LEGACY_DEFAULT
    ):
        return ApiResponseSchema.error(240425, "旧采集入口未登记该站点，无法切回")
    changes = {"mode": body.operation, "release": None, "capabilities": []}
    if body.operation == "activate":
        try:
            versions = await asyncio.to_thread(read_catalog)
            record = versions[body.component_id][body.version]
        except (KeyError, ValueError):
            return ApiResponseSchema.error(240425, "找不到有效的候选版本")
        release = record["release"]
        if body.component_id.startswith("collector_"):
            manifest = record.get("manifest", {})
            if (
                manifest.get("type") != "collector"
                or "collector_" + manifest.get("id", "") != body.component_id
            ):
                return ApiResponseSchema.error(240425, "采集器标识无效")
            changes["capabilities"] = manifest["capabilities"]
        if not record.get("approved") or not record.get("tested") or release["sha256"] != body.sha256:
            return ApiResponseSchema.error(240425, "审核、试跑或摘要校验未通过")
        key = body.version.replace(".", "_")
        previous = (current or {}).get("versions", {}).get(key)
        if current and current["mode"] == "activate" and current["release"] == release:
            return ApiResponseSchema.error(240425, "该版本已生效")
        if previous and previous["release"] != release:
            return ApiResponseSchema.error(240425, "同一版本不能更换制品或运行环境")
        worker = json.loads(await get_redis().get(_HEARTBEAT) or "{}")
        if worker.get("draining") or worker.get("environment") != release["environment"]:
            return ApiResponseSchema.error(240425, "本机执行服务离线或环境不兼容")
        changes["release"] = release
        changes[f"versions.{key}"] = record
    elif current is None:
        return ApiResponseSchema.error(240425, "本机组件尚未发布")
    audit = {
        "operator": str(request.state.auth_context.user.id),
        "at": datetime.now(),
        "operation": body.operation,
        "release": changes["release"],
    }
    try:
        result = await collection.update_one(
            {"_id": body.component_id, "revision": body.expected_revision},
            {"$set": changes, "$inc": {"revision": 1}, "$push": {"history": audit}},
            upsert=current is None,
        )
    except DuplicateKeyError:
        return ApiResponseSchema.error(240425, "发布记录已变化，请刷新")
    if not result.modified_count and result.upserted_id is None:
        return ApiResponseSchema.error(240425, "发布记录已变化，请刷新")
    return ApiResponseSchema.success(data={"revision": body.expected_revision + 1})


@router.get("/status", summary="查看本机执行状态与当前发布版本")
async def local_status():
    """只显示非敏感版本、并发、心跳和等待领取数量。"""
    if not settings.LOCAL_COMPONENT_CATALOG:
        return ApiResponseSchema.success(data={"enabled": False})
    heartbeat = json.loads(await get_redis().get(_HEARTBEAT) or "null")
    waiting = await ComponentRunModel.get_motor_collection().count_documents(
        {
            "execution_backend": LOCAL_BACKEND,
            "status": Status.DISPATCHED,
            "local_claim_id": None,
            "cancel_requested": False,
        }
    )
    return ApiResponseSchema.success(
        data={
            "enabled": True,
            "online": bool(heartbeat and not heartbeat["draining"]),
            "waiting": waiting,
            "worker": heartbeat,
            "components": await active_releases(),
        }
    )


@router.post("/poll", summary="本机执行服务同步进程状态并领取任务")
async def poll_worker(body: WorkerPoll):
    """按领取标识同步进程，SDK 已提交的终态优先，未提交的异常退出由本接口收敛。

    Args:
        body: 单机执行服务当前持有的进程和可用容量。
    """
    now = datetime.now()
    stops = []
    for report in body.reports:
        query = {"execution_backend": LOCAL_BACKEND, "local_claim_id": report.claim_id}
        run = await ComponentRunModel.find_one(query)
        if run is None or run.status not in {Status.DISPATCHED, Status.RUNNING}:
            if run is None or run.status in {Status.TIMED_OUT, Status.CANCELLED}:
                stops.append(report.claim_id)
            continue
        if report.exit_code is not None:
            await ActionInstanceService.finish_component_run(
                run.id,
                SDKResultRequest(
                    result_id=f"local:{report.claim_id}",
                    attempt=run.attempt,
                    status="cancelled" if run.cancel_requested else "failed",
                    exit_code=report.exit_code,
                    error="组件已停止" if run.cancel_requested else report.error or "组件退出前未提交结果",
                ),
                _active_run_filter=query,
            )
        elif run.cancel_requested:
            stops.append(report.claim_id)

    running = sum(report.exit_code is None for report in body.reports)
    await get_redis().set(
        _HEARTBEAT,
        json.dumps(
            {
                "environment": body.environment,
                "capacity": body.capacity,
                "running": running,
                "updated_at": now.isoformat(),
                "draining": body.draining,
            }
        ),
        ex=15,
    )
    result = {"stop": stops, "task": None}
    if not body.draining and running < body.capacity:
        result["task"] = await claim_local_run()
    return ApiResponseSchema.success(data=result)


async def claim_local_run() -> dict | None:
    """按优先级领取未过期任务，领取成功后才签发一次性引导码。"""
    collection = ComponentRunModel.get_motor_collection()
    query = {
        "execution_backend": LOCAL_BACKEND,
        "status": Status.DISPATCHED,
        "local_claim_id": None,
        "cancel_requested": False,
        "lease_expires_at": {"$gt": datetime.now()},
    }
    claim_id = uuid4().hex
    # 暂停中的高优先级任务不能堵住其他行动的领取。
    candidates = collection.find(query, {"action_id": 1}).sort([("local_priority", -1), ("created_at", 1)])
    skipped = set()
    async for item in candidates:
        if item["action_id"] in skipped:
            continue
        action = await ActionInstanceModel.find_one(
            {"_id": item["action_id"], "status": ActionFlowStatusEnum.RUNNING}
        )
        if not action:
            skipped.add(item["action_id"])
            continue
        run = await collection.find_one_and_update(
            {**query, "_id": item["_id"], "lease_expires_at": {"$gt": datetime.now()}},
            {"$set": {"local_claim_id": claim_id}},
            return_document=ReturnDocument.AFTER,
        )
        if not run:
            continue
        try:
            bootstrap = await issue_component_bootstrap(run["action_id"], run["node_instance_id"], run["_id"])
        except Exception:
            await collection.update_one(
                {"_id": run["_id"], "local_claim_id": claim_id, "status": Status.DISPATCHED},
                {"$set": {"local_claim_id": None}},
            )
            raise
        return {
            "claim_id": claim_id,
            "run_id": run["_id"],
            "component_id": run["component_id"],
            "release": run.get("local_release"),
            "collector_releases": run.get("collector_releases", {}),
            "collector_reference_output": run.get("collector_reference_output", False),
            "bootstrap": bootstrap,
        }
    return None
