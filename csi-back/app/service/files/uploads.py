"""人工上传只向单独的私有桶写入，未完成的意图不对外提供读取。"""

import asyncio
import codecs
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from tempfile import SpooledTemporaryFile
from uuid import uuid4

import filetype
from PIL import Image
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.core.exceptions import ApiException, BadRequestException, ForbiddenException, NotFoundException
from app.utils.status_codes import FILE_CONFLICT, FILE_EXPIRED, FILE_QUOTA
from .catalog import observe, publish, stage
from .extract import Layer, clean_name
from .policy import Policy, digest
from .storage import ALLOWED_UPLOAD, IMAGES, image_data, put_private, streamed_digest


CLOSED = {"cancelled", "expired", "succeeded", "rejected"}


def upload_view(row):
    """只返回本人可用的任务信息，不下发桶或暂存路径。"""
    until = row.get("lease_until")
    can_retry = not until or until.replace(tzinfo=timezone.utc) <= datetime.now(timezone.utc)
    return {
        "id": row["_id"],
        "can_retry": can_retry and row["status"] not in CLOSED,
        **{
            key: row.get(key)
            for key in ("name", "size", "status", "expires_at", "mime_type", "file_id", "ref_id", "created_at")
        },
    }


class Uploads:
    """只操作本人上传意图。配额预留和结算均按同一意图幂等。"""

    def __init__(self, db, policy: Policy, owner: str):
        """由已校验身份确定个人区，不读取客户端传入的路径和用户编号。"""
        if not policy.upload_enabled or not owner:
            raise ForbiddenException("手动上传未启用")
        self.db, self.policy, self.owner = db, policy, owner
        self.quota_id = "quota:" + digest(owner)

    async def settle(self, row, *, commit=False):
        """仅在对应预留仍存在时扣减，防止响应丢失后重复计费。"""
        field = "holds." + row["_id"]
        await self.db.file_jobs.update_one(
            {"_id": self.quota_id, field: row["size"]},
            {"$inc": {"reserved": -row["size"], "used": row["size"] if commit else 0}, "$unset": {field: ""}},
        )

    async def get(self, key):
        """验证所有权和有效期，回收已过期且无活动接收者的预留。"""
        row = await self.db.file_jobs.find_one({"_id": key, "kind": "upload", "owner": self.owner})
        if not row:
            raise NotFoundException("上传任务不存在")
        now = datetime.now(timezone.utc)
        if row["status"] not in CLOSED and row["expires_at"].replace(tzinfo=timezone.utc) <= now:
            expired = await self.db.file_jobs.find_one_and_update(
                {
                    "_id": key,
                    "status": row["status"],
                    "expires_at": {"$lte": now},
                    "$or": [{"lease_until": {"$lte": now}}, {"lease_until": {"$exists": False}}],
                },
                {"$set": {"status": "expired", "updated_at": now}},
                return_document=ReturnDocument.AFTER,
            )
            if expired:
                row = expired
        if row["status"] in CLOSED:
            await self.settle(row, commit=row["status"] == "succeeded")
        return row

    async def recover(self):
        """只复查本人的未结算预留，覆盖发布或取消后进程中断的窗口。"""
        ledger = await self.db.file_jobs.find_one({"_id": self.quota_id}, {"holds": 1})
        if not ledger or not ledger["holds"]:
            return
        pending = self.db.file_jobs.find(
            {
                "kind": "upload",
                "owner": self.owner,
                "_id": {"$in": list(ledger["holds"])},
                "$or": [{"expires_at": {"$lte": datetime.now(timezone.utc)}}, {"status": {"$in": list(CLOSED)}}],
            },
            {"_id": 1},
        )
        async for row in pending:
            await self.get(row["_id"])

    async def overview(self):
        """恢复本人近期上传的状态、超时预留和可用配额。"""
        await self.recover()
        recent = self.db.file_jobs.find({"kind": "upload", "owner": self.owner}).sort("created_at", -1).limit(20)
        items = [upload_view(row) async for row in recent]
        ledger = await self.db.file_jobs.find_one({"_id": self.quota_id}) or {}
        return {
            "items": items,
            "quota": self.policy.config.quota_bytes,
            "used": ledger.get("used", 0),
            "reserved": ledger.get("reserved", 0),
            "max_bytes": self.policy.config.max_upload_bytes,
        }

    async def create(self, request):
        """先记录幂等意图，再通过单文档条件更新预留个人区配额。"""
        name = clean_name(request.name)
        if not name or name != request.name or request.size > self.policy.config.max_upload_bytes:
            raise BadRequestException("文件名或文件大小不符合上传要求")
        await self.recover()
        key = digest(["upload", self.owner, request.request_id])[:32]
        now = datetime.now(timezone.utc)
        row = {
            "_id": key,
            "kind": "upload",
            "owner": self.owner,
            "request_id": request.request_id,
            "status": "pending",
            "name": name,
            "size": request.size,
            "mime_type": request.mime_type,
            "created_at": now,
            "updated_at": now,
            "expires_at": now + timedelta(hours=1),
            "binding": digest([self.policy.config.storage_id, self.policy.config.upload_bucket]),
        }
        try:
            await self.db.file_jobs.insert_one(row.copy())
        except DuplicateKeyError:
            row = await self.get(key)
            if row["size"] != request.size or row["name"] != name:
                raise ApiException(FILE_CONFLICT, "相同请求编号的文件声明不同")
            if row["status"] == "rejected":
                raise ApiException(FILE_QUOTA, "上传申请已拒绝，请检查可用空间后重新选择文件")
            if row["status"] != "pending":
                return upload_view(row)
        await self.db.file_jobs.update_one(
            {"_id": self.quota_id},
            {
                "$setOnInsert": {
                    "kind": "quota",
                    "owner": self.owner,
                    "used": 0,
                    "reserved": 0,
                    "holds": {},
                }
            },
            upsert=True,
        )
        field = "holds." + key
        await self.db.file_jobs.update_one(
            {
                "_id": self.quota_id,
                field: {"$exists": False},
                "$expr": {
                    "$and": [
                        {"$lte": [{"$add": ["$reserved", "$used", request.size]}, self.policy.config.quota_bytes]},
                        {"$lt": [{"$size": {"$objectToArray": "$holds"}}, 100]},
                    ]
                },
            },
            {"$inc": {"reserved": request.size}, "$set": {field: request.size}},
        )
        if not await self.db.file_jobs.find_one({"_id": self.quota_id, field: request.size}, {"_id": 1}):
            rejected = await self.db.file_jobs.find_one_and_update(
                {"_id": key, "status": "pending"},
                {"$set": {"status": "rejected", "updated_at": now}},
                return_document=ReturnDocument.AFTER,
            )
            if rejected:
                await self.settle(rejected)
                raise ApiException(FILE_QUOTA, "个人文件区可用空间不足或待完成上传过多")
        return upload_view(await self.get(key))

    async def cancel(self, key):
        """仅撤销尚未完成的意图，保留已上传对象等待维护复核。"""
        row = await self.get(key)
        if row["status"] == "cancelled":
            return upload_view(row)
        row = await self.db.file_jobs.find_one_and_update(
            {"_id": key, "owner": self.owner, "status": {"$in": ["pending", "receiving", "staged"]}},
            {"$set": {"status": "cancelled", "updated_at": datetime.now(timezone.utc)}},
            return_document=ReturnDocument.AFTER,
        )
        if not row:
            raise ApiException(FILE_CONFLICT, "校验中或已完成的上传不能取消")
        await self.settle(row)
        return upload_view(row)

    async def acquire(self, key, state, active):
        """限定阶段领取上传任务，进程崩溃后仅允许在租约过期时接管。"""
        row = await self.get(key)
        if row["binding"] != digest([self.policy.config.storage_id, self.policy.config.upload_bucket]):
            raise ApiException(FILE_CONFLICT, "存储绑定已改变")
        if row["status"] in {"expired", "cancelled", "rejected"}:
            raise ApiException(FILE_EXPIRED, "上传意图已失效")
        if row["status"] == "succeeded" or (state == "pending" and row["status"] == "staged"):
            return row
        if not await self.db.file_jobs.find_one({"_id": self.quota_id, "holds." + key: row["size"]}):
            raise ApiException(FILE_QUOTA, "没有有效的配额预留")
        now = datetime.now(timezone.utc)
        claimed = await self.db.file_jobs.find_one_and_update(
            {
                "_id": key,
                "owner": self.owner,
                "$or": [{"status": state}, {"status": active, "lease_until": {"$lte": now}}],
            },
            {
                "$set": {
                    "lease": uuid4().hex,
                    "lease_until": now + timedelta(minutes=15),
                    "status": active,
                    "updated_at": now,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        if not claimed:
            raise ApiException(FILE_CONFLICT, "上传正在处理或阶段不匹配")
        return claimed

    async def receive(self, key, chunks, client):
        """分段收取 HTTP 请求体，限制总字节、探测真实类型并以条件写保存。

        Args:
            key: 个人上传意图编号。
            chunks: 请求体异步迭代器。
            client: 后端已配置的私有存储客户端。
        """
        row = await self.acquire(key, "pending", "receiving")
        if row["status"] != "receiving":
            return upload_view(row)
        guard = {"_id": key, "lease": row["lease"], "status": "receiving"}
        try:
            with SpooledTemporaryFile(max_size=2 * 1024 * 1024) as stream:
                h, total = sha256(), 0
                decoder = codecs.getincrementaldecoder("utf-8")() if row["mime_type"] == "text/plain" else None
                async for chunk in chunks:
                    total += len(chunk)
                    if total > row["size"]:
                        raise BadRequestException("上传内容超出预留大小")
                    if decoder:
                        try:
                            if b"\x00" in chunk:
                                decoder = None
                            else:
                                decoder.decode(chunk, final=total == row["size"])
                        except UnicodeDecodeError:
                            decoder = None
                    h.update(chunk)
                    await asyncio.to_thread(stream.write, chunk)
                if total != row["size"]:
                    raise BadRequestException("上传字节不完整")
                stream.seek(0)
                sample = stream.read(65536)
                mime = filetype.guess_mime(sample)
                if not mime and decoder:
                    mime = "text/plain"
                if mime not in ALLOWED_UPLOAD:
                    raise BadRequestException("文件类型暂不支持或无法核验")
                info = {}
                if mime in IMAGES:
                    try:
                        stream.seek(0)
                        info = await asyncio.to_thread(image_data, stream)
                    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
                        raise BadRequestException("图片超限或内容无效") from exc
                checksum = h.hexdigest()
                path = f"files-private/{key}/{checksum}"
                if self.policy.config.create_mode == "reserved":
                    path = row.get("key") or f"files-private/{key}/allocated/{row['lease']}/{checksum}"
                pinned = await self.db.file_jobs.update_one(
                    {**guard, "sha256": {"$in": [checksum, None]}},
                    {"$set": {"sha256": checksum, "key": path, "mime_type": mime, "metadata": info}},
                )
                if not pinned.matched_count:
                    raise ApiException(FILE_CONFLICT, "上传内容已变化，请创建新意图")
                stream.seek(0)
                await put_private(client, self.policy, path, stream, total, mime)
            done = await self.db.file_jobs.find_one_and_update(
                guard,
                {
                    "$set": {"status": "staged", "updated_at": datetime.now(timezone.utc)},
                    "$unset": {"lease_until": "", "lease": ""},
                },
                return_document=ReturnDocument.AFTER,
            )
            if not done:
                raise ApiException(FILE_CONFLICT, "上传已由其他请求接管")
            return upload_view(done)
        finally:
            await self.db.file_jobs.update_one(
                guard,
                {"$set": {"status": "pending"}, "$unset": {"lease_until": "", "lease": ""}},
            )

    async def complete(self, key, client):
        """核验实际对象后登记个人来源，发布成功再结算。重放只恢复尚未完成的步骤。"""
        row = await self.acquire(key, "staged", "publishing")
        if row["status"] == "succeeded":
            return upload_view(row)
        guard = {"_id": key, "lease": row["lease"], "status": "publishing"}
        try:
            target = {"Bucket": self.policy.config.upload_bucket, "Key": row["key"]}
            head = await client.head_object(**target)
            if head["ContentLength"] != row["size"] or head.get("ContentType") != row["mime_type"]:
                raise ApiException(FILE_CONFLICT, "上传对象长度或类型不一致")
            actual, detected, metadata = await streamed_digest(
                client, target, head, raw_if_match=self.policy.config.raw_if_match
            )
            if actual != row["sha256"] or (detected or "text/plain") != row["mime_type"]:
                raise ApiException(FILE_CONFLICT, "上传对象校验失败")
            file = await observe(self.db, self.policy, {**head, "Key": target["Key"]}, key, manual=True)
            if file["status"] != "available":
                raise ApiException(FILE_CONFLICT, "对象被隔离，无法继续处理")
            now = datetime.now(timezone.utc)
            await self.db.files.update_one(
                {"_id": file["_id"], "status": "available"},
                {
                    "$set": {
                        "sha256": actual,
                        "detected_mime": row["mime_type"],
                        "metadata": {**row["metadata"], **metadata},
                        "verification_status": "verified",
                        "verified_at": now,
                    }
                },
            )
            layer = Layer("manual", key, "manual", digest([key, actual, row["name"]]))
            layer.append(
                self.policy,
                "upload",
                "original",
                "attachment",
                {"file_name": row["name"], "size": row["size"], "sha256": actual, "mime_type": row["mime_type"]},
            )
            layer.entries[0].update(archive_status="archived", error="")
            before = await self.db.file_sync_heads.find_one({"_id": layer.key})
            candidate, _ = await stage(self.db, self.policy, layer, key, write=True, manual_id=file["_id"])
            if await publish(self.db, candidate, before) == "superseded":
                raise ApiException(FILE_CONFLICT, "个人引用已变化")
            ref = await self.db.file_references.find_one({"set_id": candidate["set_id"]}, {"_id": 1})
            done = await self.db.file_jobs.find_one_and_update(
                guard,
                {
                    "$set": {
                        "status": "succeeded",
                        "file_id": file["_id"],
                        "ref_id": ref["_id"],
                        "updated_at": now,
                        "version": layer.version,
                    },
                    "$unset": {"lease_until": "", "lease": ""},
                },
                return_document=ReturnDocument.AFTER,
            )
            if not done:
                raise ApiException(FILE_CONFLICT, "上传已由其他请求接管")
            await self.settle(done, commit=True)
            return upload_view(done)
        finally:
            await self.db.file_jobs.update_one(
                guard,
                {"$set": {"status": "staged"}, "$unset": {"lease_until": "", "lease": ""}},
            )
