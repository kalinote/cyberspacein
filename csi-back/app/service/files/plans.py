"""有界扫描计划与只读基线采样。"""

from collections import Counter
from datetime import datetime, timezone
from math import ceil
import re
from time import monotonic
from typing import Literal

from bson import BSON
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.config import settings

from .catalog import object_fields
from .extract import source_layers
from .policy import ES_TYPES, MONGO_TYPES, RULE, SCOPES, Policy, digest, valid_key
from .sources import FIELDS, identity

COMMANDS = ("inventory", "references", "reconcile", "verify", "repair", "revert-catalog")
RESTORABLE = {"failed", "paused", "partial"}
WATERMARKS = {kind: ("update_at",) for kind in ES_TYPES}
WATERMARKS["message"] = ("crawled_at", "edit_at")


class Plan(BaseModel):
    """冻结每次扫描的来源、边界、规则和预算，真实执行前需要再次比对身份。"""

    model_config = ConfigDict(extra="forbid", frozen=True)
    command: Literal["inventory", "references", "reconcile", "verify", "repair", "revert-catalog"]
    scope: str = ""
    prefix: str = ""
    ids: tuple[str, ...] = Field(default=(), max_length=500)
    start: datetime | None = None
    end: datetime | None = None
    page_size: int = Field(default=100, ge=1, le=1000)
    max_objects: int = Field(default=1000, ge=1, le=20_000_000)
    max_bytes: int = Field(default=0, ge=0, le=2**50)
    seconds: int = Field(default=300, ge=1, le=86_400)
    tier: Literal["head", "sha256"] = "head"
    reason: str = Field(default="", pattern=r"^(?:[a-z][a-z0-9_]{0,63})?$")
    parent: str = Field(default="", pattern=r"^(?:[a-f0-9]{32})?$")

    @model_validator(mode="after")
    def validate_scope(self):
        """拒绝未限定范围、会静默扩大的过滤条件和未经授权的全量下载。"""
        if self.command in ("references", "repair"):
            if self.scope not in SCOPES or self.prefix:
                raise ValueError("必须明确业务来源")
        elif self.command == "revert-catalog":
            if not self.parent or self.scope or self.prefix:
                raise ValueError("撤回必须限定原发布批次")
        elif self.command == "reconcile":
            if self.scope not in ("objects", "references") or (self.scope == "objects") != bool(self.prefix):
                raise ValueError("对象对账需要前缀，引用对账需单独指定")
        elif not self.prefix or self.scope:
            raise ValueError("必须明确指定一个对象前缀")
        if self.ids and self.command == "verify":
            if len(set(self.ids)) != len(self.ids) or any(not re.fullmatch("[0-9a-f]{32}", i) for i in self.ids):
                raise ValueError("核验只接受互不重复的文件编号")
        elif self.ids and (self.scope not in ES_TYPES or any(not i or len(i) > 256 for i in self.ids)):
            raise ValueError("只支持指定 ES 实体编号")
        if self.start or self.end:
            if self.scope not in ES_TYPES or not self.start or not self.end:
                raise ValueError("增量窗口须完整且按时间正序")
            if self.start.tzinfo is None or self.end.tzinfo is None:
                raise ValueError("增量窗口须包含时区")
            if self.end <= self.start:
                raise ValueError("增量窗口起点须早于终点")
        if self.tier == "sha256" and (self.command != "verify" or not self.max_bytes):
            raise ValueError("字节核验需要明确的流量预算")
        if self.command == "repair":
            if not self.parent or self.ids or self.start:
                raise ValueError("修复只允许按原批次的异常记录和原因筛选")
        elif self.reason or (self.parent and self.command != "revert-catalog"):
            raise ValueError("此命令不能接受修复原因或原批次编号")
        return self

    def object_filter(self, policy: Policy) -> dict:
        """将指定文件始终限定在当前存储实例、原桶与已审批前缀的交集中。"""
        query = {
            "current": True,
            "storage.storage_id": policy.config.storage_id,
            "storage.bucket": policy.bucket,
            "storage.key": {"$regex": "^" + re.escape(self.prefix)},
        }
        if self.ids:
            query["_id"] = {"$in": list(self.ids)}
        return query

    def repair_filter(self) -> dict:
        """限定到原批次内实际出现问题的业务记录，按需收窄原因。"""
        query = {"kind": "issue", "parent_id": self.parent, "status": "open", "record_id": {"$type": "string"}}
        if self.reason:
            query["error"] = self.reason
        return query

    def es_filter(self) -> dict:
        """按确定的主键清单或左闭右开写入时间窗限制 ES 读取。"""
        filters = []
        if self.ids:
            filters.append({"ids": {"values": list(self.ids)}})
        if self.start:
            bounds = {"gte": self.start.isoformat(), "lt": self.end.isoformat()}
            fields = WATERMARKS[self.scope]
            ranges = [{"range": {name: bounds}} for name in fields]
            filters.append(
                ranges[0] if len(fields) == 1 else {"bool": {"should": ranges, "minimum_should_match": 1}}
            )
        return {"bool": {"filter": filters}} if filters else {"match_all": {}}


