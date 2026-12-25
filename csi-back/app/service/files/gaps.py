"""双重核验存量受管链接，不能由缺失引用推断文件存在，也不回写业务正文。"""

import asyncio
from collections import Counter
from datetime import datetime, timezone
import re
from time import monotonic
from uuid import uuid4
from zlib import crc32

from botocore.exceptions import BotoCoreError, ClientError

from .catalog import address, association, observe
from .extract import source_layers
from .policy import digest
from .sources import read_records
from .storage import verify_object

# 只收敛旧图片脚本把尺寸参数拼进路径的情况，不枚举扩展名或使用近似匹配。
LEGACY_IMAGE = re.compile(
    r"^(content_resource/([a-f0-9]{64})\.(?:jpg|jpeg|png|gif|webp|bmp))(?:&[a-z]{1,3}=(?:[0-9]{1,6}|[a-z])){2,10}$"
)


async def check_exact(client, bucket, key, wait):
    """结合对象头和精确前缀确认负结果，拒绝将权限错误当成缺失。"""
    await wait()
    try:
        return await client.head_object(Bucket=bucket, Key=key)
    except ClientError as exc:
        if str(exc.response.get("Error", {}).get("Code")) not in {"404", "NotFound", "NoSuchKey"}:
            raise
    await wait()
    page = await client.list_objects_v2(Bucket=bucket, Prefix=key, MaxKeys=1)
    if "IsTruncated" not in page or (not page.get("Contents") and page["IsTruncated"]):
        raise ValueError("存储清单无法核验")
    if any(entry["Key"] == key for entry in page.get("Contents", [])):
        raise ValueError("存储头与清单不一致")
    return None


