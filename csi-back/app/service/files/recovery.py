"""文件库补偿入口，只读业务来源和受管对象，绝不补写 ES 或修改已有对象。"""

import asyncio
from collections import Counter
from datetime import datetime, timedelta, timezone
from time import monotonic
from uuid import uuid4

from loguru import logger
from pymongo import ReturnDocument

from app.core.config import settings
from app.db import get_es, get_mongodb
from app.utils.cos import get_cos_client

from .catalog import SCHEMA, observe
from .policy import digest, policy, valid_key
from .sources import read_records
from .sync import PENDING, refresh, settle


async def before_save(scope, key, version):
    """在既有业务写入前记录补偿定位。文件库暂不可用时保持旧业务成功标准。

    Args:
        scope: 仅限后端自有来源。
        key: 业务主键或修订标识。
        version: 预期区分本次成功保存的版本，平台使用受管标志图键。
    """
    try:
        binding = policy()
        if not binding.config.write_sync or scope not in {"edit", "wiki", "wiki_revision", "platform"}:
            return None
        db = get_mongodb()
        if db is None or not await db.file_jobs.find_one({"_id": SCHEMA}, {"_id": 1}):
            return None
        now = datetime.now(timezone.utc)
        job = {
            "_id": "sync:" + uuid4().hex, "kind": "file_sync", "status": "prepared",
            "binding": digest([settings.COS_ENDPOINT.rstrip("/"), binding.bucket]),
            "scope": scope, "record_id": key, "version": version,
            "created_at": now, "updated_at": now, "checks": 0,
        }
        await db.file_jobs.insert_one(job)
        return job
    except Exception as exc:
        logger.warning("文件同步待办暂不可用，保留原业务写入并等待巡检，来源={} 类别={}", scope, type(exc).__name__)
        return None


async def confirm_source(db, es, binding, job, *, client=None, check=None):
    """仅在权威来源与保存版本一致时发布，未写入或已被新版本替代的待办不会清空旧层。

    Args:
        db: 目录数据库。
        es: 业务源只读连接。
        binding: 服务器的存储映射。
        job: 操作前持久化的定位。
        client: 补偿或新标志图可用的存储头核验客户端。
        check: 长任务租约及频率检查。
    """
    scope, key = job["scope"], job["record_id"]
    row = (await read_records(db, es, scope, [key])).get(key)
    state, totals = "superseded", {}
    if row and not row.get("is_deleted") and row.get("status") != "deleted":
        if scope == "platform":
            current = binding.resolve(row.get("logo"), bare=True)[1]
        else:
            current = row.get("version" if scope == "edit" else "revision")
        if job["version"] == current:
            state, totals = await refresh(
                db, es, binding, scope, key, job["_id"], row=row, check=check, client=client,
            )
    now = datetime.now(timezone.utc)
    update = {"status": state, "counters": totals, "updated_at": now}
    if state not in PENDING:
        update["finished_at"] = now
    await db.file_jobs.update_one(
        {"_id": job["_id"], "status": {"$in": list(PENDING)}},
        {"$set": update, "$inc": {"checks": 1}},
    )
    return state


async def after_save(*jobs):
    """保存成功后优先原位确认，超时或故障由持久任务恢复，绝不撤销成功的业务保存。"""
    for job in jobs:
        if not job:
            continue
        try:
            async with asyncio.timeout(3):
                if job["scope"] == "platform":
                    async with get_cos_client() as client:
                        await confirm_source(get_mongodb(), get_es(), policy(), job, client=client)
                else:
                    await confirm_source(get_mongodb(), get_es(), policy(), job)
        except Exception as exc:
            logger.warning("文件同步待补偿，来源={} 类别={}", job["scope"], type(exc).__name__)


