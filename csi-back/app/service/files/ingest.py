"""文件协议执行端。生产登记与最终入库使用独立权限，复用现有组件运行租约。"""

from datetime import datetime, timedelta, timezone
import json
import re
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError
from elasticsearch import ApiError
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

from app.core.config import settings
from app.core.exceptions import BadRequestException, ForbiddenException
from app.db import get_es, get_mongodb
from app.models.action.action import ActionInstanceModel, ActionInstanceNodeModel
from app.models.action.component_run import ComponentRunModel
from app.utils.cos import get_cos_client

from .catalog import SCHEMA, observe, same_object
from .extract import LAYERS
from .graph import COMMIT, HTML, MEDIA, MEDIA_SCOPES, PRODUCERS, REGISTER, capabilities
from .policy import digest, policy, valid_key
from .protocol import OPERATIONS
from .sync import payload_signatures, settle, source_state

LIMIT = 524288


async def authorize(context, attempt, operation):
    """共同核验当前令牌、活动租约、原行动节点、冻结权限及已审核制品。"""
    denied = ForbiddenException("文件操作与当前运行授权不一致")
    right = "register" if operation in REGISTER else "commit" if operation in COMMIT else "receipts"
    if operation in {"candidates", "upload"}:
        right = "telegram"
    if context.claims.get("file_attempt") != attempt or f"sdk:files:{right}" not in context.scopes:
        raise denied
    run = await ComponentRunModel.find_one({
        "_id": context.component_run_id, "node_instance_id": context.node_instance_id,
        "action_id": context.action_id, "attempt": attempt, "status": "running",
        "cancel_requested": {"$ne": True}, "lease_expires_at": {"$gt": datetime.now()},
    })
    if not run or not capabilities(run) or operation not in run.file_access["operations"]:
        raise denied
    access = run.file_access
    node = await ActionInstanceNodeModel.find_one({
        "_id": context.node_instance_id, "node_id": access["node_id"], "action_id": context.action_id,
        "status": "running", "finalization_claimed": {"$ne": True},
    })
    action = await ActionInstanceModel.find_one({"_id": context.action_id, "is_deleted": False, "status": "running"})
    if not action or not node or not action.execution_plan_snapshot:
        raise denied
    frozen = next((item for item in action.execution_plan_snapshot.nodes
                   if item.id == node.node_id and item.definition_id == node.definition_id), None)
    if not frozen or frozen.execution.config.get("component", {}).get("files") != access:
        raise denied
    binding = policy()
    if access["binding"] != digest([settings.COS_ENDPOINT.rstrip("/"), binding.bucket]) or (
        access["storage_aliases"] != [binding.config.storage_id]
    ):
        raise denied
    return run


