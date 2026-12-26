"""对象目录、引用组和受代次保护的发布点。"""

from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath
import re
from uuid import uuid4

from pymongo import IndexModel, ReturnDocument, UpdateOne
from pymongo.errors import DuplicateKeyError

from .extract import Layer
from .policy import RULE, Policy, digest, valid_key
from .telegram_links import PREFIX, media_key, source_binding

CANDIDATE = re.compile(r"^([A-Fa-f0-9]{64})(?:\.[A-Za-z0-9]{1,12})?$")
FILE_TYPES = {
    "image": "jpg jpeg png bmp webp avif gif heic tif tiff svg",
    "audio": "wav ogg flac mp3 m4a opus aac",
    "video": "mp4 webm mov mkv avi m4v ogv",
    "document": "txt pdf doc docx xls xlsx ppt pptx csv md",
    "snapshot": "mhtml mht",
    "archive": "zip rar 7z tar gz",
}
SCHEMA = "catalog:v1"
INDEXES = {
    "files": [
        IndexModel([("is_orphan", 1), ("_id", 1)], partialFilterExpression={"is_orphan": True}),
        IndexModel(
            [("locator", 1)], unique=True, partialFilterExpression={"current": True}, name="current_locator"
        ),
        IndexModel([("policy_domain", 1), ("sha256", 1), ("size", 1)]),
        IndexModel([("status", 1), ("file_type", 1), ("created_at", -1), ("_id", 1)]),
        IndexModel([("file_type", 1), ("_id", 1)]),
        IndexModel([("size", 1), ("_id", 1)]),
        IndexModel([("mime_type", 1), ("_id", 1)]),
        IndexModel([("detected_mime", 1), ("_id", 1)], partialFilterExpression={"detected_mime": {"$type": "string"}}),
        IndexModel([("policy_domain", 1), ("verification_status", 1), ("_id", 1)],
                   partialFilterExpression={"verification_status": "verified"}),
        IndexModel([("created_at", 1), ("_id", 1)]),
        IndexModel([("storage.bucket", 1), ("storage.key", 1), ("current", 1)]),
        IndexModel([("sha256_candidate", 1), ("_id", 1)]),
        IndexModel([("sha256", 1), ("_id", 1)], partialFilterExpression={"sha256": {"$type": "string"}}),
    ],
    "file_references": [
        IndexModel([("set_id", 1), ("field", 1), ("slot", 1)], unique=True),
        IndexModel([("file_id", 1), ("_id", 1)]),
        IndexModel([("file_id", 1), ("source.type", 1), ("_id", 1)], partialFilterExpression={"file_id": None}),
        IndexModel([("owner_id", 1), ("_id", 1)]),
        IndexModel([("set_id", 1), ("_id", 1)]),
        IndexModel([("owner_type", 1), ("owner_id", 1), ("layer", 1), ("set_id", 1), ("position", 1)]),
        IndexModel([("owner_type", 1), ("file_id", 1), ("_id", 1)]),
        IndexModel([("set_id", 1), ("role", 1), ("group_key", 1), ("position", 1)]),
        IndexModel([("archive_status", 1), ("_id", 1)]),
        IndexModel([("name_lower", 1), ("file_id", 1)]),
        IndexModel([("locator", 1), ("file_id", 1)]),
        IndexModel([("owner_type", 1), ("error", 1), ("_id", 1)], partialFilterExpression={"archive_status": "archived", "file_id": None}),
    ],
    "file_sync_heads": [
        IndexModel([("last_seen_run", 1), ("owner_type", 1)]),
        IndexModel([("owner_type", 1), ("owner_id", 1), ("layer", 1)], unique=True),
    ],
    "file_jobs": [
        IndexModel([("kind", 1), ("status", 1), ("lease_until", 1)]),
        IndexModel([("handle", 1), ("part", 1)], partialFilterExpression={"kind": "file_manifest"}),
        IndexModel([("kind", 1), ("status", 1), ("updated_at", 1)], partialFilterExpression={"kind": {"$in": ["file_ingest", "file_sync", "file_intent", "file_request"]}}),
        IndexModel([("parent_id", 1), ("kind", 1), ("_id", 1)]),
        IndexModel(
            [("parent_id", 1), ("kind", 1), ("status", 1), ("record_id", 1)],
            partialFilterExpression={"kind": "issue"},
        ),
        IndexModel([("kind", 1), ("created_at", -1)]),
        IndexModel([("kind", 1), ("owner", 1), ("created_at", -1)]),
        IndexModel(
            [("kind", 1), ("owner", 1), ("request_id", 1)],
            unique=True,
            partialFilterExpression={"request_id": {"$type": "string"}},
        ),
        IndexModel([("purge_at", 1)], expireAfterSeconds=0),
    ],
}