async def recover(db, es, client, binding, *, write, limit, seconds, age=300, run=""):
    """按更新时间逐项复核过期回执，先处理入库和修订，再核对未完成上传。

    Args:
        db: 已初始化的文件库。
        es: 仅读取实际入库结果。
        client: 只允许 HEAD，不上传或删除。
        binding: 当前存储和速率配置。
        write: 试算时只统计待办，不领取租约。
        limit: 本轮最多处理的待办数。
        seconds: 本轮最长运行秒数。
        age: 只领取超过此空闲时间的待办。
        run: 可选，精确限制到一条回执。
    """
    if not 1 <= limit <= 10000 or not 1 <= seconds <= 86400 or not 60 <= age <= 604800:
        raise ValueError("补偿预算超出范围")
    now = datetime.now(timezone.utc)
    stop = monotonic() + seconds
    expected = digest([settings.COS_ENDPOINT.rstrip("/"), binding.bucket])
    counts = Counter()
    token = uuid4().hex
    interval = 1 / binding.config.requests_per_second

    async def guard():
        """补偿发布前检查租约和期限，避免旧执行者接管新一轮。"""
        await asyncio.sleep(interval)
        if monotonic() >= stop:
            raise TimeoutError
        result = await db.file_jobs.update_one(
            {"_id": job["_id"], "recovery_owner": token, "lease_until": {"$gt": datetime.now(timezone.utc)}},
            {"$set": {"lease_until": datetime.now(timezone.utc) + timedelta(minutes=2)}},
        )
        if not result.matched_count:
            raise RuntimeError("补偿租约失效")

    for kind in ("file_ingest", "file_sync", "file_intent"):
        query = {
            "kind": kind, "status": "pending" if kind == "file_intent" else {"$in": list(PENDING)},
            "updated_at": {"$lte": now - timedelta(seconds=age)},
            "$or": [{"lease_until": {"$exists": False}}, {"lease_until": {"$lte": now}}],
        }
        if run:
            query["_id"] = run
        if not write:
            counts[kind] = await db.file_jobs.count_documents(query, maxTimeMS=5000)
            continue
        while counts["checked"] < limit and monotonic() < stop:
            job = await db.file_jobs.find_one_and_update(
                query, {"$set": {"recovery_owner": token, "lease_until": datetime.now(timezone.utc) + timedelta(minutes=2)}},
                sort=[("updated_at", 1)], return_document=ReturnDocument.AFTER,
            )
            if not job:
                break
            counts["checked"] += 1
            try:
                await guard()
                if job["binding"] != expected:
                    state = "review"
                elif kind == "file_ingest":
                    state = (await settle(db, es, binding, job, check=guard, client=client))["status"]
                elif kind == "file_sync":
                    state = await confirm_source(db, es, binding, job, check=guard, client=client)
                else:
                    key = job["key"]
                    if not valid_key(key) or not key.startswith(binding.prefixes) or job["storage_alias"] != binding.config.storage_id:
                        raise ValueError("待核对对象超出范围")
                    head = await client.head_object(Bucket=binding.bucket, Key=key)
                    if head["ContentLength"] != job["size"] or not head.get("ETag"):
                        state = "review"
                    else:
                        doc = await observe(db, binding, {**head, "Key": key}, job["_id"])
                        # 已找到对象不代表上游完成投递，不代签业务回执。
                        state = "observed" if doc["status"] == "available" else "review"
            except Exception as exc:
                logger.warning("本次文件补偿尚未确认，类别={}", type(exc).__name__)
                state = "retry" if kind != "file_intent" else "pending"
            if state in (*PENDING, "pending") and job.get("recovery_checks", 0) >= 7:
                state = "review"
            update = {"updated_at": datetime.now(timezone.utc)}
            if state in ("observed", "review"):
                update["status"] = state
            await db.file_jobs.update_one(
                {"_id": job["_id"], "recovery_owner": token, "status": {"$in": [*PENDING, "pending"]}},
                {"$set": update, "$inc": {"recovery_checks": 1}},
            )
            await db.file_jobs.update_one(
                {"_id": job["_id"], "recovery_owner": token},
                {"$unset": {"recovery_owner": "", "lease_until": ""}},
            )
            counts[state] += 1
    return {"mode": "apply" if write else "dry_run", "recovery": dict(counts)}
