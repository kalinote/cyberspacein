"""专用 SDK 补采协议。任务、单次私有写入和回执均独立于消息入库游标。"""

from datetime import datetime, timedelta, timezone
from hashlib import md5, sha256
import re
from tempfile import SpooledTemporaryFile
from typing import Literal
from uuid import uuid4

from botocore.exceptions import ClientError
from pydantic import Field
from pymongo import ReturnDocument

from app.core.exceptions import BadRequestException, ForbiddenException
from app.db import get_es, get_mongodb
from app.schemas.action.sdk import SDKAccountRequest
from app.service.action.account.credentials import collector_credentials
from app.service.action.account.runtime import check_run
from app.utils.cos import get_cos_client

from .catalog import file_type, observe, same_object
from .extract import source_layers
from .ingest import Ingest, authorize
from .policy import digest, policy
from .protocol import Hash, Key, Payload
from .sources import current_layers, read_records
from .storage import object_args, private_write_options, put_private, streamed_digest
from .sync import refresh
from .telegram_links import PREFIX, avatar_records, confirmed_links, media_key, source_binding

MIB = 1024 * 1024
REASONS = {
    "protected": "restricted", "permission": "restricted", "temporary": "restricted",
    "removed": "expired", "changed": "skipped", "oversize": "skipped", "integrity": "failed",
    "network": "failed", "reference": "failed", "storage": "failed",
    "budget": "metadata_only", "interrupted": "metadata_only",
}


class Ticket(Payload):
    """冻结位置的本轮随机任务句柄。"""

    handle: str = Field(pattern="^[0-9a-f]{32}$")


class Resolve(Ticket):
    """下载前领取，下载后用实际字节和摘要申请一次写入。"""

    size: int | None = Field(default=None, ge=1, le=64 * MIB)
    sha256: Hash | None = None


class Failure(Ticket):
    """外部响应只能上报固定分类。"""

    reason: Literal["protected", "temporary", "permission", "removed", "changed", "oversize", "network",
                    "reference", "integrity", "storage", "budget", "interrupted"]


class RequestReceipt(Payload):
    """只查本次尝试的请求回执。"""

    request_id: Key