async def ensure_indexes(db):
    """只在显式初始化或受权写入前建立文件库的四组索引。"""
    for name, indexes in INDEXES.items():
        await db[name].create_indexes(indexes)
    await db.file_jobs.update_one(
        {"_id": SCHEMA},
        {"$setOnInsert": {"kind": "schema", "created_at": datetime.now(timezone.utc)}},
        upsert=True,
    )


def file_type(mime: str, suffix: str) -> str:
    """优先使用已有类型标记，缺失时才用扩展名辅助分类。"""
    kind = (mime or "").partition("/")[0]
    if kind in {"image", "audio", "video"}:
        return kind
    if mime == "application/pdf" or mime == "text/plain":
        return "document"
    return next((k for k, extensions in FILE_TYPES.items() if suffix in extensions.split()), "other")


def address(policy: Policy, key: str, bucket=None) -> str:
    """按稳定实例、桶和原始键索引当前版本，不依赖展示域名。"""
    return digest([policy.config.storage_id, bucket or policy.bucket, key])


def object_fields(policy: Policy, obj: dict, *, manual=False, collected=False) -> dict:
    """从 LIST 或 HEAD 提取源信息，不把对象名或 ETag 当作已核验的摘要。"""
    key = obj["Key"]
    private = manual or collected
    if (not valid_key(key) or not (key.startswith("files-private/") if private else key.startswith(policy.prefixes))
            or collected != key.startswith(PREFIX) or collected and (
                manual or not policy.config.upload_bucket
                or not re.fullmatch(PREFIX + r"allocated/[0-9a-f]{32}/[0-9a-f]{64}", key))):
        raise ValueError("对象不在计划存储范围内")
    bucket = policy.config.upload_bucket if private else policy.bucket
    name = PurePosixPath(key)
    suffix = name.suffix.lower()[1:14]
    match = CANDIDATE.fullmatch(name.name)
    candidate = match[1].lower() if match else ""
    error = ""
    if candidate and key.startswith("media_resource/") and name.parent.name != candidate[:2]:
        error = "prefix_mismatch"
    mime = str(obj.get("ContentType") or "").partition(";")[0].lower()[:120]
    storage = {
        "storage_id": policy.config.storage_id,
        "bucket": bucket,
        "key": key,
        "version_id": str(obj.get("VersionId") or ""),
        "etag": str(obj.get("ETag") or ""),
        "last_modified": obj.get("LastModified"),
        "modified_via": "head" if "ContentLength" in obj else "list",
    }
    size = obj.get("ContentLength", obj.get("Size"))
    if type(size) is not int or size < 0:
        raise ValueError("对象长度缺失")
    return {
        "locator": address(policy, key, bucket),
        "storage": storage,
        "size": size,
        "mime_type": mime,
        "extension": suffix,
        "file_type": file_type(mime, suffix),
        "sha256_candidate": candidate,
        "policy_domain": "collected_private" if collected else "manual" if manual else "legacy",
        "status": "quarantined" if error else "available",
        "error": error,
        "current": True,
        "verification_status": "metadata_checked" if "ContentLength" in obj else "unverified",
    }


def same_object(doc: dict, obj: dict) -> bool:
    """比较文件长度和双方已知的对象版本，任何漂移都阻止复用旧结论。"""
    fields = doc["storage"]
    if obj.get("ContentLength", obj.get("Size")) != doc["size"]:
        return False
    for stored, actual in (("etag", "ETag"), ("version_id", "VersionId"), ("last_modified", "LastModified")):
        left, right = fields.get(stored), obj.get(actual)
        if left and right:
            if stored == "last_modified":
                left, right = [
                    (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).replace(
                        microsecond=v.microsecond // 1000 * 1000
                    )
                    for v in (left, right)
                ]
                # LIST 可以保留毫秒，HTTP Last-Modified 只精确到秒。两次 LIST 仍比较毫秒。
                via_head = "ContentLength" in obj
                was_head = fields.get("modified_via") == "head"
                if (
                    via_head != was_head
                    and fields.get("etag")
                    and fields["etag"] == obj.get("ETag")
                    and (right if via_head else left).microsecond == 0
                ):
                    left, right = left.replace(microsecond=0), right.replace(microsecond=0)
            if left != right:
                return False
    return True