async def check_gaps(db, es, client, binding, args):
    """按固定的引用和实际业务快照复查未命中位置，所有修改仅限目录。

    Args:
        db: 已初始化的目录。
        es: 权威来源的只读连接。
        client: 受管对象客户端，只允许 LIST、HEAD 和有预算的 GET。
        binding: 当前仓库的存储标识和前缀。
        args: 来源、最大位置数、验证字节预算、模式和只读试算指纹。
    """
    if args.scope not in {"article", "forum", "post"} or not 1 <= args.max_objects <= 5000:
        raise ValueError("复核仅支持指定普通实体来源，单轮最多 5000 个位置")
    if not 0 <= args.max_bytes <= 2**32 or not 1 <= args.seconds <= 86400:
        raise ValueError("复核预算无效")
    write = args.mode == "apply"
    now = datetime.now(timezone.utc)
    stop = monotonic() + args.seconds
    criteria = {
        "owner_type": args.scope, "file_id": None, "archive_status": "archived", "error": "not_in_inventory",
    }
    if args.ids:
        criteria["owner_id"] = {"$in": args.ids}
    refs = await db.file_references.find(criteria).sort("_id", 1).limit(args.max_objects).to_list(args.max_objects)
    signature = digest([
        "check-gaps:v1", binding.config.storage_id, binding.bucket, args.scope, args.max_objects,
        args.max_bytes, args.seconds, [[r["_id"], r["owner_version"], r["locator"]] for r in refs],
    ])
    if write and args.plan != signature:
        raise ValueError("复核范围已变化，请先重新试算")
    run = uuid4().hex
    counts = Counter(positions=len(refs))
    if write:
        await db.file_jobs.insert_one({
            "_id": run, "kind": "gap_check", "scope": args.scope, "plan_id": signature, "status": "running",
            "created_at": now, "updated_at": now, "max_bytes": args.max_bytes,
        })

    async def wait():
        """限速并按时间预算停止，绝不扩大到其他对象。"""
        await asyncio.sleep(1 / binding.config.requests_per_second)
        if monotonic() >= stop:
            raise TimeoutError

    owners = list({r["owner_id"] for r in refs})
    requested = {(r["owner_key"], r["owner_version"], r["slot"], r["field"]) for r in refs}
    snapshots = {}
    cache = {}
    state = "failed"
    try:
        for start in range(0, len(owners), 32):
            records = await read_records(db, es, args.scope, owners[start : start + 32], throttle=wait)
            for key, row in records.items():
                if row.get("deleted") or row.get("status") == "deleted":
                    continue
                for layer in source_layers(args.scope, key, row, policy=binding):
                    for item in layer.entries:
                        position = (layer.key, layer.version, item["slot"], item["field"])
                        if item["key"] and position in requested:
                            snapshots[position] = item
        for ref in refs:
            if monotonic() >= stop:
                break
            entry = snapshots.get((ref["owner_key"], ref["owner_version"], ref["slot"], ref["field"]))
            if (
                not entry or address(binding, entry["key"]) != ref["locator"]
                or entry["source"]["fingerprint"] != ref["source"]["fingerprint"]
                or not await db.file_sync_heads.find_one({"_id": ref["owner_key"], "set_id": ref["set_id"]})
            ):
                counts["inactive"] += 1
                continue
            if entry["version_id"]:
                # 当前 HEAD 及 LIST 不能证明指定的历史版本已不存在。
                counts["review"] += 1
                continue
            key = entry["key"]
            if key not in cache:
                try:
                    head = await check_exact(client, binding.bucket, key, wait)
                    if head:
                        doc = await observe(db, binding, {**head, "Key": key}, run) if write else None
                        cache[key] = ("present", doc)
                    else:
                        cache[key] = ("absent", None)
                        match = LEGACY_IMAGE.fullmatch(key)
                        if match and match[1].startswith(binding.prefixes):
                            candidate = await db.files.find_one({
                                "locator": address(binding, match[1]), "current": True, "status": "available",
                                "policy_domain": "legacy", "sha256_candidate": match[2],
                            })
                            if candidate and candidate["size"] + counts["bytes"] <= args.max_bytes:
                                counts["bytes"] += candidate["size"]
                                await wait()
                                result = await verify_object(
                                    db, client, binding, candidate, run, binary=True, write=write, throttle=wait,
                                )
                                if result == "verified":
                                    cache[key] = ("verified_parameters", candidate)
                                else:
                                    cache[key] = ("review", None)
                            elif candidate:
                                cache[key] = ("over_budget", None)
                except (ValueError, ClientError, BotoCoreError, OSError):
                    cache[key] = ("review", None)
            outcome, doc = cache[key]
            counts[outcome] += 1
            if not write or outcome in {"review", "over_budget"}:
                continue
            changes = {"gap_checked_at": now, "updated_at": now}
            if outcome in {"absent", "verified_parameters"}:
                evidence = digest([outcome, doc and doc["_id"], doc and doc["sha256_candidate"]])
                changes["gap_evidence"] = evidence
                prior = ref.get("gap_runs", []) if ref.get("gap_evidence") == evidence else []
                runs = list(dict.fromkeys([*prior, run]))[-2:]
                changes["gap_runs"] = runs
                if len(runs) < 2:
                    doc = None
                    counts["awaiting_second"] += 1
                elif outcome == "absent":
                    changes["error"] = "confirmed_missing"
            if doc:
                current = await db.files.find_one({"_id": doc["_id"], "current": True, "status": "available"})
                file_id, error = association(entry, current)
                if not file_id or error:
                    counts["review"] += 1
                    continue
                if outcome == "verified_parameters":
                    if current["verification_status"] != "verified" or current.get("sha256") != current["sha256_candidate"]:
                        counts["review"] += 1
                        continue
                    changes["resolution"] = {
                        "mode": outcome, "prior_locator": ref["locator"], "sha256": current["sha256"],
                        "match": [key.count("/") + 1, crc32(key.encode())], "run": run,
                    }
                changes.update(file_id=file_id, locator=current["locator"], error="")
            saved = await db.file_references.update_one(
                {"_id": ref["_id"], "file_id": None, "locator": ref["locator"], "set_id": ref["set_id"],
                 "gap_runs": ref.get("gap_runs", {"$exists": False})},
                {"$set": changes},
            )
            if saved.matched_count and doc:
                counts["linked"] += 1
            if saved.matched_count and changes.get("error") == "confirmed_missing":
                counts["missing"] += 1
        state = "partial" if monotonic() >= stop or counts["review"] or counts["over_budget"] else "succeeded"
    finally:
        if write:
            await db.file_jobs.update_one({"_id": run}, {"$set": {
                "status": state, "counters": dict(counts), "updated_at": datetime.now(timezone.utc),
            }})
    return {"id": run if write else None, "plan": signature, "scope": args.scope, "mode": args.mode,
            "status": state, "unique": len(cache), "counters": dict(counts)}