class MediaIngest(Ingest):
    """冻结账号、会话、文件位置与上传预算，不接受站点提供归属或对象地址。"""

    @classmethod
    async def open(cls, context, run):
        """每个请求及关键提交点都重验来源身份、凭据代次和消息租约。

        Args:
            context: 已由组件路由鉴权的运行身份。
            run: 已检查文件操作权限和行动快照的运行记录。
        """
        db, storage = get_mongodb(), policy()
        access = run.file_access
        denied = ForbiddenException("媒体补采的会话、账号或文件授权已失效")
        if (access.get("producer") != "telegram" or "sdk:files:telegram" not in context.scopes
                or not storage.config.catalog_read or not storage.config.upload_bucket
                or access["private_binding"] != digest([access["binding"], storage.config.upload_bucket])):
            raise denied

        async def verify():
            """复查账号版本、当前租约和已绑定的真实会话。"""
            account, target, cfg = await check_run(context, SDKAccountRequest(site="telegram", attempt=run.attempt))
            if (cfg["telegram_mode"] != "media_backfill" or not cfg["media_enabled"]
                    or access.get("config_digest") != digest({k: v for k, v in cfg.items() if not k.startswith("_")})
                    or cfg["media_dry_run"] != ("register" not in access["operations"])
                    or not cfg["media_dry_run"] and not storage.config.telegram_media
                    or account.status != "ACTIVE" or account.session_integrity_error
                    or (await collector_credentials(account, "telegram")).versions != cfg.get("_credential_versions")):
                raise denied
            lease = await db.message_accounts.find_one({
                "_id": target.account_id, "run": run.id, "attempt": run.attempt, "verified": True,
                "lease_until": {"$gt": datetime.now(timezone.utc)},
            })
            source = lease and await db.message_sources.find_one({
                "_id": "telegram:" + cfg["conversation_id"], "account_id": target.account_id, "user_id": lease["user_id"],
            })
            if not source:
                raise denied
            return cfg, source_binding(source)

        cfg, scope = await verify()

        async def check():
            """确认当前来源仍与本次操作一致。"""
            if await verify() != (cfg, scope):
                raise denied

        instance = cls(db, get_es(), storage, run, check)
        instance.cfg, instance.scope = cfg, scope
        instance.batch = "telegram-batch:" + digest(instance.identity)
        return instance

    async def select(self):
        """按明确 ID 或半开时间窗选择一页来源，时间窗到尾后重新检查迟到的旧消息。"""
        cfg = self.cfg
        cid = cfg["conversation_id"]
        checkpoint, end = None, None
        if cfg.get("media_user_ids"):
            return await avatar_records(self.db, cid, self.scope, cfg["media_user_ids"]), None, None
        if cfg["media_avatar"] or cfg["media_ids"]:
            keys = ([f"telegram:conversation:{cid}"] if cfg["media_avatar"]
                    else [f"telegram:{cid}:{mid}" for mid in cfg["media_ids"]])
            ids = [md5(f"message:{key}".encode()).hexdigest() for key in keys]
        else:
            checkpoint = "telegram-window:" + digest([self.scope, cfg["start_time"], cfg["end_time"],
                                                       cfg["media_types"], cfg["media_retry"], cfg["media_reasons"]])
            previous = await self.db.file_jobs.find_one({"_id": checkpoint})
            query = {"bool": {"filter": [
                {"term": {"conversation_id": cid}}, {"term": {"spider_name": "telegram"}},
                {"term": {"record_type": "message"}},
                {"range": {"publish_at": {"gte": cfg["start_time"] * 1000, "lt": cfg["end_time"] * 1000}}},
                {"nested": {"path": "media_resources", "query": {"terms": {"media_resources.type": cfg["media_types"]}}}},
            ]}}
            result = await self.es.search(index="message", query=query, size=100, source=False,
                                          sort=["publish_at", "sequence", "source_id"],
                                          search_after=(previous or {}).get("after"), allow_partial_search_results=False)
            hits = result["hits"]["hits"]
            ids = [hit["_id"] for hit in hits]
            end = hits[-1]["sort"] if len(hits) == 100 else None
        records = await read_records(self.db, self.es, "message", ids)
        return records, checkpoint, end

    async def candidates(self):
        """只选当前组，按本次运行固化一次名单。未开始的位置不领取租约。"""
        existing = await self.db.file_jobs.find_one({"_id": self.batch})
        if existing:
            return existing["result"]
        records, checkpoint, end = await self.select()
        now, cfg = datetime.now(timezone.utc), self.cfg
        positions, offered = [], {}
        counts = {"examined": len(records), "archived": 0, "ineligible": 0, "stale": 0}
        kind = "user" if cfg.get("media_user_ids") else "message"
        if kind == "user":
            counts["ineligible"] = len(cfg["media_user_ids"]) - len(records)
        for owner, row in records.items():
            if kind == "message" and (row.get("conversation_id") != cfg["conversation_id"] or row.get("deleted")
                    or row.get("status") == "deleted" or row.get("spider_name") != "telegram"
                    or (row.get("record_type") == "conversation") != cfg["media_avatar"]):
                continue
            if cfg["media_ids"] and row.get("message_id") not in cfg["media_ids"]:
                continue
            if "start_time" in cfg:
                stamp = datetime.fromisoformat(row["publish_at"].replace("Z", "+00:00")).timestamp()
                if not cfg["start_time"] <= stamp < cfg["end_time"]:
                    continue
            layer, = source_layers(kind, owner, row, policy=self.binding)
            if not layer.entries:
                continue
            head = await self.db.file_sync_heads.find_one({"_id": layer.key})
            group = digest([layer.set_id, self.binding.config.storage_id, self.binding.bucket])
            if (head or {}).get("set_id") != group or await self.db.file_references.count_documents(
                {"set_id": group}, limit=len(layer.entries) + 1
            ) != len(layer.entries):
                if cfg["media_dry_run"]:
                    counts["stale"] += 1
                    continue
                await refresh(self.db, self.es, self.binding, kind, owner, self.batch, row=row, check=self.check)
                if not await self.db.file_sync_heads.find_one({"_id": layer.key, "set_id": group}):
                    counts["stale"] += 1
                    continue
            async for ref in self.db.file_references.find({"set_id": group}).sort("position", 1):
                source = ref["source"]
                if source["type"] not in cfg["media_types"] or not source["media_id"]:
                    continue
                task = media_key(ref, row, self.scope)
                if not task:
                    counts["stale"] += 1
                    continue
                job = await self.db.file_jobs.find_one({"_id": task})
                if ref.get("file_id"):
                    doc = await self.db.files.find_one({"_id": ref["file_id"], "current": True})
                    if not doc or doc["status"] != "available" or doc["verification_status"] != "verified":
                        counts["ineligible"] += 1
                        continue
                    if await confirmed_links(self.db, [ref], {layer.key: row}, {doc["_id"]: doc}):
                        counts["archived"] += 1
                        continue
                    if ref.get("resolution", {}).get("mode") != "telegram":
                        counts["ineligible"] += 1
                        continue
                if job and job["status"] in ("skipped", "expired", "restricted", "failed"):
                    retry = job.get("retry_at")
                    if not (cfg["media_retry"] and retry and retry.replace(tzinfo=timezone.utc) <= now
                            and (not cfg["media_reasons"] or job["reason"] in cfg["media_reasons"])):
                        counts["ineligible"] += 1
                        continue
                if len(positions) >= cfg["media_limit"]:
                    break
                handle = uuid4().hex
                offered[handle] = {
                    "task": task, "ref_id": ref["_id"], "parent_id": group, "owner_key": layer.key,
                    "owner_version": layer.version, "fingerprint": source["fingerprint"], "binding": self.scope,
                }
                if kind == "user":
                    offered[handle]["avatar_cid"] = cfg["conversation_id"]
                positions.append({"handle": handle, "message_id": row.get("message_id"), "role": ref["role"],
                                  **({"user_id": row["user_id"]} if kind == "user" else {}),
                                  "type": source["type"], "media_id": source["media_id"], "size": source["size"]})
            if len(positions) >= cfg["media_limit"]:
                break
        result = {"status": "selected", "positions": positions, **counts}
        if not cfg["media_dry_run"]:
            await self.check()
            if checkpoint and not positions:
                await self.db.file_jobs.update_one({"_id": checkpoint}, {"$set": {
                    "kind": "telegram_window", "after": end, "updated_at": now,
                }}, upsert=True)
            batch = await self.db.file_jobs.find_one_and_update({"_id": self.batch}, {"$setOnInsert": {
                **self.identity, "kind": "telegram_batch", "created_at": now, "result": result, "offers": offered,
                "purge_at": now + timedelta(days=7), "bytes": 0,
            }}, upsert=True, return_document=ReturnDocument.AFTER)
            return batch["result"]
        return result

    async def current(self, offer):
        """实时读取原消息和生效位置，任何来源或业务版本漂移均禁止登记。"""
        ref = await self.db.file_references.find_one({
            "_id": offer["ref_id"], "owner_key": offer["owner_key"], "set_id": offer["parent_id"],
            "owner_version": offer["owner_version"], "source.fingerprint": offer["fingerprint"],
        })
        if not ref or offer["binding"] != self.scope or not await self.db.file_sync_heads.find_one({
            "_id": offer["owner_key"], "set_id": offer["parent_id"], "owner_version": offer["owner_version"],
        }):
            raise ForbiddenException("文件引用组已切换")
        row = (await current_layers(self.db, self.es, [ref])).get(ref["owner_key"])
        if row and ref["owner_type"] == "user":
            cid = self.cfg["conversation_id"]
            if (offer.get("avatar_cid") != cid or row.get("user_id") not in self.cfg.get("media_user_ids", [])
                    or ref["owner_id"] not in await avatar_records(self.db, cid, self.scope, [row["user_id"]])):
                raise ForbiddenException("用户头像来源不可见")
        if (not row or ref["owner_type"] != "user" and row.get("conversation_id") != self.cfg["conversation_id"]
                or media_key(ref, row, self.scope) != offer["task"]):
            raise ForbiddenException("原始媒体位置已变化")
        return ref

    async def offered(self, handle):
        """只接受当前运行名单中的随机编号，禁止跨尝试共享任务句柄。"""
        batch = await self.db.file_jobs.find_one({"_id": self.batch, **self.identity})
        offer = (batch or {}).get("offers", {}).get(handle)
        if not offer:
            raise ForbiddenException("未知的媒体位置")
        return offer

    async def finish(self, job, doc):
        """先保存可恢复的验证回执，再按位置条件关联，最后发布可读状态。

        Args:
            job: 已取得当前租约和写入意图的文件任务。
            doc: 已由服务端完整回读验证的同一对象。
        """
        await self.check()
        ref = await self.current(job)
        now = datetime.now(timezone.utc)
        guard = {"_id": job["_id"], "handle": job["handle"], **self.identity}
        result = await self.db.file_jobs.update_one(
            {**guard, "status": {"$in": ["pending", "verified"]}},
            {"$set": {"status": "verified", "file_id": doc["_id"], "locator": doc["locator"],
                      "sha256": doc["sha256"], "size": doc["size"], "updated_at": now}},
        )
        if not result.matched_count:
            raise ForbiddenException("文件任务租约已切换")
        await self.check()
        await self.current(job)
        updated = await self.db.file_references.update_one({
            "_id": ref["_id"], "set_id": job["parent_id"], "owner_version": job["owner_version"],
            "source.fingerprint": job["fingerprint"], "file_id": ref["file_id"], "media_task": job["_id"],
        }, {"$set": {"locator": doc["locator"], "file_id": doc["_id"], "archive_status": "archived",
                     "resolution": {"mode": "telegram", "task": job["_id"]}, "error": "", "updated_at": now}})
        if not updated.matched_count:
            raise ForbiddenException("媒体来源已更新")
        await self.current(job)
        done = await self.db.file_jobs.update_one(
            {**guard, "status": "verified", "file_id": doc["_id"]},
            {"$set": {"status": "archived", "updated_at": now}, "$unset": {"lease_until": "", "retry_at": ""}},
        )
        if not done.matched_count:
            raise ForbiddenException("媒体回执已失效")
        return {"status": "archived", "size": doc["size"]}

    async def confirm(self, job):
        """恢复写后未确认的任务，完整回读同一对象。缺失时不回填任何业务字段。"""
        if not job.get("key") or job.get("phase") not in {"writing", "uploaded", "confirmed"}:
            return None
        args = {"Bucket": self.binding.config.upload_bucket, "Key": job["key"]}
        try:
            head = await self.client.head_object(**args)
        except ClientError as exc:
            if str(exc.response.get("Error", {}).get("Code")) in {"404", "NotFound", "NoSuchKey"}:
                return None
            raise
        await self.current(job)
        file = await observe(self.db, self.binding, {**head, "Key": job["key"]}, job["_id"], collected=True)
        if file["status"] != "available" or file["policy_domain"] != "collected_private":
            return await self.fail(job, "integrity")
        actual, mime, meta = "", "", {}
        if head["ContentLength"] == job["size"] and head.get("ETag"):
            actual, mime, meta = await streamed_digest(
                self.client, args, head, raw_if_match=self.binding.config.raw_if_match,
            )
        if not actual or actual != job["sha256"] or file.get("sha256") not in (None, actual):
            await self.db.files.update_one({"_id": file["_id"]}, {"$set": {
                "status": "quarantined", "error": "digest_mismatch", "verification_status": "mismatch",
            }})
            return await self.fail(job, "integrity")
        now = datetime.now(timezone.utc)
        mime = mime or "application/octet-stream"
        doc = await self.db.files.find_one_and_update(
            {"_id": file["_id"], "current": True, "status": "available", "observed_at": file["observed_at"]},
            {"$set": {"verification_status": "verified", "sha256": actual, "verified_at": now, "updated_at": now,
                      "detected_mime": mime, "metadata": meta, "file_type": file_type(mime, "")}},
            return_document=ReturnDocument.AFTER,
        )
        if not doc:
            raise ValueError("文件核验期间对象已更新")
        return await self.finish(job, doc)

    async def claim(self, offer, handle, ref):
        """账号互斥已生效，接管同一来源上次退出留下的任务，保留原对象核验依据。"""
        now = datetime.now(timezone.utc)
        previous = await self.db.file_jobs.find_one({"_id": offer["task"]})
        if previous and previous["status"] == "archived" and previous["parent_id"] == ref["set_id"]:
            doc = await self.db.files.find_one({
                "_id": previous["file_id"], "current": True, "status": "available",
                "verification_status": "verified", "sha256": previous["sha256"],
            })
            if doc and ref["file_id"] == doc["_id"] and ref.get("resolution", {}).get("task") == previous["_id"]:
                return {"status": "archived", "size": doc["size"]}
        changes = {**offer, **self.identity, "status": "pending", "updated_at": now, "handle": handle,
                   "lease_until": now + timedelta(seconds=360)}
        guard = {"_id": offer["task"]}
        if previous:
            guard.update(updated_at=previous["updated_at"], status=previous["status"])
        job = await self.db.file_jobs.find_one_and_update(
            guard, {"$setOnInsert": {"kind": "telegram_media", "created_at": now},
                    "$set": changes, "$inc": {"claims": 1}},
            upsert=not previous, return_document=ReturnDocument.AFTER,
        )
        if not job:
            raise ForbiddenException("媒体位置正在处理")
        claimed = await self.db.file_references.update_one(
            {"_id": ref["_id"], "set_id": offer["parent_id"], "file_id": ref["file_id"],
             "source.fingerprint": offer["fingerprint"], "updated_at": ref["updated_at"]},
            {"$set": {"media_task": job["_id"], "archive_status": "pending", "error": "", "updated_at": now}},
        )
        if not claimed.matched_count:
            raise ForbiddenException("媒体位置已发生变化")
        if job.get("key") and (response := await self.confirm(job)):
            return response
        return {"status": "pending"}

    async def allocate(self, item, job, ref):
        """核对来源大小、单项和本轮总量后，只签发一次性的随机上传编号。"""
        if (not item.sha256 or not item.size or item.size > min(self.cfg["media_file_mb"] * MIB,
                                                               self.binding.config.max_upload_bytes)
                or ref["source"]["size"] not in (None, item.size)
                or ref["source"]["sha256"] not in ("", item.sha256)):
            return await self.fail(job, "integrity")
        if job.get("phase") == "allocated" and job.get("upload_handle") == item.handle:
            if item.size != job.get("size") or item.sha256 != job.get("sha256"):
                raise BadRequestException("上传意图与已申请的文件不一致")
            return {"status": "allocated", "upload_id": job["upload_id"]}
        if ref.get("file_id") and ref.get("resolution", {}).get("mode") == "telegram":
            previous = await self.db.file_jobs.find_one({
                "_id": ref["resolution"]["task"], "status": "archived", "binding": self.scope,
                "ref_id": ref["_id"], "fingerprint": job["fingerprint"], "sha256": item.sha256,
            })
            doc = previous and await self.db.files.find_one({
                "_id": ref["file_id"], "policy_domain": "collected_private", "current": True,
                "sha256": item.sha256, "verification_status": "verified", "status": "available", "size": item.size,
            })
            if doc and same_object(doc, await self.client.head_object(**object_args(doc, self.binding))):
                return await self.finish(job, doc)
        reserved = await self.db.file_jobs.update_one(
            {"_id": self.batch, "bytes": {"$lte": self.cfg["media_total_mb"] * MIB - item.size}},
            {"$inc": {"bytes": item.size}},
        )
        if not reserved.matched_count:
            return await self.fail(job, "budget")
        now, upload_id = datetime.now(timezone.utc), uuid4().hex
        match = {"_id": job["_id"], "status": "pending", "handle": item.handle, **self.identity,
                 "updated_at": job["updated_at"]}
        allocated = await self.db.file_jobs.update_one(match, {"$set": {
            "key": f"{PREFIX}allocated/{uuid4().hex}/{item.sha256}", "size": item.size, "sha256": item.sha256,
            "upload_id": upload_id, "upload_handle": item.handle, "expires_at": now + timedelta(seconds=90),
            "phase": "allocated", "updated_at": now,
        }})
        if not allocated.matched_count:
            raise ForbiddenException("上传意图已失效")
        return {"status": "allocated", "upload_id": upload_id}

    async def fail(self, job, reason):
        """保留重试依据，预算或取消不视为平台拒绝，已成功的任务不可倒退。"""
        now = datetime.now(timezone.utc)
        status = REASONS[reason]
        retry = now + timedelta(minutes=2) if reason in ("storage", "network", "reference") else None
        guard = {"_id": job["_id"], **self.identity, "handle": job["handle"], "status": "pending"}
        updated = await self.db.file_jobs.update_one(
            guard, {"$set": {"status": status, "reason": reason, "retry_at": retry, "updated_at": now},
                    "$unset": {"lease_until": ""}},
        )
        if updated.matched_count:
            await self.db.file_references.update_one(
                {"_id": job["ref_id"], "set_id": job["parent_id"], "media_task": job["_id"],
                 "archive_status": "pending", "source.fingerprint": job["fingerprint"]},
                {"$set": {"archive_status": status, "error": reason, "updated_at": now}},
            )
        return {"status": status, "reason": reason}

    async def dispatch(self, operation, raw):
        """回执复用通用请求键，媒体分支严格限定输入，禁止普通登记、准备和提交操作。"""
        if operation == "candidates":
            Payload.model_validate(raw)
            return await self.candidates()
        if operation == "receipts" and "request_id" in raw:
            return await self.acknowledge(operation, RequestReceipt.model_validate(raw))
        model = {"resolve": Resolve, "register": Ticket, "status": Failure, "receipts": Ticket}[operation]
        item = model.model_validate(raw)
        offer = await self.offered(item.handle)
        ref = await self.current(offer)
        if operation == "resolve" and item.size is None and item.sha256 is None:
            return await self.claim(offer, item.handle, ref)
        job = await self.db.file_jobs.find_one({"_id": offer["task"], **self.identity, "handle": item.handle})
        if not job:
            raise ForbiddenException("当前任务尚未领取")
        if operation == "receipts" or job["status"] == "archived":
            return {"status": job["status"], "size": job.get("size")}
        if (job["status"] not in {"pending", "verified"}
                or job["lease_until"].replace(tzinfo=timezone.utc) <= datetime.now(timezone.utc)):
            raise ForbiddenException("文件任务已结束或超时")
        if operation == "status":
            return await self.fail(job, item.reason)
        if operation == "resolve":
            return await self.allocate(item, job, ref)
        return await self.confirm(job) or {"status": "unconfirmed", "retryable": True}


