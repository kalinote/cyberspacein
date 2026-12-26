"""维护统计和可由现有告警系统周期采集的文件库指标。"""

from datetime import datetime, timedelta, timezone

from app.db.mongodb import get_mongodb
from app.schemas.alert.observation import AlertObservation, AlertObservationPage
from app.schemas.alert.source import AlertFieldDescriptor, AlertSourceDescriptor
from app.utils.id_lib import generate_id

from .migration import job_view
from .policy import FileSettings

SOURCE = "files.catalog"
OBSERVATIONS = {
    "missing": "确认缺失对象数",
    "blocked": "内容变化或损坏对象数",
    "missing_links": "已确认缺失的有效归档引用数",
    "stalled": "扫描租约逾期数",
    "failed": "未恢复的扫描失败数",
    "queued_seconds": "最早排队任务等待时长",
    "pending": "已准备但尚未确认的入库和修订数",
    "pending_seconds": "最早待确认回执的等待时长",
    "unresolved_intents": "上传意图超时未登记数",
    "conflicts": "近一小时文件登记冲突及归档失败数",
    "recovery_failed": "需要人工核对的补偿任务数",
}


async def measure(db, field, now):
    """按索引查询单项故障数量，不在告警周期扫描原始内容。"""
    if field in {"missing", "blocked"}:
        states = ["missing"] if field == "missing" else ["quarantined", "corrupted"]
        return await db.files.count_documents({"current": True, "status": {"$in": states}}, maxTimeMS=5000)
    if field == "missing_links":
        missing = db.file_references.aggregate([
            {"$match": {"archive_status": "archived", "file_id": None, "error": "confirmed_missing",
                        "owner_type": {"$in": ["article", "forum", "post"]}}},
            {"$lookup": {"from": "file_sync_heads", "localField": "owner_key", "foreignField": "_id", "as": "head"}},
            {"$unwind": "$head"},
            {"$match": {"$expr": {"$eq": ["$set_id", "$head.set_id"]}}},
            {"$count": "count"},
        ], maxTimeMS=5000)
        return next((item["count"] for item in await missing.to_list(1)), 0)
    pending = {"$or": [
        {"kind": {"$in": ["file_ingest", "file_sync"]}, "status": {"$in": ["prepared", "pending_reconcile", "retry"]}},
        {"kind": "telegram_media", "status": {"$in": ["pending", "verified"]}, "lease_until": {"$lt": now}},
    ]}
    if field == "pending":
        return await db.file_jobs.count_documents(pending, maxTimeMS=5000)
    if field == "recovery_failed":
        return await db.file_jobs.count_documents(
            {"kind": {"$in": ["file_ingest", "file_sync", "file_intent"]}, "status": "review"}, maxTimeMS=5000
        )
    if field == "unresolved_intents":
        return await db.file_jobs.count_documents(
            {"kind": "file_intent", "status": "pending", "updated_at": {"$lt": now - timedelta(minutes=15)}}, maxTimeMS=5000
        )
    if field == "conflicts":
        return await db.file_jobs.count_documents({
            "kind": {"$in": ["file_request", "file_manifest", "telegram_media"]}, "created_at": {"$gte": now - timedelta(hours=1)},
            "$or": [{"results.status": {"$in": ["conflict", "unconfirmed"]}}, {"status": "failed"}],
        }, maxTimeMS=5000)
    if field in {"queued_seconds", "pending_seconds"}:
        query = pending if field == "pending_seconds" else {"kind": "scan", "status": "queued"}
        first = await db.file_jobs.find_one(query, sort=[("created_at", 1)])
        if first:
            return max(0, int((now - first["created_at"].replace(tzinfo=timezone.utc)).total_seconds()))
        return 0
    query = {"kind": "scan", "status": "failed"}
    if field == "stalled":
        query.update(status="running", lease_until={"$lte": now})
    return await db.file_jobs.count_documents(query, maxTimeMS=5000)


