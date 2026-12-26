"""定期补偿、增量登记和双向对账，只有显式开启写入的维护进程可以运行。"""

import asyncio
from collections import Counter
from datetime import datetime, timedelta, timezone
from time import monotonic
from uuid import uuid4

from .catalog import active_counts, mark_orphans
from .migration import Scanner, control, enqueue
from .plans import Plan, signature
from .policy import ES_TYPES, MONGO_TYPES
from .recovery import recover
from .storage import verify_object
from .sources import current_layers
from .telegram_links import PREFIX, confirmed_links


async def scan(db, es, client, binding, plan):
    """按相同计划接续中断的周期任务，失败和未完成的扫描不得推进水位。

    Args:
        db: 目录及来源库。
        es: 只读实体客户端。
        client: 对象存储客户端。
        binding: 已验证的文件配置。
        plan: 已限定来源、前缀和预算的单次计划。
    """
    fingerprint = await signature(plan, binding, db, es)
    previous = await db.file_jobs.find_one(
        {"kind": "scan", "operator": "periodic", "plan_id": fingerprint},
        sort=[("created_at", -1)],
    )
    if previous and previous["status"] in {"paused", "failed"}:
        job = await control(db, previous["_id"], "resume", "periodic")
    elif previous and previous["status"] in {"running", "queued"}:
        job = previous
    else:
        job = await enqueue(db, plan, fingerprint, "periodic", write=True)
    result = await Scanner(db, es, client, binding, write=True).execute(job)
    if result["status"] != "succeeded" or result["counters"].get("invalid_record"):
        raise ValueError(f"文件巡检未完成，请核对批次 {job['_id']}")
    return result["counters"]


async def check_private(db, es, client, binding, *, write, limit=20000, seconds=3600, max_bytes=0):
    """按私有前缀核对目录和来源。只输出技术计数，不将无主对象暴露给通用浏览。

    Args:
        db: 文件目录和来源绑定。
        es: 只读消息索引。
        client: 已授权的内部对象连接。
        binding: 当前存储配置。
        write: 仅在显式开启时更新核验和维护汇总。
        limit: 单次检查的最大对象数。
        seconds: 本轮检查时长上限。
        max_bytes: 完整回读预算，为零时只核对对象头。
    """
    if (not binding.config.upload_bucket or not 1 <= limit <= 200000 or not 1 <= seconds <= 14400
            or not 0 <= max_bytes <= 1024 ** 3 or write and binding.config.scan_mode != "apply"):
        raise ValueError("私有文件核对范围、预算或存储配置无效")
    now, run = datetime.now(timezone.utc), uuid4().hex
    end = monotonic() + seconds
    totals = Counter(objects=0, links=0, unassigned=0, unregistered=0, bytes=0, verified_bytes=0)
    bucket = binding.config.upload_bucket
    where = {"policy_domain": "collected_private", "current": True, "storage.bucket": bucket,
             "storage.storage_id": binding.config.storage_id}

    async def throttle():
        """每次访问对象前检查速率和时限。"""
        await asyncio.sleep(1 / binding.config.requests_per_second)
        if monotonic() >= end:
            raise TimeoutError("本轮私有文件盘点已超时")

    token = {}
    while True:
        await throttle()
        listing = await client.list_objects_v2(Bucket=bucket, Prefix=PREFIX, MaxKeys=500, **token)
        keys = [o["Key"] for o in listing.get("Contents", [])]
        totals["listed"] += len(keys)
        if totals["listed"] > limit:
            raise ValueError("私有对象数量超过核对上限，请调整盘点范围")
        if keys:
            totals["unregistered"] += len(keys) - await db.files.count_documents({**where, "storage.key": {"$in": keys}})
        if not listing.get("IsTruncated"):
            break
        token = {"ContinuationToken": listing["NextContinuationToken"]}
    cursor = db.files.find(where).limit(limit + 1)
    while batch := await cursor.to_list(100):
        if totals["objects"] + len(batch) > limit:
            raise ValueError("私有目录超过核对上限")
        docs = {doc["_id"]: doc for doc in batch}
        refs = [r async for r in db.file_references.find({"file_id": {"$in": list(docs)}, "owner_type": "message"})]
        live = {h["set_id"] async for h in db.file_sync_heads.find({"_id": {"$in": [r["owner_key"] for r in refs]}})}
        active = [r for r in refs if r["set_id"] in live]
        valid = await confirmed_links(db, active, await current_layers(db, es, active), docs)
        linked = {r["file_id"] for r in active if r["_id"] in valid}
        totals.update(objects=len(batch), links=len(valid), unassigned=len(docs.keys() - linked))
        for doc in batch:
            totals["bytes"] += doc["size"]
            if doc["status"] in {"deleted", "quarantined", "corrupted"}:
                totals["blocked"] += 1
                continue
            binary = 0 < doc["size"] <= max_bytes - totals["verified_bytes"] and bool(doc.get("sha256"))
            if binary:
                totals["verified_bytes"] += doc["size"]
            await throttle()
            outcome = await verify_object(db, client, binding, doc, run, write=write, binary=binary, throttle=throttle)
            totals[outcome] += 1
    if write:
        await db.file_jobs.update_one({"_id": "private:telegram"}, {"$set": {
            "kind": "private_inventory", "updated_at": now, "counters": dict(totals),
        }}, upsert=True)
    return dict(totals)