async def source_mapping(es, scope):
    """只检查所选索引的必要字段，禁止缺失增量水位时静默返回空批次。"""
    mapping = await es.indices.get_mapping(index=scope)
    if len(mapping) != 1:
        raise ValueError("来源须绑定单一索引")
    fields = next(iter(mapping.values()))["mappings"]["properties"]
    return {
        key: fields[key].get("type", "object")
        for key in sorted(set(FIELDS[scope]) | set(WATERMARKS[scope]))
        if key in fields
    }


async def signature(plan: Plan, policy: Policy, db, es) -> str:
    """校验授权范围并绑定存储、数据库和实际 ES 索引 UUID，指纹不含访问凭据。"""
    if plan.prefix and (
        not plan.prefix.endswith("/") or not valid_key(plan.prefix) or not plan.prefix.startswith(policy.prefixes)
    ):
        raise ValueError("前缀未经登记")
    if plan.page_size > policy.config.page_limit:
        raise ValueError("单页记录数超过服务端限额")
    if plan.command == "verify" and plan.ids:
        if await db.files.count_documents(plan.object_filter(policy)) != len(plan.ids):
            raise ValueError("指定的文件不在当前核验范围内")
    if plan.parent:
        parent = await db.file_jobs.find_one({"_id": plan.parent, "kind": "scan"})
        if not parent or parent["plan"]["command"] not in ("references", "repair"):
            raise ValueError("未找到可操作的原始批次")
        if parent["status"] in ("queued", "running", "paused"):
            raise ValueError("原批次尚未结束")
        if plan.command == "repair" and parent["plan"]["scope"] != plan.scope:
            raise ValueError("修复范围与原批次不符")
    indexes = {}
    if plan.scope in ES_TYPES:
        result = await es.indices.get_settings(index=plan.scope, name="index.uuid")
        indexes = {k: v["settings"]["index"]["uuid"] for k, v in result.items()}
        if len(indexes) != 1:
            raise ValueError("来源别名须明确指向单一可复核索引")
        if plan.start:
            fields = await source_mapping(es, plan.scope)
            if not all(fields.get(k) in {"date", "date_nanos"} for k in WATERMARKS[plan.scope]):
                raise ValueError("当前来源缺少可用的时间水位，请按编号或完整来源扫描")
    binding = [
        db.name,
        settings.MONGODB_URL,
        settings.ELASTICSEARCH_URL,
        indexes,
        policy.bucket,
        policy.config.storage_id,
        policy.prefixes,
        policy.bases,
    ]
    if plan.command == "repair" and digest([RULE, parent["plan"], *binding]) != parent["plan_id"]:
        raise ValueError("原批次的规则、索引或存储身份已改变，请新建扫描计划")
    return digest([RULE, plan.model_dump(mode="json"), *binding])


