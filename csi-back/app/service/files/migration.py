"""可重入文件迁移任务。使用单条租约与逐页提交的检查点。"""

import asyncio
from collections import Counter
from datetime import datetime, timedelta, timezone
from time import monotonic
from uuid import uuid4

from botocore.exceptions import ClientError
from elasticsearch import NotFoundError
from pymongo import ReturnDocument

from .catalog import (
    active_counts, address, ensure_indexes, mark_orphans, object_fields, observe, publish, same_object, stage, withdraw,
)
from .extract import source_layers
from .plans import RESTORABLE, Plan, signature
from .policy import ES_TYPES, MONGO_TYPES, RULE, Policy, digest
from .sources import FIELDS, current_layers, identity, read_records
from .storage import verify_object
from .telegram_links import confirmed_links

LEASE = timedelta(minutes=4)
VISIBLE_JOB = {"kind": "scan"}
TERMINAL = {"succeeded", "partial", "failed", "cancelled"}
BAD_ROW = (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError, AssertionError)


def job_view(doc: dict) -> dict:
    """返回有界进度和原因码，隐藏游标、对象键和底层请求信息。"""
    fields = (
        "status",
        "created_at",
        "updated_at",
        "counters",
        "generation",
        "error",
        "started_at",
        "finished_at",
        "heartbeat_at",
        "pages",
        "plan_id",
        "rule",
        "requested",
        "total_records",
        "total_kind",
    )
    plan = doc["plan"]
    return {
        "id": doc["_id"],
        "command": plan["command"],
        "scope": plan.get("scope") or plan.get("prefix"),
        "prefix": plan.get("prefix") or "",
        "tier": plan.get("tier") if plan["command"] == "verify" else None,
        "selection": "ids" if plan.get("ids") else "window" if plan.get("start") else "scope",
        "limit": plan["max_objects"],
        **{k: doc[k] for k in fields if k in doc},
    }


async def enqueue(db, plan: Plan, plan_id: str, operator: str, *, write: bool) -> dict:
    """生成独立任务编号，试算只在内存中持有运行信息。"""
    now = datetime.now(timezone.utc)
    doc = {
        "_id": uuid4().hex,
        "kind": "scan",
        "rule": RULE,
        "plan_id": plan_id,
        "plan": plan.model_dump(mode="json"),
        "status": "queued",
        "counters": {},
        "cursor": {},
        "pages": 0,
        "generation": 0,
        "created_at": now,
        "updated_at": now,
        "operator": operator,
    }
    if write:
        await ensure_indexes(db)
        await db.file_jobs.insert_one(doc.copy())
    return doc


async def control(db, run: str, action: str, operator: str) -> dict:
    """按状态和代次排队、暂停或取消，不直接在接口中运行扫描。"""
    doc = await db.file_jobs.find_one({"_id": run, **VISIBLE_JOB})
    if not doc:
        raise ValueError("任务不存在")
    now = datetime.now(timezone.utc)
    state = doc["status"]
    changes = {"updated_at": now, "operator": operator, "requested": ""}
    if action in ("pause", "cancel") and state in {"queued", "running", "paused"}:
        if state == "running" and doc["lease_until"].replace(tzinfo=timezone.utc) > now:
            changes["requested"] = action
        else:
            changes["status"] = "paused" if action == "pause" else "cancelled"
    elif action in ("resume", "retry") and state in RESTORABLE:
        if state == "partial" or doc.get("error") == "plan_changed":
            raise ValueError("本批次已结束，需重新盘点并绑定新计划")
        changes.update(status="queued", error="", finished_at=None)
    else:
        raise ValueError("当前状态不允许此操作")
    result = await db.file_jobs.find_one_and_update(
        {"_id": run, "generation": doc["generation"], "status": state},
        {
            "$set": changes,
            "$push": {"events": {"$each": [{"at": now, "by": operator, "action": action}], "$slice": -80}},
        },
        return_document=ReturnDocument.AFTER,
    )
    if not result:
        raise ValueError("任务状态已变化")
    return result