async def periodic(db, es, client, binding, *, daily, bootstrap=None):
    """从最近完整扫描接续增量窗口，每天独立复查对象、非时间序列来源和引用。

    Args:
        db: 仅在文件目录集合写入。
        es: 单一索引身份校验和快照读取。
        client: 受管桶只读连接。
        binding: 当前配置，要求明确开启写入。
        daily: 每日盘点使用完整范围，增量只处理变化位置。
        bootstrap: 首次从隔离迁移切换到生产连接时明确指定更早的起点。
    """
    if binding.config.scan_mode != "apply":
        raise ValueError("未授权周期任务写入")
    now = datetime.now(timezone.utc)
    if bootstrap and (daily or not bootstrap.tzinfo or bootstrap >= now):
        raise ValueError("仅增量初始化允许指定带时区的历史起点")
    output = {}
    if daily:
        await db.files.update_many(
            {"policy_domain": {"$in": ["manual", "derived"]}, "is_orphan": {"$exists": False}},
            {"$set": {"is_orphan": False}},
        )
        options = {"max_objects": 20_000_000, "seconds": 14400, "page_size": min(binding.config.page_limit, 1000)}
        for prefix in binding.prefixes:
            plan = Plan(command="inventory", prefix=prefix, **options)
            output["inventory:" + prefix] = await scan(db, es, client, binding, plan)
        for scope in MONGO_TYPES:
            plan = Plan(command="references", scope=scope, **options)
            output[scope] = await scan(db, es, client, binding, plan)
        # 兼容未携带登记回执、且文件晚于业务记录到达的历史流程。
        for scope in ES_TYPES:
            gaps = db.file_references.find(
                {"owner_type": scope, "file_id": None, "archive_status": "archived", "error": "not_in_inventory"},
                {"owner_id": 1, "locator": 1, "set_id": 1, "owner_key": 1},
            )
            while batch := await gaps.to_list(500):
                known = set(await db.files.distinct("locator", {
                    "current": True, "status": "available", "locator": {"$in": [r["locator"] for r in batch]},
                }))
                live = {h["_id"]: h["set_id"] async for h in db.file_sync_heads.find({
                    "_id": {"$in": [r["owner_key"] for r in batch]},
                })}
                ids = {r["owner_id"] for r in batch if r["locator"] in known and live.get(r["owner_key"]) == r["set_id"]}
                if ids:
                    plan = Plan(command="references", scope=scope, ids=sorted(ids), **options)
                    await scan(db, es, client, binding, plan)
        for prefix in binding.prefixes:
            plan = Plan(command="reconcile", scope="objects", prefix=prefix, **options)
            output["objects:" + prefix] = await scan(db, es, client, binding, plan)
        plan = Plan(command="reconcile", scope="references", **options)
        output["references"] = await scan(db, es, client, binding, plan)
        if binding.config.telegram_media:
            output["private_media"] = await check_private(db, es, client, binding, write=True)
        return output

    output.update(await recover(db, es, client, binding, write=True, limit=500, seconds=90))
    # 每个来源按已成功批次固化水位。第一次使用最近的无过滤迁移起点，拒绝猜测空窗。
    for scope in ES_TYPES:
        base = {"kind": "scan", "plan.command": "references", "plan.scope": scope, "plan.ids": []}
        last = await db.file_jobs.find_one({
            **base, "status": "succeeded", "counters.invalid_record": {"$exists": False},
            "$or": [{"plan.start": None}, {"operator": "periodic"}],
        }, sort=[("created_at", -1)])
        if not last:
            raise ValueError(f"{scope} 尚无完整的文件迁移基线")
        baseline = last["started_at"].replace(tzinfo=timezone.utc)
        if bootstrap and not last["plan"].get("start"):
            if bootstrap > baseline:
                raise ValueError(f"{scope} 初始化起点不可晚于完整迁移起点")
            start = bootstrap
        else:
            if await signature(Plan.model_validate(last["plan"]), binding, db, es) != last["plan_id"]:
                raise ValueError(f"{scope} 的存储或索引身份变更，须重新核对基线")
            watermark = datetime.fromisoformat(last["plan"]["end"]) if last["plan"].get("end") else baseline
            start = watermark - timedelta(minutes=30)
        pending = await db.file_jobs.find_one({
            **base, "operator": "periodic", "created_at": {"$gt": last["created_at"]},
            "status": {"$in": ["running", "queued", "paused", "failed"]},
        }, sort=[("created_at", -1)])
        plan = Plan.model_validate(pending["plan"]) if pending else Plan(
            command="references", scope=scope, start=start, end=now,
            page_size=min(100, binding.config.page_limit), max_objects=20_000_000, seconds=480,
        )
        output[scope] = await scan(db, es, client, binding, plan)

    # 上线前的全量标记由每日核对负责。增量复查新对象及发布前后的两组引用。
    checkpoint = {"_id": "periodic:orphan", "kind": "checkpoint"}
    state = await db.file_jobs.find_one(checkpoint)
    since = (state["until"].replace(tzinfo=timezone.utc) if state else now) - timedelta(minutes=45)
    recent = db.file_jobs.find({"kind": "publish", "created_at": {"$gte": since}}, {"set_id": 1, "previous.set_id": 1})
    affected = set()
    while batch := await recent.to_list(200):
        groups = {r["set_id"] for r in batch} | {(r.get("previous") or {}).get("set_id") for r in batch}
        async for row in db.file_references.find({"set_id": {"$in": list(groups - {None})}}, {"file_id": 1}):
            if row["file_id"]:
                affected.add(row["file_id"])
    where = {"current": True, "policy_domain": "legacy", "storage.bucket": binding.bucket,
             "storage.storage_id": binding.config.storage_id}
    async for doc in db.files.find({**where, "created_at": {"$gte": since}}, {"_id": 1}):
        affected.add(doc["_id"])
    output["checked"] = len(affected)
    output["flags_changed"] = 0
    ids = list(affected)
    for offset in range(0, len(ids), 300):
        query = {**where, "_id": {"$in": ids[offset:offset + 300]}}
        files = {d["_id"]: d async for d in db.files.find(query) if d["storage"]["key"].startswith(binding.prefixes)}
        output["flags_changed"] += await mark_orphans(db, files, await active_counts(db, files), now)
    await db.file_jobs.update_one(checkpoint, {"$max": {"until": now}}, upsert=True)
    return output