async def inspect_scope(plan: Plan, policy: Policy, db, es, client, limit: int) -> dict:
    """只读采样。只输出分母、分布、容量、范围摘要和启动所需的计划指纹。"""
    if not 1 <= limit <= min(500, policy.config.page_limit):
        raise ValueError("样本数量超出范围")
    started = monotonic()
    fingerprint = await signature(plan, policy, db, es)
    stats, rows, fields = Counter(), [], {}
    scope = plan.scope
    if plan.command == "repair":
        stats["open_issues"] = await db.file_jobs.count_documents(plan.repair_filter())
    elif plan.command == "revert-catalog":
        stats["receipts"] = await db.file_jobs.count_documents({"kind": "publish", "parent_id": plan.parent})
    elif plan.command == "verify" and plan.ids:
        stats["records"] = len(plan.ids)
        async for doc in db.files.find(plan.object_filter(policy), {"size": 1}):
            stats["bytes"] += doc["size"]
    elif plan.prefix:
        page = await client.list_objects_v2(Bucket=policy.bucket, Prefix=plan.prefix, MaxKeys=limit)
        stats["more_keys"] = int(bool(page.get("IsTruncated")))
        for obj in page.get("Contents", []):
            stats["sample"] += 1
            stats["bytes"] += obj.get("Size", 0)
            try:
                doc = object_fields(policy, obj)
            except ValueError:
                stats["unsupported"] += 1
                continue
            stats["hash_named"] += int(bool(doc["sha256_candidate"]))
            if not stats["heads"]:
                head = await client.head_object(Bucket=policy.bucket, Key=obj["Key"])
                stats["heads"] += 1
                stats["length_match"] += int(doc["size"] == head["ContentLength"])
                stats["has_version"] = int(head.get("VersionId") not in (None, "", "null"))
    elif scope in ES_TYPES:
        fields = await source_mapping(es, scope)
        result = await es.search(
            index=scope,
            query=plan.es_filter(),
            source=FIELDS[scope],
            size=limit,
            sort=["_doc"],
            track_total_hits=True,
            allow_partial_search_results=False,
        )
        if result.get("timed_out") or result.get("_shards", {}).get("failed"):
            raise RuntimeError("来源采样不完整")
        stats["records"] = result["hits"]["total"]["value"]
        rows = [(doc["_id"], doc["_source"]) for doc in result["hits"]["hits"]]
    elif scope in MONGO_TYPES:
        table = db[MONGO_TYPES[scope]]
        stats["estimated_records"] = await table.estimated_document_count()
        rows = [
            (identity(x["_id"]), x)
            async for x in table.find({}, dict.fromkeys(FIELDS[scope], 1)).sort("_id", 1).limit(limit)
        ]
    else:
        stats["catalog_records"] = await db.file_references.estimated_document_count()
    for key, row in rows:
        stats["sample"] += 1
        projected = len(BSON.encode(row))
        stats["bytes"] += projected
        stats["max_record_bytes"] = max(projected, stats["max_record_bytes"])
        try:
            layers = source_layers(scope, key, row, policy=policy)
            stats["with_media" if any(layer.entries for layer in layers) else "no_media"] += 1
            for layer in layers:
                stats["slots"] += len(layer.entries)
                stats["mirrors"] += layer.folded
                for item in layer.entries:
                    stats[item["archive_status"]] += 1
        except (ValueError, TypeError, KeyError, AttributeError):
            stats["unsupported"] += 1
    total = stats.get("records", stats.get("estimated_records"))
    bounded = min(total, plan.max_objects) if total is not None else plan.max_objects
    budget = {
        "max_records": plan.max_objects,
        "max_bytes": plan.max_bytes,
        "page_size": plan.page_size,
        "estimated_pages": ceil(bounded / plan.page_size),
        "requests_per_second": policy.config.requests_per_second,
        "seconds_per_run": plan.seconds,
    }
    if rows:
        budget["estimated_projection_bytes"] = ceil(stats["bytes"] * bounded / len(rows))
    return {
        "at": datetime.now(timezone.utc).isoformat(),
        "mode": "read_only",
        "rule": RULE,
        "command": plan.command,
        "scope": scope or plan.prefix,
        "plan": fingerprint,
        "stats": dict(stats),
        "budget": budget,
        "sample_ms": round((monotonic() - started) * 1000),
        "storage_id": policy.config.storage_id,
        "schema": fields,
        "watermarks": WATERMARKS.get(scope, ()),
    }