async def upload(context, attempt, request):
    """SDK 以单次意图流式提交字节，按真实长度和摘要验证后写入从未使用的私有键。

    Args:
        context: 已鉴权的组件运行。
        attempt: 当前执行次数。
        request: 仅允许定长原始请求体，无可选路径和对象键。
    """
    run = await authorize(context, attempt, "upload")
    service = await MediaIngest.open(context, run)
    now = datetime.now(timezone.utc)
    handle = request.headers.get("x-media-handle", "")
    token = request.headers.get("x-media-upload", "")
    if (not re.fullmatch("[0-9a-f]{32}", handle) or not re.fullmatch("[0-9a-f]{32}", token)
            or request.headers.get("content-type") != "application/octet-stream" or request.headers.get("content-encoding")):
        raise BadRequestException("媒体请求格式无效")
    offer = await service.offered(handle)
    await service.current(offer)
    guard = {"_id": offer["task"], **service.identity, "handle": handle, "upload_id": token,
             "status": "pending", "lease_until": {"$gt": now}, "expires_at": {"$gt": now}}
    job = await service.db.file_jobs.find_one_and_update(
        {**guard, "phase": "allocated"}, {"$set": {"phase": "receiving", "updated_at": now}},
        return_document=ReturnDocument.AFTER,
    )
    if not job or request.headers.get("content-length") != str(job["size"]):
        raise ForbiddenException("私有文件意图无效或已使用")
    size, checksum = 0, sha256()
    with SpooledTemporaryFile(max_size=2 * MIB) as stream:
        async for chunk in request.stream():
            size += len(chunk)
            if size > job["size"]:
                return await service.fail(job, "integrity")
            checksum.update(chunk)
            stream.write(chunk)
        if size != job["size"] or checksum.hexdigest() != job["sha256"]:
            return await service.fail(job, "integrity")
        await service.check()
        await service.current(job)
        guard["expires_at"] = {"$gt": datetime.now(timezone.utc)}
        started = await service.db.file_jobs.update_one(
            {**guard, "phase": "receiving"}, {"$set": {"phase": "writing"}},
        )
        if not started.matched_count:
            raise ForbiddenException("本轮上传授权已结束")
        stream.seek(0)
        async with get_cos_client(**private_write_options(service.binding)) as client:
            await put_private(client, service.binding, job["key"], stream, size, "application/octet-stream")
    await service.db.file_jobs.update_one({**guard, "phase": "writing"}, {"$set": {"phase": "uploaded"}})
    return {"status": "uploaded"}