async def observe(db, policy: Policy, obj: dict, run: str, *, manual=False, collected=False) -> dict:
    """幂等登记对象。只补齐相同对象的已知信息，同键变化先冻结。

    Args:
        db: 文件库所在数据库。
        policy: 负责定位和访问的存储配置。
        obj: 带原始 Key 和大小的对象观察结果。
        run: 扫描或上传意图编号。
        manual: 使用独立手动上传域。
        collected: 使用已分配的私有采集键。
    """
    now = datetime.now(timezone.utc)
    doc = object_fields(policy, obj, manual=manual, collected=collected)
    where = {"locator": doc["locator"], "current": True}
    initial = {
        "_id": uuid4().hex,
        **doc,
        "is_orphan": False,
        "sha256": None,
        "created_at": now,
        "metadata": {},
        "first_seen_run": run,
        "origin": "telegram" if collected else "manual" if manual else "inventory",
    }
    seen = {"last_seen_run": run, "observed_at": now, "updated_at": now}
    try:
        current = await db.files.find_one_and_update(
            where,
            {"$setOnInsert": initial, "$set": seen},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError:
        current = await db.files.find_one(where)
        if not current:
            raise
    if current["_id"] == initial["_id"]:
        return current
    updates = {}
    if not same_object(current, obj):
        updates.update(
            status="quarantined",
            verification_status="mismatch",
            error="object_changed",
            observed_change=doc["storage"],
            verified_at=None,
        )
    elif current["status"] not in {"quarantined", "corrupted", "deleted"}:
        if doc["mime_type"] and not current.get("mime_type"):
            updates.update(mime_type=doc["mime_type"], file_type=doc["file_type"])
        if obj.get("VersionId") and not current["storage"].get("version_id"):
            updates["storage.version_id"] = obj["VersionId"]
        if "ContentLength" in obj and current["verification_status"] == "unverified":
            updates["verification_status"] = "metadata_checked"
        if current.get("missing_runs") or current["status"] == "missing":
            updates.update(status="available", error="", missing_runs=[])
    if updates:
        updated = await db.files.find_one_and_update(
            {
                "_id": current["_id"],
                "current": True,
                "status": current["status"],
                "verification_status": current["verification_status"],
            },
            {"$set": updates},
            return_document=ReturnDocument.AFTER,
        )
        if not updated:
            raise ValueError("对象状态已变更，需重读")
        return updated
    return current


def association(entry: dict, doc: dict | None) -> tuple[str | None, str]:
    """仅绑定可信且无冲突的对象，未找到的受管地址保留待核对状态。"""
    if entry["archive_status"] != "archived":
        return None, entry["error"]
    if not doc:
        return None, "not_in_inventory"
    if entry["version_id"] and entry["version_id"] != doc["storage"]["version_id"]:
        return None, "version_mismatch"
    expected = entry["source"]
    if expected["size"] is not None and expected["size"] != doc["size"]:
        return None, "size_mismatch"
    candidate = doc.get("sha256") or doc.get("sha256_candidate")
    if expected["sha256"] and candidate and expected["sha256"] != candidate:
        return None, "digest_mismatch"
    if doc["status"] in {"quarantined", "corrupted", "deleted"}:
        return None, "object_blocked"
    return doc["_id"], ""


async def stage(
    db, policy: Policy, layer: Layer, run: str, *, write: bool, platform="", record_id=None, manual_id=None, source_row=None
) -> tuple[dict, Counter]:
    """准备不可见的完整引用组并核对数量。

    Args:
        db: 仅写新文件集合的连接。
        policy: 存储配置。
        layer: 由权威字段提取的单层快照。
        run: 扫描批次或上传意图。
        write: 关闭时只计算可恢复的数量。
        platform: 从业务来源读取的平台。
        record_id: 历史修订的原始主键。
        manual_id: 已验证且归属本人上传的文件。
        source_row: 复核 Telegram 持久回执时使用的原记录。
    """
    bucket = policy.config.upload_bucket if manual_id else policy.bucket
    group = digest([layer.set_id, policy.config.storage_id, bucket])
    now, key = datetime.now(timezone.utc), layer.key
    locators = {item["key"]: address(policy, item["key"]) for item in layer.entries if item["key"]}
    files = (
        {
            f["locator"]: f
            async for f in db.files.find({"current": True, "locator": {"$in": list(locators.values())}})
        }
        if locators
        else {}
    )
    # 经过双次缺失核验及完整摘要验证的旧地址纠正必须在重跑时仍能复核。
    corrections = {}
    if len(locators) > len(files):
        async for ref in db.file_references.find({"set_id": group, "resolution.mode": "verified_parameters"}):
            proof = ref["resolution"]
            verified = await db.files.find_one({
                "_id": ref["file_id"], "current": True, "locator": ref["locator"],
                "status": "available", "verification_status": "verified", "sha256": proof["sha256"],
            })
            if verified:
                corrections[(ref["field"], ref["slot"], proof["prior_locator"])] = verified
    changes, expected, pending = [], {}, {}
    restored = {}
    if layer.kind in {"message", "user"} and source_row and layer.entries:
        jobs = [job async for job in db.file_jobs.find({
            "parent_id": group, "kind": "telegram_media", "status": "archived",
        })]
        if jobs:
            for job in jobs:
                cid = source_row.get("conversation_id") or job.get("avatar_cid")
                if not cid:
                    continue
                source = await db.message_sources.find_one({"_id": "telegram:" + cid})
                binding = source_binding(source or {})
                if job["binding"] != binding:
                    continue
                if layer.kind == "user":
                    from .telegram_links import avatar_records

                    if layer.owner not in await avatar_records(db, cid, binding, [source_row["user_id"]]):
                        continue
                restored[job["_id"]] = job
    counts = Counter(slots=len(layer.entries), folded=layer.folded)
    for item in layer.entries:
        locator = locators.get(item["key"])
        corrected = corrections.get((item["field"], item["slot"], locator))
        file_id, error = association(item, files.get(locator) or corrected)
        if manual_id and layer.kind == "manual":
            file_id, error = manual_id, ""
        ref_id = digest([group, item["field"], item["slot"]])[:32]
        if restored and item["archive_status"] == "metadata_only":
            key_data = {**item, "owner_type": layer.kind, "owner_id": layer.owner, "layer": layer.name}
            saved = next((j for k, j in restored.items() if k == media_key(key_data, source_row, j["binding"])), None)
            if (saved and saved["ref_id"] == ref_id and saved["fingerprint"] == item["source"]["fingerprint"]
                    and await db.files.find_one({
                        "_id": saved["file_id"], "policy_domain": "collected_private", "current": True,
                        "status": "available", "verification_status": "verified",
                        "locator": saved["locator"], "sha256": saved["sha256"],
                    }, {"_id": 1})):
                file_id, locator, error = saved["file_id"], saved["locator"], ""
                item = {**item, "archive_status": "archived", "resolution": {"mode": "telegram", "task": saved["_id"]}}
        counts[item["archive_status"]] += 1
        if file_id:
            counts["matched"] += 1
        if error:
            counts["reason_" + error] += 1
        if not write:
            continue
        data = {k: v for k, v in item.items() if k != "key"}
        data.update(
            _id=ref_id,
            owner_key=key,
            record_id=record_id,
            owner_type=layer.kind,
            owner_id=layer.owner,
            layer=layer.name,
            owner_version=layer.version,
            set_id=group,
            platform=str(platform or "")[:120],
            name_lower=item["source"]["name"].casefold(),
            file_id=file_id,
            locator=locator,
            error=error,
            provenance={"first_run": run, "rule": RULE},
            created_at=now,
            updated_at=now,
        )
        changes.append(UpdateOne({"_id": ref_id}, {"$setOnInsert": data}, upsert=True))
        expected[ref_id] = (item["field"], item["slot"], item["position"], item["source"]["fingerprint"])
        if file_id:
            pending[ref_id] = {k: data[k] for k in ("file_id", "locator", "resolution", "archive_status") if k in data}
    if changes:
        await db.file_references.bulk_write(changes, ordered=False)
        fields = {"field": 1, "slot": 1, "position": 1, "source.fingerprint": 1, "file_id": 1}
        upgrades = []
        async for ref in db.file_references.find({"set_id": group}, fields):
            slot = (ref["field"], ref["slot"], ref["position"], ref["source"]["fingerprint"])
            if expected.pop(ref["_id"], None) != slot:
                raise ValueError("引用组清单与提取结果不一致")
            if ref["file_id"] is None and ref["_id"] in pending:
                upgrades.append(
                    UpdateOne(
                        {"_id": ref["_id"], "file_id": None, "set_id": group},
                        {"$set": {**pending[ref["_id"]], "error": "", "updated_at": now}},
                    )
                )
        if expected:
            raise ValueError("候选引用组不完整")
        if upgrades:
            await db.file_references.bulk_write(upgrades, ordered=False)
    return {
        "_id": key,
        "owner_type": layer.kind,
        "owner_id": layer.owner,
        "layer": layer.name,
        "owner_version": layer.version,
        "set_id": group,
        "count": len(layer.entries),
        "rule": RULE,
        "last_seen_run": run,
        "updated_at": now,
    }, counts


async def active_counts(db, ids):
    """统计全部来源中仍与生效指针一致的引用，忽略待发布和已撤回的组。"""
    pipeline = [
        {"$match": {"file_id": {"$in": list(ids)}}},
        {"$lookup": {"from": "file_sync_heads", "localField": "owner_key", "foreignField": "_id", "as": "head"}},
        {"$unwind": "$head"},
        {"$match": {"$expr": {"$eq": ["$set_id", "$head.set_id"]}}},
        {"$group": {"_id": "$file_id", "count": {"$sum": 1}}},
    ]
    return {row["_id"]: row["count"] async for row in db.file_references.aggregate(pipeline)}


async def mark_orphans(db, files, counts, now):
    """只标记受管原件，给新上传留出入库时间；再次关联后清除标记。

    Args:
        db: 目录库。
        files: 已限制存储范围的文件编号和记录。
        counts: 包含全部来源和层的有效引用计数。
        now: 本轮对账时间。
    """
    changes = {True: [], False: []}
    for key, row in files.items():
        if row["policy_domain"] != "legacy" or not row["current"]:
            continue
        stale = row["created_at"].replace(tzinfo=timezone.utc) <= now - timedelta(minutes=15)
        orphan = key not in counts and stale and row["status"] == "available"
        if row.get("is_orphan") != orphan:
            changes[orphan].append(key)
    for value, ids in changes.items():
        if ids:
            where = {"_id": {"$in": ids}, "current": True, "policy_domain": "legacy"}
            if value:
                where["status"] = "available"
            await db.files.update_many(where, {"$set": {"is_orphan": value}})
    return sum(map(len, changes.values()))


async def publish(db, candidate: dict, previous: dict | None) -> str:
    """用代次条件切换单一可见指针，保留可以按原批次撤销的发布意图。

    Args:
        db: 当前文件目录。
        candidate: 来源已复查且已完整写入的候选组。
        previous: 提取前观察到的指针，首次发布为空。
    """
    key, run = candidate["_id"], candidate["last_seen_run"]
    if previous and previous.get("set_id") == candidate["set_id"]:
        if previous.get("last_seen_run") == run:
            await db.file_jobs.update_one(
                {"_id": previous["receipt"], "status": "prepared"},
                {"$set": {"status": "committed"}},
            )
        return "unchanged"
    generation = (previous or {}).get("generation", 0)
    receipt = "publish:" + digest([run, key, generation, candidate["set_id"]])
    head = {**candidate, "generation": generation + 1, "receipt": receipt}
    await db.file_jobs.update_one(
        {"_id": receipt},
        {
            "$setOnInsert": {
                "kind": "publish",
                "parent_id": run,
                "previous": previous,
                "owner_key": key,
                "set_id": head["set_id"],
                "generation": generation + 1,
                "created_at": candidate["updated_at"],
                "status": "prepared",
            }
        },
        upsert=True,
    )
    if previous:
        result = await db.file_sync_heads.replace_one({"_id": key, "generation": generation}, head)
        applied = result.matched_count == 1
    else:
        try:
            await db.file_sync_heads.insert_one(head)
            applied = True
        except DuplicateKeyError:
            applied = False
    if not applied:
        active = await db.file_sync_heads.find_one({"_id": key})
        applied = (active or {}).get("receipt") == receipt
    await db.file_jobs.update_one({"_id": receipt}, {"$set": {"status": "committed" if applied else "superseded"}})
    return "published" if applied else "superseded"


async def withdraw(db, receipt: dict, run: str, *, restore: bool) -> bool:
    """仅撤销仍是指定代次的指针。不可验证的旧来源保留不可见的撤回标记。"""
    check = {"_id": receipt["owner_key"], "receipt": receipt["_id"], "generation": receipt["generation"]}
    original = receipt.get("previous")
    if restore and original:
        replacement = dict(original)
    else:
        current = await db.file_sync_heads.find_one(check)
        if not current:
            return False
        replacement = {**current, "set_id": None, "owner_version": None, "count": 0}
    replacement.update(
        generation=receipt["generation"] + 1,
        last_seen_run=run,
        updated_at=datetime.now(timezone.utc),
        receipt="withdraw:" + run,
    )
    changed = await db.file_sync_heads.replace_one(check, replacement)
    return changed.matched_count == 1
