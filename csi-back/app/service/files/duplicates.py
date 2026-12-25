"""按同一受管域、候选摘要和实际长度核验重复组，只写校验依据，保留所有原件。"""

import asyncio
from collections import Counter
from datetime import datetime, timezone
import re
from time import monotonic
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError

from .policy import digest
from .storage import verify_object


async def verify_duplicates(db, client, policy, args):
    """整组校验重复候选，预算容纳不下的组保持原状。

    Args:
        db: 既有目录及任务表。
        client: 限定在已登记的受管库。
        policy: 精确存储绑定，排除私有上传和派生对象。
        args: 核验范围、对象数、字节和时间预算以及只读试算签名。
    """
    if not 2 <= args.max_objects <= 5000 or not 1 <= args.max_bytes <= 2**32 or not 1 <= args.seconds <= 3600:
        raise ValueError("重复核验要求 2 至 5000 个对象、最多 4 GiB 和 3600 秒")
    prefixes = [args.prefix] if args.prefix else policy.prefixes
    if args.prefix and args.prefix not in policy.prefixes:
        raise ValueError("重复核验只能使用已登记的完整目录")
    write = args.mode == "apply"
    started = datetime.now(timezone.utc)
    stop = monotonic() + args.seconds
    criteria = {
        "policy_domain": "legacy", "current": True, "status": "available",
        "storage.storage_id": policy.config.storage_id, "storage.bucket": policy.bucket,
        "sha256_candidate": {"$gt": ""},
        "$or": [{"storage.key": {"$regex": "^" + re.escape(p)}} for p in prefixes],
    }
    groups = db.files.aggregate([
        {"$match": criteria},
        {"$group": {"_id": {"sha": "$sha256_candidate", "size": "$size"}, "count": {"$sum": 1}}},
        {"$match": {"count": {"$gt": 1}}},
        {"$sort": {"_id.sha": 1, "_id.size": 1}},
        {"$limit": args.max_objects + 1},
    ], allowDiskUse=True, maxTimeMS=min(45000, args.seconds * 1000))
    counts = Counter()
    selected = []
    async for item in groups:
        group, count = item["_id"], item["count"]
        length = group["size"] * count
        if counts["objects"] + count > args.max_objects or counts["bytes"] + length > args.max_bytes:
            counts["over_budget"] += 1
            continue
        docs = await db.files.find({**criteria, "sha256_candidate": group["sha"], "size": group["size"]}).sort(
            "_id", 1
        ).limit(count + 1).to_list(count + 1)
        if len(docs) != count:
            raise ValueError("重复候选已变化，请重新试算")
        selected.append(docs)
        counts.update(groups=1, objects=count, bytes=length)
    plan = digest([
        "verify-duplicates:v1", policy.config.storage_id, policy.bucket, prefixes, args.max_objects,
        args.max_bytes, args.seconds, [[(x["_id"], x["sha256_candidate"], x["size"], x["storage"])
                                      for x in docs] for docs in selected],
    ])
    if write and plan != args.plan:
        raise ValueError("核验范围已变化，须先重新试算")

    async def wait():
        """所有请求和流式读取均受时间和速率预算约束。"""
        await asyncio.sleep(1 / policy.config.requests_per_second)
        if monotonic() >= stop:
            raise TimeoutError

    run = uuid4().hex
    state = "failed"
    if write:
        await db.file_jobs.insert_one({
            "_id": run, "kind": "duplicate_check", "plan_id": plan, "status": "running", "created_at": started,
            "updated_at": started, "max_bytes": args.max_bytes, "max_objects": args.max_objects,
        })
    try:
        for docs in selected:
            good = []
            for doc in docs:
                try:
                    await wait()
                    result = await verify_object(db, client, policy, doc, run, binary=True, write=write, throttle=wait)
                except (OSError, ValueError, ClientError, BotoCoreError):
                    result = "review"
                counts[result] += 1
                if result == "verified":
                    good.append(doc["_id"])
            if len(good) != len(docs):
                counts["unconfirmed_groups"] += 1
                continue
            counts["verified_groups"] += 1
            counts["duplicate_bytes"] += docs[0]["size"] * (len(docs) - 1)
            if write:
                await db.file_jobs.insert_one({
                    "_id": uuid4().hex, "parent_id": run, "kind": "verified_group", "status": "retained",
                    "file_ids": good, "created_at": datetime.now(timezone.utc), "bytes_each": docs[0]["size"],
                })
        state = "partial" if counts["unconfirmed_groups"] or counts["over_budget"] else "succeeded"
    finally:
        if write:
            await db.file_jobs.update_one({"_id": run}, {"$set": {
                "status": state, "counters": dict(counts), "updated_at": datetime.now(timezone.utc),
            }})
    return {"plan": plan, "id": run if write else None, "mode": args.mode, "status": state, "counters": dict(counts)}
