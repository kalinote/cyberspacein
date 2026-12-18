"""分析与进程统计。"""

import os
import socket
from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.v1.endpoints.studio import audit
from app.core.config import settings
from app.core.exceptions import ForbiddenException
from app.db.mongodb import get_mongodb
from app.schemas.response import ApiResponseSchema as R
from app.service.analyst.access import scope, session_filter, workspace_filter, READ
from app.service.analyst.investigation import REPORT_READ
from app.service.studio_metrics import analysis_queue_status, sample_process

router = APIRouter(prefix="/studio", tags=["运行统计"])
SUMS = ("input", "output", "cached", "tools", "calls", "metered")


class MetricConfig(BaseModel):
    kind: Literal["price", "tags"]
    key: str = Field(min_length=1, max_length=200)
    tags: list[str] = Field(default_factory=list, max_length=30)
    input: float = Field(default=0, ge=0, le=1e7)
    output: float = Field(default=0, ge=0, le=1e7)
    cached: float = Field(default=0, ge=0, le=1e7)


def rollup_query(filters):
    """按运行、模型和子任务聚合，不把子任务重复计入总量。"""
    return [
        {"$match": filters},
        {
            "$group": {
                "_id": {"run": "$run", "model": "$model", "child": "$child"},
                "first": {"$min": "$first"},
                **{key: {"$sum": "$" + key} for key in SUMS},
            }
        },
    ]


async def compact_metrics():
    """归档已终止的运行用量，归档成功后再清理调用明细。"""
    db = get_mongodb()
    await db.studio_calls.create_index("run")
    await db.studio_calls.create_index("at")
    await db.studio_processes.delete_many(
        {"at": {"$lt": datetime.now() - timedelta(days=1)}}
    )
    cutoff = datetime.now() - timedelta(days=max(1, settings.RUN_METRIC_DAYS))
    async for item in db.studio_calls.aggregate(
        [
            {"$match": {"at": {"$lt": cutoff}}},
            {"$group": {"_id": "$run"}},
            {"$limit": 1000},
        ]
    ):
        key = item["_id"]
        terminal = {"_id": key, "active": False}
        if not await db.nanobot_runs.find_one(terminal, {"_id": 1}):
            if not await db.entity_content_analysis_runs.find_one(terminal, {"_id": 1}):
                continue
        groups = await db.studio_calls.aggregate(rollup_query({"run": key})).to_list(
            None
        )
        if groups:
            await db.studio_totals.replace_one(
                {"_id": key}, {"groups": groups}, upsert=True
            )
            await db.studio_calls.delete_many({"run": key})


@router.post("/pricing")
async def configure(data: MetricConfig):
    """保存引擎标签或按百万 Token 计价的模型单价。"""
    db = get_mongodb()
    actor = scope.get()
    if not actor or not actor.allows("operation:agent:pricing:update"):
        raise ForbiddenException("没有维护计价和标签的权限")
    if data.kind == "tags" and not await db.nanobot_agents.find_one(
        workspace_filter("workspace_id", {"_id": data.key}), {"_id": 1}
    ):
        raise ForbiddenException("不可修改该分析引擎的标签")
    await db.studio_config.replace_one(
        {"_id": data.kind + ":" + data.key}, data.model_dump(), upsert=True
    )
    await audit(
        "metrics", data.key, "设置模型价格" if data.kind == "price" else "设置引擎标签", f"操作人 {actor.user_id}"
    )
    return R.success()


@router.get("/resources")
async def resources():
    """返回最近两分钟内上报的分析 Worker 和服务进程。"""
    await sample_process(f"API:{socket.gethostname()}:{os.getpid()}")
    rows = (
        await get_mongodb()
        .studio_processes.find(
            {"at": {"$gte": datetime.now() - timedelta(minutes=2)}},
            {"cpu": 0, "clock": 0},
        )
        .to_list(None)
    )
    return R.success(rows)