async def summary(db):
    """维护人员可查看技术汇总和脱敏进度，不授予对私有文件的读取能力。"""
    groups = db.files.aggregate(
        [
            {"$match": {"current": True, "policy_domain": "legacy"}},
            {"$group": {"_id": {"status": "$status", "verification": "$verification_status"},
                        "objects": {"$sum": 1}, "bytes": {"$sum": "$size"}}},
        ],
        maxTimeMS=10000,
    )
    objects, checks = {}, {}
    async for item in groups:
        for totals, field in ((objects, "status"), (checks, "verification")):
            bucket = totals.setdefault(item["_id"].get(field) or "unknown", {"count": 0, "bytes": 0})
            bucket["count"] += item["objects"]
            bucket["bytes"] += item["bytes"]
    recent = db.file_jobs.find({"kind": "scan"}).sort("created_at", -1).limit(30)
    jobs = [job_view(row) async for row in recent]
    # 小样本、增量窗、修复和活动任务均不得挤掉最近一次完整分区的对账结论。
    completed = db.file_jobs.aggregate([
        {"$match": {"kind": "scan", "status": "succeeded",
                    "plan.command": {"$in": ["inventory", "references", "reconcile", "verify"]},
                    "plan.ids": [], "plan.start": None}},
        {"$sort": {"created_at": -1}},
        {"$group": {"_id": ["$plan.command", "$plan.scope", "$plan.prefix", "$plan.tier"],
                    "latest": {"$first": "$$ROOT"}}},
    ], maxTimeMS=5000)
    results = [job_view(item["latest"]) async for item in completed]
    results.sort(key=lambda row: (row["command"], row["scope"], row["prefix"]))
    now = datetime.now(timezone.utc)
    reads = db.file_jobs.find({"kind": "read_metric", "created_at": {"$gte": now - timedelta(days=2)}})
    recent_reads = [
        {key: row.get(key, 0) for key in ("scope", "mode", "pages", "positions", "managed", "linked",
                                           "previewable", "blocked", "updated_at")}
        async for row in reads.sort("updated_at", -1).limit(32)
    ]
    return {
        "at": now,
        "objects": objects,
        "private_media": (await db.file_jobs.find_one({"_id": "private:telegram"}) or {}).get("counters"),
        "jobs": jobs,
        "verification": checks,
        "completed_scopes": results,
        "recent_reads": recent_reads,
        "signals": {key: await measure(db, key, now) for key in OBSERVATIONS},
    }


class FileAlertSource:
    """按目录汇总，单个文件、身份或路径不进入通知。"""

    def describe(self) -> AlertSourceDescriptor:
        """将目录完整性和任务健康指标注册到现有规则编辑器。"""
        fields = [
            AlertFieldDescriptor(
                field_key=key,
                field_name=title,
                signal_key=key,
                value_type="number",
                unit="秒" if key.endswith("_seconds") else "个",
                default_interval_seconds=300,
                supported_operators=["eq", "ne", "gt", "gte", "lt", "lte"],
                supported_evaluation_modes=["interval"],
            )
            for key, title in OBSERVATIONS.items()
        ]
        return AlertSourceDescriptor(
            source_key=SOURCE,
            module_key="files",
            module_name="文件库",
            resource_type="file_catalog",
            resource_name="统一文件目录",
            fields=fields,
            supported_evaluation_modes=["interval"],
        )

    async def iter_observations(self, *, field_key, active_from, cursor, limit) -> AlertObservationPage:
        """仅启用后观测，未启用不产生虚假恢复。"""
        config = FileSettings()
        if cursor or not (config.catalog_read or config.scan_mode == "apply"):
            return AlertObservationPage(items=[])
        if field_key not in OBSERVATIONS:
            raise ValueError("未知文件告警字段")
        now = datetime.now(timezone.utc)
        value = await measure(get_mongodb(), field_key, now)
        event = f"{SOURCE}:{field_key}:{now.isoformat()}"
        return AlertObservationPage(
            items=[
                AlertObservation(
                    observation_id=generate_id(event),
                    source_key=SOURCE,
                    resource_type="file_catalog",
                    resource_id="catalog",
                    resource_name="文件库",
                    resource_url="/files?view=maintenance",
                    field_key=field_key,
                    signal_key=field_key,
                    value_type="number",
                    value=value,
                    observed_at=now,
                    ordering_key=now.isoformat(),
                    source_event_id=event,
                )
            ]
        )
