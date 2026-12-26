"""离线派生预览。原件独立保留，预览只可在重新验证源引用和当前对象版本后使用。"""

import asyncio
from collections import Counter
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
from importlib.util import find_spec
import os
from pathlib import Path
import re
import subprocess
import sys
from time import monotonic
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError
import filetype
from PIL import Image
from pymongo import ReturnDocument
from pymongo.errors import PyMongoError

from .catalog import object_fields, same_object
from .policy import digest
from .storage import IMAGES, checked_get, image_data, object_args, put_private

SOURCE_LIMIT = 12 * 1024**2
OUTPUT_LIMIT = 2 * 1024**2
RECIPE = {"version": 1, "image": [400, 300], "pdf_first_page": 1440, "format": "jpeg", "quality": 82}


def preview_id(policy, source):
    """限定处理参数、目标私有域和来源版本。版本变化后不再使用旧的派生物。"""
    loc = source["storage"]
    return digest([
        RECIPE, policy.config.upload_bucket, source["_id"], source["locator"], source["size"],
        source["sha256"], loc.get("etag"), loc.get("version_id"), source.get("detected_mime"),
    ])[:32]


async def read_limited(response, size):
    """流式读取到声明的长度，防止分块读取截断或无界增长。"""
    chunked = bytearray()
    async with response["Body"]:
        if response.get("ContentLength") != size:
            raise ValueError("读取对象长度不一致")
        while len(chunked) <= size:
            chunk = await response["Body"].read(min(262144, size + 1 - len(chunked)))
            if not chunk:
                break
            chunked.extend(chunk)
    if len(chunked) != size:
        raise ValueError("读取对象字节数不符")
    return bytes(chunked)


async def read_jpeg(client, policy, uid, key, size, checksum, *, throttle=None):
    """仅按程序生成的私有键读取并核验完整字节，禁止返回其他内容类型。"""
    if not 0 < size <= OUTPUT_LIMIT or not re.fullmatch("[a-f0-9]{32}", uid):
        raise ValueError("派生位置不合法")
    if not re.fullmatch(r"files-private/derived/(?:allocated/[0-9a-f]{32}/)?" + uid + r"\.jpg", key):
        raise ValueError("预览键与来源不符")
    target = {"Bucket": policy.config.upload_bucket, "Key": key}
    if throttle:
        await throttle()
    head = await client.head_object(**target)
    if head.get("ContentLength") != size or not head.get("ETag"):
        raise ValueError("预览对象发生变化")
    if throttle:
        await throttle()
    response = await checked_get(client, target, head, raw_if_match=policy.config.raw_if_match)
    body = await read_limited(response, size)
    if sha256(body).hexdigest() != checksum or filetype.guess_mime(body) != "image/jpeg":
        raise ValueError("派生文件与核验记录不符")
    return body, {**head, "Key": target["Key"]}


async def cached_preview(db, client, policy, source):
    """必须先通过原业务权限、引用和原件 HEAD 检查。缓存故障不扩大原件读取能力。"""
    if not (
        policy.config.derived_previews and policy.config.upload_bucket and source.get("preview_id")
        and source.get("sha256") and source["verification_status"] == "verified"
        and source["status"] == "available" and source["current"]
        and source["preview_id"] == preview_id(policy, source)
    ):
        return None
    try:
        asset = await db.files.find_one({
            "_id": source["preview_id"], "policy_domain": "derived", "source_id": source["_id"],
            "current": True, "status": "available", "verification_status": "verified",
        })
        if asset:
            body, head = await read_jpeg(
                client, policy, asset["_id"], asset["storage"]["key"], asset["size"], asset["sha256"]
            )
            if same_object(asset, head):
                return body
    except (ValueError, KeyError, ClientError, BotoCoreError, PyMongoError, OSError):
        return None
    return None