class Scanner:
    """单次迁移的依赖和执行预算，禁止从业务输入创建存储连接。"""

    def __init__(self, db, es, client, policy: Policy, *, write=False):
        """记录本次隔离连接、策略与写入模式。"""
        self.db, self.es, self.client, self.policy = db, es, client, policy
        self.write = write
        self.delay = 1 / policy.config.requests_per_second
        self.last_io = 0
        self.renew_at = 0

    async def throttle(self):
        """在访问原库或存储前让出执行时间，并持续复核运行租约。"""
        await asyncio.sleep(max(0, self.last_io + self.delay - monotonic()))
        self.last_io = monotonic()
        if self.write and self.last_io >= self.renew_at:
            await self.fence()

    async def fence(self, **changes):
        """租约不可跨代续期，失去租约时禁止继续发布或推进检查点。"""
        if not self.write:
            self.doc.update(changes)
            return
        now = datetime.now(timezone.utc)
        fresh = await self.db.file_jobs.find_one_and_update(
            {**self.guard, "lease_until": {"$gt": now}},
            {"$set": {**changes, "updated_at": now, "heartbeat_at": now, "lease_until": now + LEASE}},
            return_document=ReturnDocument.AFTER,
        )
        if not fresh:
            raise RuntimeError("扫描任务租约已失效")
        self.renew_at = monotonic() + 20
        self.doc = fresh

    async def issue(self, key, reason: str, *, record_id=None):
        """仅内部修复使用来源编号，报告只包含原因及位置摘要。"""
        if self.write:
            issue_id = "issue:" + digest([self.run, reason, key])
            await self.db.file_jobs.update_one(
                {"_id": issue_id},
                {
                    "$setOnInsert": {
                        "kind": "issue",
                        "parent_id": self.run,
                        "error": reason,
                        "status": "open",
                        "record_id": record_id,
                        "subject": digest(key)[:20],
                        "created_at": datetime.now(timezone.utc),
                    }
                },
                upsert=True,
            )

    async def read_page(self, cursor, limit):
        """只使用本分区的原生续扫令牌。最后一页与空页都能安全推进。"""
        p = self.plan
        scope = p.scope
        await self.throttle()
        if p.command == "inventory":
            options = {"ContinuationToken": cursor["token"]} if cursor else {}
            result = await self.client.list_objects_v2(
                Bucket=self.policy.bucket, Prefix=p.prefix, MaxKeys=limit, **options
            )
            entries = result.get("Contents", [])
            if "IsTruncated" not in result or result.get("KeyCount", len(entries)) != len(entries):
                raise ValueError("清单分页响应不完整")
            if len(entries) > limit or any(not o["Key"].startswith(p.prefix) for o in entries):
                raise ValueError("清单越出计划范围")
            keys = [o["Key"] for o in entries]
            if keys and (keys != sorted(set(keys)) or keys[0] <= cursor.get("last", "")):
                raise ValueError("清单未按原始键向前推进")
            if not result["IsTruncated"]:
                return entries, None
            token = result.get("NextContinuationToken")
            if not token or token == cursor.get("token") or not keys:
                raise ValueError("清单缺少有效续扫令牌")
            return entries, {"token": token, "last": keys[-1]}
        if p.command == "repair":
            query = p.repair_filter()
            if cursor:
                query["record_id"]["$gt"] = cursor["last"]
            affected = self.db.file_jobs.find(query, {"record_id": 1}).sort("record_id", 1)
            ids = []
            try:
                async for item in affected:
                    if not ids or ids[-1] != item["record_id"]:
                        ids.append(item["record_id"])
                    if len(ids) > limit:
                        break
            finally:
                await affected.close()
            following = {"last": ids[limit - 1]} if len(ids) > limit else None
            records = await read_records(self.db, self.es, scope, ids[:limit], throttle=self.throttle)
            return [(key, records.get(key)) for key in ids[:limit]], following
        if p.command == "references" and scope in ES_TYPES:
            if not cursor:
                pit = await self.es.open_point_in_time(
                    index=scope, keep_alive="5m", allow_partial_search_results=False
                )
                self.pit = pit["id"]
                await self.throttle()
            else:
                self.pit = cursor["pit"]
            result = await self.es.search(
                pit={"id": self.pit, "keep_alive": "5m"},
                size=limit + 1,
                source=FIELDS[scope],
                sort=["_shard_doc"],
                search_after=cursor.get("sort"),
                query=p.es_filter(),
                track_total_hits=not cursor,
                allow_partial_search_results=False,
            )
            self.pit = result.get("pit_id") or self.pit
            if result.get("timed_out") or result.get("_shards", {}).get("failed"):
                raise RuntimeError("分片读取不完整")
            total = result["hits"].get("total")
            if not cursor and isinstance(total, dict) and total.get("relation") == "eq":
                self.totals = {"total_records": total["value"], "total_kind": "snapshot"}
            entries = result["hits"]["hits"]
            after = entries[limit - 1]["sort"] if len(entries) > limit else None
            if after and after == cursor.get("sort"):
                raise ValueError("ES 排序游标未前进")
            return [(r["_id"], r["_source"]) for r in entries[:limit]], (
                {"pit": self.pit, "sort": after} if after is not None else None
            )
        query, projection = {}, None
        if p.command == "references":
            table = self.db[MONGO_TYPES[scope]]
            if not cursor:
                self.totals = {"total_records": await table.estimated_document_count(), "total_kind": "estimate"}
            projection = dict.fromkeys(FIELDS[scope], 1)
        elif p.command == "revert-catalog":
            table = self.db.file_jobs
            query = {"kind": "publish", "parent_id": p.parent}
        elif scope == "references":
            table = self.db.file_references
            if not cursor or "set_id" in cursor:
                # 同一组连续读取，每页只复核一次原文。旧版断点继续使用其原有顺序。
                if cursor:
                    query["$or"] = [
                        {"set_id": {"$gt": cursor["set_id"]}},
                        {"set_id": cursor["set_id"], "_id": {"$gt": cursor["last"]}},
                    ]
                page = table.find(query).sort([("set_id", 1), ("_id", 1)]).limit(limit + 1)
                rows = await page.to_list(limit + 1)
                following = None
                if len(rows) > limit:
                    following = {"last": rows[limit - 1]["_id"], "set_id": rows[limit - 1]["set_id"]}
                return rows[:limit], following
        else:
            table = self.db.files
            query = p.object_filter(self.policy)
        if "last" in cursor:
            if p.command == "references" and isinstance(cursor["last"], str):
                # MongoDB 的范围运算按 BSON 类型匹配，跨过字符串边界后还需读取 ObjectId。
                query["$or"] = [{"_id": {"$gt": cursor["last"]}}, {"_id": {"$type": "objectId"}}]
            else:
                query.setdefault("_id", {})["$gt"] = cursor["last"]
        rows = await table.find(query, projection).sort("_id", 1).limit(limit + 1).to_list(limit + 1)
        following = {"last": rows[limit - 1]["_id"]} if len(rows) > limit else None
        if p.command == "references":
            return [(identity(row["_id"]), row) for row in rows[:limit]], following
        return rows[:limit], following

    async def references(self, rows, counts):
        """先写不可见候选，按批复读当前来源后才用代次条件切换指针。"""
        layers_by_id, problems = {}, set()
        for key, row in rows:
            if row is None:
                counts["source_missing"] += 1
                await self.issue(key, "source_missing", record_id=key)
                continue
            try:
                layers_by_id[key] = source_layers(self.plan.scope, key, row, policy=self.policy)
            except BAD_ROW:
                counts["invalid_record"] += 1
                await self.issue(key, "invalid_record", record_id=key)
        keys = [layer.key for layers in layers_by_id.values() for layer in layers]
        previous = {h["_id"]: h async for h in self.db.file_sync_heads.find({"_id": {"$in": keys}})}
        candidates = {}
        for key, row in rows:
            if key not in layers_by_id:
                continue
            layers = layers_by_id[key]
            counts["with_media" if any(layer.entries for layer in layers) else "no_media"] += 1
            for layer in layers:
                if self.write and monotonic() >= self.renew_at:
                    await self.fence()
                if not layer.entries:
                    if not layer.supplied:
                        if layer.key in previous:
                            counts["field_absent"] += 1
                            problems.add(key)
                            await self.issue(layer.key, "field_absent", record_id=key)
                        continue
                    if layer.key not in previous and not layer.explicit_empty:
                        continue
                head, totals = await stage(
                    self.db,
                    self.policy,
                    layer,
                    self.run,
                    write=self.write,
                    record_id=key,
                    source_row=row if self.plan.scope in {"message", "user"} else None,
                    platform=row.get("name") if self.plan.scope == "platform" else row.get("platform"),
                )
                counts.update(totals)
                for name in totals:
                    if name.startswith("reason_"):
                        problems.add(key)
                        await self.issue(layer.key, name.removeprefix("reason_"), record_id=key)
                head["record_id"] = key
                candidates[layer.key] = head
        if not self.write or not candidates:
            return
        ids = list({item["record_id"] for item in candidates.values()})
        records = await read_records(self.db, self.es, self.plan.scope, ids, throttle=self.throttle)
        versions = {
            layer.key: layer.version
            for key, row in records.items()
            for layer in source_layers(self.plan.scope, key, row, extract=False)
        }
        if self.plan.scope == "edit":
            for kind in ("article", "forum"):
                owners = [h["owner_id"] for h in candidates.values() if h["owner_type"] == kind]
                parents = await read_records(self.db, self.es, kind, owners, throttle=self.throttle)
                for head in candidates.values():
                    if head["owner_type"] == kind and head["owner_id"] not in parents:
                        versions.pop(head["_id"], None)
        if self.plan.scope in ES_TYPES:
            await self.throttle()
            if await signature(self.plan, self.policy, self.db, self.es) != self.doc["plan_id"]:
                raise ValueError("索引身份已变化")
        await self.fence()
        for key, head in candidates.items():
            if monotonic() >= self.renew_at:
                await self.fence()
            if versions.get(key) != head["owner_version"]:
                counts["superseded"] += 1
                problems.add(head["record_id"])
                await self.issue(key, "source_changed", record_id=head["record_id"])
                continue
            result = await publish(self.db, head, previous.get(key))
            counts[result] += 1
            if result == "superseded":
                problems.add(head["record_id"])
                await self.issue(key, result, record_id=head["record_id"])
        if self.plan.command == "repair":
            resolved = set(layers_by_id) - problems
            if resolved:
                query = self.plan.repair_filter()
                query["record_id"] = {"$in": list(resolved)}
                await self.db.file_jobs.update_many(
                    query,
                    {
                        "$set": {
                            "status": "resolved",
                            "resolved_at": datetime.now(timezone.utc),
                            "resolved_by": self.run,
                        }
                    },
                )
                counts["resolved_records"] += len(resolved)

    async def reconcile(self, rows, counts):
        """双向核对当前组、受管实体和物理对象。候选孤立项不会触发删除。"""
        if self.plan.scope == "objects":
            files = {r["_id"]: r for r in rows}
            totals = await active_counts(self.db, files)
            if self.write:
                await self.fence()
                counts["flags_changed"] += await mark_orphans(self.db, files, totals, datetime.now(timezone.utc))
            for key, row in files.items():
                counts["bytes"] += row["size"]
                counts[row["status"]] += 1
                counts["links"] += totals.get(key, 0)
                if key not in totals:
                    counts["unassigned_candidate"] += 1
                    counts["unassigned_bytes"] += row["size"]
                    if self.doc.get("operator") != "periodic":
                        await self.issue(key, "unassigned_candidate")
            for field in ("sha256", "sha256_candidate"):
                hashes = {row.get(field) for row in rows if row.get(field)}
                if not hashes:
                    continue
                candidates = {field: {"$in": list(hashes)}, "policy_domain": "legacy", "current": True}
                if field == "sha256":
                    candidates.update(verification_status="verified", status="available")
                groups = self.db.files.aggregate(
                    [
                        {"$match": candidates},
                        {
                            "$group": {
                                "_id": {"hash": "$" + field, "size": "$size"},
                                "first": {"$min": "$_id"},
                                "count": {"$sum": 1},
                            }
                        },
                    ]
                )
                async for group in groups:
                    if group["count"] > 1 and group["first"] in files:
                        counts["duplicate_groups_" + field] += 1
                        counts["duplicate_objects_" + field] += group["count"]
                        counts["duplicate_bytes_" + field] += (group["count"] - 1) * group["_id"]["size"]
                        if self.doc.get("operator") != "periodic":
                            await self.issue(group["_id"], "duplicate_" + field)
            return
        heads = {
            r["_id"]: r
            async for r in self.db.file_sync_heads.find({"_id": {"$in": list({r["owner_key"] for r in rows})}})
        }
        active = [r for r in rows if heads.get(r["owner_key"], {}).get("set_id") == r["set_id"]]
        counts["inactive"] += len(rows) - len(active)
        files = {
            r["_id"]: r
            async for r in self.db.files.find(
                {"_id": {"$in": [row["file_id"] for row in active if row["file_id"]]}}
            )
        }
        valid = await current_layers(
            self.db, self.es, [heads[r["owner_key"]] for r in active], throttle=self.throttle
        )
        private = await confirmed_links(self.db, active, valid, files)
        for row in active:
            if row["owner_key"] not in valid:
                counts["source_hidden_or_changed"] += 1
                await self.issue(row["_id"], "source_hidden_or_changed")
            if row["archive_status"] != "archived":
                counts[row["archive_status"]] += 1
                continue
            doc = files.get(row["file_id"])
            if not doc:
                outcome = "missing" if row.get("error") == "confirmed_missing" else "unconfirmed"
            elif doc["policy_domain"] == "collected_private" and row["_id"] not in private:
                outcome = "version_mismatch"
            elif not doc["current"] or (
                # 个人文件的权威关联来自已确认的上传意图，没有历史 URL 定位。
                (doc["policy_domain"] != "manual" or valid.get(row["owner_key"], {}).get("file_id") != doc["_id"])
                if row["owner_type"] == "manual"
                else row.get("locator") != doc["locator"]
            ):
                outcome = "version_mismatch"
            elif row["source"].get("sha256") and doc.get("sha256") and row["source"]["sha256"] != doc["sha256"]:
                outcome = "digest_mismatch"
            else:
                outcome = doc["status"]
                if row.get("resolution", {}).get("mode") == "verified_parameters":
                    counts["corrected"] += 1
                    if doc.get("sha256") != row["resolution"]["sha256"] or doc["verification_status"] != "verified":
                        outcome = "digest_mismatch"
            counts["archive_" + outcome] += 1
            if outcome != "available":
                await self.issue(row["_id"], "archive_" + outcome)

    async def process(self, rows, counts):
        """处理一页。只有批次完成且异常已记录后才允许保存下一页游标。"""
        p = self.plan
        if p.command in ("references", "repair"):
            await self.references(rows, counts)
        elif p.command == "reconcile":
            await self.reconcile(rows, counts)
        elif p.command == "revert-catalog":
            eligible = [r["previous"] for r in rows if r.get("previous") and r["previous"].get("set_id")]
            valid = await current_layers(self.db, self.es, eligible, throttle=self.throttle)
            for receipt in rows:
                if self.write:
                    updated = await withdraw(self.db, receipt, self.run, restore=receipt["owner_key"] in valid)
                else:
                    updated = bool(
                        await self.db.file_sync_heads.find_one(
                            {
                                "_id": receipt["owner_key"],
                                "receipt": receipt["_id"],
                                "generation": receipt["generation"],
                            }
                        )
                    )
                counts["withdrawn" if updated else "preserved"] += 1
        elif p.command == "verify":
            for row in rows:
                binary = p.tier == "sha256"
                if row["status"] in ("quarantined", "corrupted", "deleted"):
                    counts["blocked"] += 1
                    continue
                if binary:
                    reserved = self.doc.get("reserved_bytes", 0) + row["size"]
                    if reserved > p.max_bytes:
                        counts["over_budget"] += 1
                        continue
                    await self.fence(reserved_bytes=reserved)
                    counts["bytes"] += row["size"]
                await self.throttle()
                outcome = await verify_object(
                    self.db,
                    self.client,
                    self.policy,
                    row,
                    self.run,
                    write=self.write,
                    binary=binary,
                    throttle=self.throttle,
                )
                counts[outcome] += 1
                if outcome not in ("verified", "metadata_checked"):
                    await self.issue(row["_id"], outcome)
        else:
            known = {}
            if self.doc.get("operator") == "periodic":
                keys = [address(self.policy, obj["Key"]) for obj in rows]
                async for doc in self.db.files.find({"current": True, "locator": {"$in": keys}, "status": "available"}):
                    known[doc["storage"]["key"]] = doc
            for obj in rows:
                if self.write and monotonic() >= self.renew_at:
                    await self.fence()
                if obj["Key"].endswith("/") and not obj["Size"]:
                    counts["directory"] += 1
                    continue
                try:
                    if obj["Key"] in known and same_object(known[obj["Key"]], obj) and not known[obj["Key"]].get("missing_runs"):
                        counts["unchanged"] += 1
                        counts["objects"] += 1
                        counts["bytes"] += obj["Size"]
                        counts["available"] += 1
                        continue
                    result = (
                        await observe(self.db, self.policy, obj, self.run)
                        if self.write
                        else object_fields(self.policy, obj)
                    )
                    counts["bytes"] += result["size"]
                    counts[result["status"]] += 1
                    counts["objects"] += 1
                    if result["error"]:
                        await self.issue(obj["Key"], result["error"])
                except ValueError:
                    counts["invalid_record"] += 1
                    await self.issue(obj["Key"], "invalid_record")

    async def execute(self, job: dict) -> dict:
        """领取任务，分区失去快照时从起点重算，限额耗尽不冒充全量完成。

        Args:
            job: 已登记的受控任务，试算使用内存任务。
        Returns:
            可对外交付的脱敏任务进度。
        """
        self.totals = {}
        self.plan, self.run, self.pit = Plan.model_validate(job["plan"]), job["_id"], None
        if self.write and self.policy.config.scan_mode != "apply":
            raise ValueError("未启用目录写入")
        now = datetime.now(timezone.utc)
        self.guard = {"_id": self.run, "kind": "scan", "status": "running", "generation": job["generation"] + 1}
        if self.write:
            self.doc = await self.db.file_jobs.find_one_and_update(
                {
                    "_id": self.run,
                    "kind": "scan",
                    "generation": job["generation"],
                    "plan_id": job["plan_id"],
                    "$or": [{"status": "queued"}, {"status": "running", "lease_until": {"$lte": now}}],
                },
                {
                    "$inc": {"generation": 1},
                    "$set": {
                        "status": "running",
                        "lease_until": now + LEASE,
                        "heartbeat_at": now,
                        "started_at": job.get("started_at", now),
                        "updated_at": now,
                    },
                },
                return_document=ReturnDocument.AFTER,
            )
            if not self.doc:
                raise ValueError("无法接管非排队任务或有效租约")
        else:
            self.doc = dict(job, status="running", started_at=now)
        end, restarted = monotonic() + self.plan.seconds, False
        try:
            if self.doc["plan_id"] != await signature(self.plan, self.policy, self.db, self.es):
                await self.fence(status="failed", error="plan_changed", finished_at=now)
                return job_view(self.doc)
            while True:
                command = self.doc.get("requested")
                if command or monotonic() >= end:
                    await self.fence(status="cancelled" if command == "cancel" else "paused", requested="")
                    break
                counts = Counter(self.doc["counters"])
                limit = min(self.plan.page_size, self.plan.max_objects - counts["scanned"])
                if self.plan.command == "verify":
                    # 核验含多次存储调用，缩短安全点间隔以便暂停和交还租约。
                    budget = int(max(1, (end - monotonic()) / (3 * self.delay)))
                    limit = min(limit, budget, 32)
                if limit <= 0:
                    await self.fence(
                        status="partial", error="object_limit", finished_at=datetime.now(timezone.utc)
                    )
                    break
                cursor = self.doc["cursor"]
                try:
                    rows, following = await self.read_page(cursor, limit)
                except (NotFoundError, ClientError) as exc:
                    expired = (isinstance(exc, NotFoundError) and "pit" in cursor) or (
                        isinstance(exc, ClientError)
                        and "token" in cursor
                        and exc.response.get("Error", {}).get("Code") in ("InvalidToken", "InvalidArgument")
                    )
                    if not expired or restarted:
                        raise
                    restarted = True
                    await self.fence(cursor={}, counters={"restarted": 1}, pages=0)
                    continue
                await self.process(rows, counts)
                counts["scanned"] += len(rows)
                finished = {}
                if following is None:
                    finished = {"status": "succeeded", "finished_at": datetime.now(timezone.utc)}
                    if self.plan.command == "verify" and counts.get("over_budget"):
                        finished.update(status="partial", error="over_budget")
                    if not self.totals and not self.doc.get("total_kind"):
                        self.totals = {"total_records": counts["scanned"], "total_kind": "observed"}
                await self.fence(
                    cursor=following or {},
                    counters=dict(counts),
                    pages=self.doc["pages"] + 1,
                    **self.totals,
                    **finished,
                )
                if finished:
                    break
        except Exception as exc:
            if not self.write:
                raise
            await self.fence(status="failed", error=type(exc).__name__, finished_at=datetime.now(timezone.utc))
        finally:
            if self.pit and self.doc["status"] != "paused":
                try:
                    await self.es.close_point_in_time(id=self.pit)
                except Exception:
                    # 快照有明确过期时间，清理失败不能撤销已提交的页面。
                    pass
        return job_view(self.doc)