class Ingest:
    """一次已授权的 SDK 请求，回执与实际来源的持久状态均在文件库内。"""

    def __init__(self, db, es, binding, run, check, client=None):
        """记录服务器端确定的范围，不接受客户端指定行动或存储凭据。"""
        self.db, self.es, self.binding = db, es, binding
        self.run, self.check, self.client = run, check, client
        self.access = run.file_access
        self.node = self.access["node_id"]
        self.identity = {
            "action_id": run.action_id, "node_id": self.node, "run_id": run.id, "attempt": run.attempt,
        }

    def batch_id(self, key):
        """同一个请求键在同一次执行中只允许对应一个操作和载荷。"""
        return "files-request:" + digest([self.identity, key])

    async def object_head(self, key):
        """只将明确不存在的对象视为可分配，权限和连接异常继续上抛。"""
        try:
            return await self.client.head_object(Bucket=self.binding.bucket, Key=key)
        except ClientError as exc:
            if str(exc.response.get("Error", {}).get("Code")) not in {"404", "NotFound", "NoSuchKey"}:
                raise
            return None

    async def resource(self, operation, item):
        """在固定托管前缀内复查目标，按真实对象头登记，不把生成方声明当成字节核验。

        Args:
            operation: 复用检查、上传确认或未归档状态。
            item: 已通过格式检查的单个来源。
        """
        producer = self.run.component_id
        permitted = self.access.get("layers", [PRODUCERS.get(producer)])
        supported = MEDIA_SCOPES.values() if producer == MEDIA else (PRODUCERS.get(producer),)
        if item.layer not in permitted or item.layer not in supported:
            raise ValueError("引用层不在已授权的生产范围")
        if item.layer not in LAYERS[item.entity_type]:
            raise ValueError("来源没有对应引用层")
        now = datetime.now(timezone.utc)
        facts = item.model_dump(exclude_unset=True, exclude={"group_hash", "total"})
        if item.group_hash and (item.slot >= item.total or not item.layer_hash):
            raise ValueError("清单分片位置无效")
        file_id, state = None, "recorded"
        if operation != "status":
            html = producer == HTML or (
                producer == MEDIA and item.key.startswith("content_resource/")
                and (item.layer in ("collected_html", "cover") or (operation == "register" and item.existing))
            )
            root = "content_resource/" if html else "media_resource/"
            tail = ("" if html else item.sha256[:2] + "/") + item.sha256
            suffix = r"(?:\.[A-Za-z0-9]{1,12})?" if html else ""
            allowed = r"(?:allocated/[0-9a-f]{32}/)?" if operation == "register" else ""
            if (
                not valid_key(item.key) or not item.key.startswith(self.binding.prefixes)
                or not re.fullmatch(root + allowed + re.escape(tail) + suffix, item.key)
                or item.storage_alias != self.binding.config.storage_id
            ):
                raise ValueError("对象目标超出授权的存储位置")
            key = item.key
            head = await self.object_head(key)
            if (
                operation == "resolve" and not head and self.access["mode"] == "required"
                and self.access.get("create_mode") == "reserved"
            ):
                # 不支持条件创建的存储只能分配全新随机键，不能退回覆盖共享摘要路径。
                tail = key[len(root):]
                previous = await self.db.files.find_one({
                    "current": True, "status": "available", "size": item.size,
                    "sha256_candidate": item.sha256, "sha256": {"$in": [item.sha256, None]},
                    "storage.storage_id": self.binding.config.storage_id, "storage.bucket": self.binding.bucket,
                    "storage.key": {"$regex": "^" + root + "allocated/[0-9a-f]{32}/" + re.escape(tail) + "$"},
                })
                if previous:
                    key = previous["storage"]["key"]
                    head = await self.object_head(key)
                    if head and not same_object(previous, head):
                        return {"status": "conflict", "error": "object_changed"}
                if not head:
                    key = f"{root}allocated/{uuid4().hex}/{tail}"
                    if not key.startswith(self.binding.prefixes) or await self.object_head(key):
                        return {"status": "conflict", "error": "reserved_key_unavailable"}
            intent = digest([self.identity, item.entity_type, item.uuid, item.layer, key, item.size, item.sha256])
            if operation == "register" and not item.existing:
                if item.intent_id != intent or not await self.db.file_jobs.find_one({"_id": "upload:" + intent}):
                    raise ValueError("上传意图无效")
            if head and (head.get("ContentLength") != item.size or not head.get("ETag")):
                return {"status": "conflict", "error": "object_mismatch"}
            if operation == "resolve":
                await self.db.file_jobs.update_one({"_id": "upload:" + intent}, {"$setOnInsert": {
                    "kind": "file_intent", **self.identity, "created_at": now, "updated_at": now,
                    "binding": self.access["binding"], "sha256": item.sha256,
                    "storage_alias": item.storage_alias, "key": key, "size": item.size, "status": "pending",
                }}, upsert=True)
                return {"status": "reuse" if head else "upload", "intent_id": intent, "key": key}
            if not head:
                return {"status": "pending", "error": "not_found", "retryable": True}
            await self.check()
            obj = await observe(self.db, self.binding, {**head, "Key": item.key}, self.run.id)
            if obj["status"] != "available" or obj.get("sha256") not in (None, item.sha256):
                return {"status": "conflict", "error": "object_blocked"}
            state, file_id = "registered", obj["_id"]
            await self.db.file_jobs.update_one({"_id": "upload:" + intent, **self.identity},
                {"$set": {"status": "registered", "file_id": file_id, "updated_at": now}})
        checksum = digest(facts)
        group = item.group_hash or digest([checksum])
        handle = digest([self.identity, item.entity_type, item.uuid, item.layer, group])
        total = item.total if item.group_hash else 1
        part = item.slot if item.group_hash else 0
        count = 0 if facts.get("status") == "empty" else total
        manifest = {"handle": handle, "digest": group, "layer": item.layer, "count": count}
        previous = await self.db.file_jobs.find_one_and_update(
            {"_id": f"mf:{handle}:{part}"}, {"$setOnInsert": {
                "kind": "file_manifest", **self.identity, **facts, **manifest, "created_at": now,
                "expires_at": now + timedelta(days=7), "terminals": self.access["terminals"],
                "part": part, "part_hash": checksum, "total": total,
                "file_id": file_id, "status": facts.get("status", state),
            }}, upsert=True, return_document=ReturnDocument.AFTER,
        )
        if previous["part_hash"] != checksum or previous["file_id"] != file_id or previous["total"] != total:
            return {"status": "conflict", "error": "part_mismatch"}
        result = {"status": state, "manifest": manifest}
        if file_id:
            result.update(file_id=file_id, verification_status=obj["verification_status"])
        return result

    async def prepare(self, item):
        """按冻结上下游和业务摘要登记写前回执，重投时只允许继续原版本或补确认。"""
        layers = LAYERS[item.entity_type]
        fields = {key for names in layers.values() for key in names}
        if not set(item.empty) <= set(item.supplied) <= fields:
            raise ValueError("文件投影字段不在业务范围")
        manifests = {m.handle: m.model_dump() for m in item.manifests}
        if len({m.layer for m in item.manifests}) != len(item.manifests) or len(manifests) != len(item.manifests):
            raise ValueError("清单分片重复")
        now = datetime.now(timezone.utc)
        matches = self.db.file_jobs.find({
            "handle": {"$in": list(manifests)}, "kind": "file_manifest",
            "action_id": self.run.action_id, "node_id": {"$in": self.access["upstream"]},
            "terminals": self.node, "entity_type": item.entity_type, "uuid": item.uuid,
            "expires_at": {"$gt": now},
        })
        valid = {h: {} for h in manifests}
        async for row in matches:
            token = manifests[row["handle"]]
            if not all(row[k] == token[k] for k in token) or row["total"] != max(1, token["count"]):
                raise ValueError("清单分片身份不符")
            if row.get("layer_hash") and row["layer_hash"] != item.layers.get(row["layer"]):
                raise ValueError("清单与实际文件字段不一致")
            valid[row["handle"]][row["part"]] = row["part_hash"]
        for handle, parts in valid.items():
            token = manifests[handle]
            if len(parts) != max(1, token["count"]) or digest([parts[k] for k in sorted(parts)]) != token["digest"]:
                raise ValueError("来源不匹配、分片不全或未经授权的文件清单")
        if self.access["mode"] == "required":
            supplied = set(item.supplied)
            needed = set()
            if "collected_html" in layers and "safe_raw_content" in supplied:
                needed.add("collected_html")
            if "cover" in layers and "cover_image" in supplied:
                needed.add("cover")
            if {"media_resources", "files_urls"} & supplied:
                needed.add("attachments")
            required = needed & set(self.access.get("upstream_layers", ("collected_html", "attachments")))
            if not required.issubset({m.layer for m in item.manifests}):
                raise ValueError("缺少已处理的上游文件清单")
        rid = digest([self.run.action_id, self.node, item.entity_type, item.uuid, item.business_hash])
        source, expected = await source_state(self.es, item.entity_type, item.uuid)
        same = bool(source and payload_signatures(item.entity_type, source) == (item.business_hash, item.projection_hash))
        doc = {
            "_id": "ingest:" + rid, "kind": "file_ingest", "receipt_id": rid,
            **self.identity, "scope": item.entity_type, "record_id": item.uuid,
            "business_hash": item.business_hash, "projection_hash": item.projection_hash,
            "supplied": item.supplied, "empty": item.empty, "handles": sorted(valid), "parts": sum(len(parts) for parts in valid.values()), "expected": expected,
            "already_present": same, "mode": self.access["mode"], "binding": self.access["binding"], "status": "prepared", "checks": 0,
            "created_at": now, "updated_at": now,
        }
        stored = await self.db.file_jobs.find_one_and_update(
            {"_id": doc["_id"]}, {"$setOnInsert": {k: v for k, v in doc.items() if k != "_id"}},
            upsert=True, return_document=ReturnDocument.AFTER,
        )
        if stored["projection_hash"] != item.projection_hash:
            return {"status": "conflict", "receipt_id": rid}
        if stored["status"] in ("superseded", "conflict", "rejected", "review"):
            return {"status": "conflict" if stored["status"] == "review" else stored["status"], "receipt_id": rid}
        if stored["status"] == "committed" and (
            not same or expected["index_uuid"] != stored["expected"]["index_uuid"]
        ):
            # 旧提交不能成为后来版本的写入许可，也不能进入无限重试。
            return {"status": "superseded", "receipt_id": rid}
        if same and (stored["status"] == "committed" or self.access["mode"] == "required"):
            confirmed = await settle(self.db, self.es, self.binding, stored, check=self.check)
            if confirmed["status"] in {"committed", "duplicate"}:
                return {"status": "already_committed", "receipt_id": rid}
            return confirmed
        if stored["expected"] != expected or stored["status"] == "committed":
            if self.access["mode"] == "required":
                return await settle(self.db, self.es, self.binding, stored, check=self.check)
            return {"status": "conflict", "receipt_id": rid}
        return {"status": "prepared", "receipt_id": rid, "expected": expected}

    async def acknowledge(self, operation, item):
        """仅允许按本轮请求或当前消费节点已准备的回执取回结果。"""
        if operation == "receipts" and item.request_id:
            old = await self.db.file_jobs.find_one({"_id": self.batch_id(item.request_id), **self.identity})
            if not old or old.get("status") != "completed":
                return {"status": "unknown", "retryable": True}
            return {"status": "completed", "results": old["results"], "payload_hash": old["payload_hash"]}
        job = await self.db.file_jobs.find_one({
            "_id": "ingest:" + item.receipt_id, "kind": "file_ingest",
            "action_id": self.run.action_id, "node_id": self.node,
        })
        if not job:
            return {"status": "unknown"}
        if operation == "receipts":
            return {"status": job["status"], "receipt_id": item.receipt_id}
        return await settle(self.db, self.es, self.binding, job, check=self.check, result=item)

    async def dispatch(self, operation, raw):
        """普通生产者和实体存储端只接受各自协议，专用生产者另行校验。"""
        item = OPERATIONS[operation].model_validate(raw)
        if operation in REGISTER:
            return await self.resource(operation, item)
        if operation == "prepare":
            return await self.prepare(item)
        return await self.acknowledge(operation, item)

    async def execute(self, operation, data):
        """核对传输幂等键，逐条给出可恢复结果，不打印业务输入。

        Args:
            operation: 由固定的服务端路径确定。
            data: 经过接口层校验的批次。
        """
        payload = data.model_dump(by_alias=True)
        if len(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()) > min(
            LIMIT, self.access.get("max_bytes", LIMIT)
        ):
            raise BadRequestException("文件批次字节数超出上限")
        if operation not in self.access["operations"] or len(data.items) > self.access["max_items"]:
            raise ForbiddenException("文件批次未获执行权限")
        now = datetime.now(timezone.utc)
        request = self.batch_id(data.request_id)
        checksum = digest(payload)
        if operation != "receipts":
            initial = {"kind": "file_request", **self.identity, "operation": operation, "status": "starting",
                       "created_at": now, "payload_hash": checksum}
            try:
                old = await self.db.file_jobs.find_one_and_update(
                    {"_id": request}, {"$setOnInsert": initial}, upsert=True, return_document=ReturnDocument.AFTER,
                )
            except DuplicateKeyError:
                old = await self.db.file_jobs.find_one({"_id": request})
            if old["operation"] != operation or old["payload_hash"] != checksum:
                raise BadRequestException("同一文件请求键不可提交不同内容")
            if old["status"] == "completed":
                return {"items": old["results"]}
        responses = []
        for index, raw in enumerate(data.items):
            if index and index % 10 == 0:
                await self.check()
            try:
                answer = await self.dispatch(operation, raw)
            except (ValueError, TypeError, KeyError):
                answer = {"status": "conflict", "error": "invalid_item"}
            except (BotoCoreError, ClientError, ApiError, PyMongoError, TimeoutError, OSError, RuntimeError):
                answer = {"status": "unconfirmed", "error": "dependency", "retryable": True}
            responses.append({"position": index, "retryable": False, "wait_seconds": 2 if answer.get("retryable") else 0, **answer})
        if operation != "receipts":
            await self.check()
            result = await self.db.file_jobs.find_one_and_update(
                {"_id": request, "status": "starting", "payload_hash": checksum},
                {"$set": {"status": "completed", "results": responses, "updated_at": datetime.now(timezone.utc),
                          "purge_at": now + timedelta(days=7)}}, return_document=ReturnDocument.AFTER,
            )
            if not result:
                result = await self.db.file_jobs.find_one({"_id": request, "payload_hash": checksum})
            responses = result["results"]
        return {"items": responses}


async def exchange_files(context, operation, data):
    """文件登记只在当前授权运行中使用服务器既有存储和业务源连接。"""
    async def check():
        """重新核验行动、消费代次和租约。"""
        return await authorize(context, data.attempt, operation)

    run = await check()
    db = get_mongodb()
    if not await db.file_jobs.find_one({"_id": SCHEMA}, {"_id": 1}):
        raise BadRequestException("请先初始化文件目录")
    if run.file_access.get("producer") == "telegram":
        from .telegram_media import MediaIngest

        service = await MediaIngest.open(context, run)
        if operation in ("resolve", "register"):
            async with get_cos_client() as client:
                service.client = client
                return await service.execute(operation, data)
        return await service.execute(operation, data)
    service = Ingest(db, get_es(), policy(), run, check)
    if operation in ("resolve", "register"):
        async with get_cos_client() as client:
            service.client = client
            return await service.execute(operation, data)
    return await service.execute(operation, data)