async def derive(db, client, policy, args):
    """用固定的对象清单及字节上限生成图片缩略图和 PDF 的静态首页。只允许命令行执行。

    Args:
        db: 目录数据库，不访问正文集合。
        client: 已绑定的受管存储。
        policy: 明确的源前缀、独立私有桶和开关。
        args: 单一前缀、可选文件 ID、上限和对应试算指纹。
    """
    write = args.mode == "apply"
    if write and not (policy.config.derived_previews and policy.config.upload_bucket):
        raise ValueError("必须启用私有派生预览并配置独立桶")
    private = args.prefix == "files-private/telegram/"
    if (args.prefix not in policy.prefixes and not private or not 1 <= args.max_objects <= 1000
            or not 1 <= args.max_bytes <= 1024**3 or not 1 <= args.seconds <= 3600):
        raise ValueError("必须指定已登记前缀、1 至 1000 个对象、最多 1 GiB 和 3600 秒的预算")
    if len(args.ids) > 1000 or any(not re.fullmatch("[0-9a-f]{32}", value) for value in args.ids):
        raise ValueError("无效的文件编号")
    query = {
        "current": True, "policy_domain": "collected_private" if private else "legacy",
        "status": "available", "verification_status": "verified",
        "storage.bucket": policy.config.upload_bucket if private else policy.bucket, "storage.storage_id": policy.config.storage_id,
        "storage.key": {"$regex": "^" + re.escape(args.prefix)},
        "size": {"$gt": 0, "$lte": SOURCE_LIMIT}, "sha256": {"$type": "string"},
        "detected_mime": {"$in": [*IMAGES, "application/pdf"]},
    }
    if args.ids:
        query["_id"] = {"$in": args.ids}
    else:
        query["preview_id"] = {"$exists": False}
    docs = await db.files.find(query).sort("_id", 1).limit(args.max_objects).to_list(args.max_objects)
    ids = [preview_id(policy, item) for item in docs]
    plan = digest([args.prefix, args.ids, args.max_objects, args.max_bytes, args.seconds, policy.config.create_mode, ids])
    if write and args.plan != plan:
        raise ValueError("来源或派生计划发生变化，须重新试算")
    started = datetime.now(timezone.utc)
    run = uuid4().hex
    stop = monotonic() + args.seconds
    counts = Counter(selected=len(docs))

    async def throttle():
        """每次读取或写入前复核任务窗口并限速。"""
        await asyncio.sleep(1 / policy.config.requests_per_second)
        if monotonic() >= stop:
            raise TimeoutError

    for doc, uid in zip(docs, ids, strict=True):
        if monotonic() >= stop:
            counts["timed_out"] += 1
            break
        if doc.get("detected_mime") == "application/pdf" and find_spec("pymupdf") is None:
            counts["renderer_unavailable"] += 1
            continue
        if doc.get("preview_id") == uid:
            counts["reused"] += 1
            continue
        if counts["source_bytes"] + doc["size"] > args.max_bytes:
            counts["over_budget"] += 1
            continue
        counts["source_bytes"] += doc["size"]
        if not write:
            continue
        record = "derive:" + uid
        await db.file_jobs.update_one({"_id": record}, {"$setOnInsert": {
            "kind": "derived_preview", "source_id": doc["_id"], "plan_id": plan,
            "status": "prepared", "created_at": started, "updated_at": started, "recipe": RECIPE,
        }}, upsert=True)
        guard = {"_id": record, "source_id": doc["_id"], "kind": "derived_preview"}
        now = datetime.now(timezone.utc)
        job = await db.file_jobs.find_one_and_update(
            {**guard, "$or": [{"lease_until": {"$exists": False}}, {"lease_until": {"$lte": now}}]},
            {"$set": {"lease": run, "lease_until": now + timedelta(minutes=5)}},
            return_document=ReturnDocument.AFTER,
        )
        if not job:
            counts["busy"] += 1
            continue
        guard["lease"] = run
        outcome = "review"
        try:
            target = object_args(doc, policy)
            await throttle()
            head = await client.head_object(**target)
            if not same_object(doc, head) or not head.get("ETag"):
                raise ValueError("原件发生变化")
            await throttle()
            response = await checked_get(client, target, head, raw_if_match=policy.config.raw_if_match)
            data = await read_limited(response, doc["size"])
            if sha256(data).hexdigest() != doc["sha256"]:
                raise ValueError("原件摘要不一致")
            if doc["detected_mime"] == "application/pdf":
                proc = await asyncio.to_thread(
                    subprocess.run, [sys.executable, "-I", "-B", str(Path(__file__).with_name("render_preview.py"))],
                    input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=10,
                    env={k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "LANG") if k in os.environ},
                )
                jpeg = proc.stdout
            else:
                jpeg = await asyncio.to_thread(image_data, BytesIO(data), thumbnail=True)
            if not 0 < len(jpeg) <= OUTPUT_LIMIT or filetype.guess_mime(jpeg) != "image/jpeg":
                raise ValueError("派生预览无效")
            checksum = sha256(jpeg).hexdigest()
            key = job.get("key")
            if not key:
                area = f"allocated/{uuid4().hex}/" if policy.config.create_mode == "reserved" else ""
                key = f"files-private/derived/{area}{uid}.jpg"
            if not (await db.file_jobs.update_one(guard, {"$set": {"key": key}})).matched_count:
                raise ValueError("派生预览的写入授权已失效")
            await throttle()
            await put_private(client, policy, key, BytesIO(jpeg), len(jpeg), "image/jpeg")
            _, current = await read_jpeg(client, policy, uid, key, len(jpeg), checksum, throttle=throttle)
            await throttle()
            if not same_object(doc, await client.head_object(**target)):
                raise ValueError("生成期间原件发生变化")
            now = datetime.now(timezone.utc)
            asset = {
                **object_fields(policy, current, manual=True), "source_id": doc["_id"], "policy_domain": "derived",
                "is_orphan": False,
                "sha256": checksum, "detected_mime": "image/jpeg", "verification_status": "verified",
                "recipe": RECIPE, "origin": "derived", "created_at": now, "updated_at": now,
                "observed_at": now, "verified_at": now,
            }
            await db.files.update_one(
                {"_id": uid, "source_id": doc["_id"], "policy_domain": "derived", "status": "available",
                 "current": True, "sha256": checksum},
                {"$setOnInsert": asset}, upsert=True,
            )
            linked = await db.files.update_one(
                {"_id": doc["_id"], "storage": doc["storage"], "current": True,
                 "sha256": doc["sha256"], "verification_status": "verified", "status": "available"},
                {"$set": {"preview_id": uid}},
            )
            if linked.matched_count:
                outcome = "published"
                counts["derived_bytes"] += len(jpeg)
        except (KeyError, ClientError, BotoCoreError, ValueError, OSError, SyntaxError,
                subprocess.SubprocessError, Image.DecompressionBombError):
            outcome = "review"
        counts[outcome] += 1
        await db.file_jobs.update_one(guard, {"$set": {
            "status": outcome, "last_seen_run": run, "updated_at": datetime.now(timezone.utc),
        }, "$unset": {"lease_until": "", "lease": ""}})
    partial = any(counts[k] for k in ("busy", "over_budget", "timed_out", "review", "renderer_unavailable"))
    return {"status": "partial" if partial else "succeeded",
            "mode": args.mode, "id": run if write else None, "plan": plan, "counters": dict(counts)}