@router.get("/metrics")
async def metrics(start: datetime, end: datetime):
    """返回指定区间内的运行事实与去重后的模型用量。

    Args:
        start: 项目本地时间起点。
        end: 不包含的时间终点。

    Returns:
        无提示词和工具参数的运行记录、引擎标签及价格。
    """
    if start.tzinfo or end.tzinfo or end <= start:
        return R.error(240409, "请使用有效的本地时间范围")
    db = get_mongodb()
    actor = scope.get()
    agent_query = workspace_filter("workspace_id")
    if actor and not actor.allows(READ):
        agent_query = {"_id": {"$in": []}}
    agents = {
        a["_id"]: a
        async for a in db.nanobot_agents.find(agent_query, {"name": 1, "model_config_id": 1})
    }
    models = {
        a["_id"]: a["model"] async for a in db.agent_models.find({}, {"model": 1})
    }
    rows = []
    query = {"created_at": {"$gte": start, "$lt": end}}
    fields = {
        key: 1
        for key in (
            "session_id",
            "agent_id",
            "workspace_id",
            "status",
            "queued_at",
            "started_at",
            "finished_at",
            "created_at",
            "task_id",
            "protocol_version",
            "source",
            "snapshot.model",
            "budget.used",
            "budget.billing_uncertain",
            "waiting_seconds",
            "queue_seconds",
            "resume_count",
            "error_message",
            "result.task_outcome",
            "result.result_version",
        )
    }
    runs_query = dict(query)
    restrictions = session_filter(require_read=True)
    if restrictions:
        runs_query["session_id"] = {"$in": await db.nanobot_sessions.distinct("_id", restrictions)}
    queue = await analysis_queue_status({k: v for k, v in runs_query.items() if k == "session_id"})
    async for row in db.nanobot_runs.find(runs_query, fields).sort("created_at", -1):
        result = row.pop("result", None) or {}
        row["task_outcome"] = result.get("task_outcome", "legacy" if not result.get("result_version") else None)
        row["result_version"] = result.get("result_version", 1)
        agent = agents.get(row["agent_id"], {})
        row["agent"] = agent.get("name", row["agent_id"])
        snapshot = row.pop("snapshot", {}) or {}
        row["model"] = snapshot.get("model") or models.get(agent.get("model_config_id"), "未知")
        row["model_inferred"] = not bool(snapshot.get("model"))
        origin = row.pop("source", {}) or {}
        row["source_verified"] = bool(origin.get("verified"))
        row["source"] = {
            "manual": "手动", "entity": "实体", "target": "情报目标", "action": "行动",
            "alert": "告警", "report": "报告写入",
        }.get(origin.get("kind"), "来源未核实") if row["source_verified"] else "来源未核实"
        row["mode"] = "formal" if row.get("task_id") else "transfer" if origin.get("kind") == "report" else "qa"
        row["error"] = (row.pop("error_message", "") or "").split(":")[0][:60]
        row["groups"] = []
        rows.append(row)
    native_query = query if not actor or actor.allows("operation:action:instance:read") else {"_id": {"$in": []}}
    async for row in db.entity_content_analysis_runs.find(
        native_query,
        {
            "action_id": 1,
            "model_config_id": 1,
            "created_at": 1,
            "started_at": 1,
            "queued_at": 1,
            "finished_at": 1,
            "status": 1,
            "error_message": 1,
        },
    ):
        row.update(
            agent="实体内容分析",
            agent_id="native:entity",
            workspace_id="行动节点",
            source="行动", mode="native", source_verified=True, model_inferred=True,
            model=models.get(row["model_config_id"], "未知"),
            groups=[],
        )
        row["error"] = (row.pop("error_message", "") or "").split(":")[0][:60]
        rows.append(row)
    rows.sort(key=lambda r: r["created_at"], reverse=True)
    for offset in range(0, len(rows), 500):
        batch = rows[offset : offset + 500]
        by_id = {r["_id"]: r for r in batch}
        sessions = [r["session_id"] for r in batch if r.get("session_id")]
        actions = await db.action_node_executions.distinct(
            "provider_session_id", {"provider_session_id": {"$in": sessions}}
        )
        for row in batch:
            if not row.get("source_verified") and row.get("session_id") in actions:
                row["source"] = "行动"
                row["source_verified"] = True
        ids = list(by_id)
        async for group in db.studio_calls.aggregate(
            rollup_query({"run": {"$in": ids}})
        ):
            by_id[group["_id"]["run"]]["groups"].append(group)
        async for saved in db.studio_totals.find({"_id": {"$in": ids}}):
            by_id[saved["_id"]]["groups"] = saved["groups"]
    completed = {"completed", "failed", "cancelled", "interrupted"}
    summary = {}
    for mode in ("qa", "formal", "native", "transfer"):
        group = [r for r in rows if r["mode"] == mode]
        terminal = [r for r in group if r["status"] in completed]
        eligible = [r for r in terminal if r.get("task_outcome") in {
            "succeeded", "incomplete", "partial", "failed", "needs_review"
        }]
        summary[mode] = {
            "runs": len(group), "terminal": len(terminal),
            "completed": sum(r["status"] == "completed" for r in terminal),
            "assessed": len(eligible), "succeeded": sum(r["task_outcome"] == "succeeded" for r in eligible),
            "needs_review": sum(r["task_outcome"] == "needs_review" for r in eligible),
            "unmetered": sum(bool(r.get("budget", {}).get("billing_uncertain")) for r in group),
        }
    published = await db.analysis_reports.count_documents({
        "status": "published", "published_at": {"$gte": start, "$lt": end}, **restrictions
    }) if actor and actor.allows(REPORT_READ, READ) else 0
    visible_models = {r["model"] for r in rows}
    if actor and actor.allows("operation:agent:pricing:update", "operation:agent:model-config-list:read"):
        visible_models.update(models.values())
    keys = [f"price:{key}" for key in visible_models] + [f"tags:{key}" for key in agents]
    settings_by_key = {item["_id"]: item async for item in db.studio_config.find({"_id": {"$in": keys}})}
    return R.success(
        {
            "summary": summary, "published": published, "queue": queue,
            "runs": rows,
            "config": settings_by_key,
            "agents": agents,
            "models": sorted(visible_models),
        }
    )
