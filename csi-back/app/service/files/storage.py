"""受限的 S3 访问。目录扫描永远不下载原站内容或删除对象。"""

import asyncio
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import re
from struct import error as StructError

from botocore.config import Config
from botocore.exceptions import ClientError
import filetype
from PIL import Image, UnidentifiedImageError

from .catalog import file_type, observe, same_object
from .policy import Policy, valid_key
from .probe import MAX_IMAGE_PIXELS, media_metadata

BLOCK = 256 * 1024
IMAGES = {"image/jpeg", "image/png", "image/webp", "image/gif", "image/bmp"}
PLAYABLE = {
    "video/mp4",
    "video/webm",
    "video/quicktime",
    "audio/mpeg",
    "audio/ogg",
    "audio/wav",
    "audio/x-wav",
    "audio/mp4",
    "audio/flac",
}
ALLOWED_UPLOAD = (
    IMAGES | PLAYABLE | {"application/pdf", "application/zip", "text/plain"}
)


def object_args(doc: dict, policy: Policy) -> dict:
    """从目录恢复绑定范围，拒绝来自旧环境、私有分析区和未获准的存储定位。"""
    storage = doc["storage"]
    bucket, key = storage["bucket"], storage["key"]
    legacy = (
        doc["policy_domain"] == "legacy"
        and bucket == policy.bucket
        and key.startswith(policy.prefixes)
    )
    manual = (
        doc["policy_domain"] == "manual"
        and bucket == policy.config.upload_bucket
        and key.startswith("files-private/")
        and not key.startswith("files-private/telegram/")
    )
    collected = (doc["policy_domain"] == "collected_private" and bucket == policy.config.upload_bucket
                 and re.fullmatch(r"files-private/telegram/allocated/[0-9a-f]{32}/[0-9a-f]{64}", key))
    if (
        not (legacy or manual or collected)
        or not valid_key(key)
        or policy.config.storage_id != storage["storage_id"]
    ):
        raise ValueError("存储身份超出允许范围")
    args = {"Bucket": bucket, "Key": key}
    if storage.get("version_id"):
        args["VersionId"] = storage["version_id"]
    return args


def range_spec(value: str | None, size: int) -> tuple[int, int]:
    """按实际长度验证单段范围，支持续读与尾段读取。"""
    if not value:
        return 0, size - 1
    match = re.fullmatch(r"bytes=(\d{0,19})-(\d{0,19})", value.strip())
    if not match or not any(match.groups()) or not size:
        raise ValueError("范围无效")
    start, end = match.groups()
    if not start:
        start = max(0, size - int(end))
        end = ""
    first, last = int(start), min(int(end), size - 1) if end else size - 1
    if first > last:
        raise ValueError("范围超出文件大小")
    return first, last


def image_data(stream, *, thumbnail=False, partial=False) -> dict | bytes:
    """限制图片分辨率，解析尺寸或生成不含原始元信息的缩略图。"""
    try:
        with Image.open(stream, formats=("JPEG", "PNG", "GIF", "WEBP", "BMP")) as image:
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise ValueError("图片尺寸超限")
            if thumbnail:
                image.thumbnail((400, 300))
                output = BytesIO()
                image.convert("RGB").save(output, format="JPEG", quality=82)
                return output.getvalue()
            info = {"width": image.width, "height": image.height}
            # GIF 的 is_animated 会定位下一帧，截断的头部样本不能用于推断动画状态。
            if not partial:
                info["animated"] = bool(getattr(image, "is_animated", False))
                image.verify()
            return info
    except (IndexError, EOFError, StructError, OverflowError, ZeroDivisionError) as exc:
        raise ValueError("图片头或帧数据不完整") from exc


def private_write_options(policy: Policy) -> dict:
    """仅在兼容写入时禁止客户端自动重发，交由上传意图先查空再恢复。"""
    if policy.config.create_mode == "reserved":
        return {"config": Config(retries={"total_max_attempts": 1})}
    return {}


async def put_private(client, policy, key, stream, size, mime):
    """向当前任务已持有的私有键写入一次，重放由调用方回读验证。

    Args:
        client: 既有异步对象客户端。
        policy: 只允许专用私有桶。
        key: 在当前上传或派生任务中持久化的键。
        stream: 已回到起点的临时内容。
        size: 本次实际字节数。
        mime: 经检测的文件类型。
    """
    bucket = policy.config.upload_bucket
    if not bucket or bucket == policy.bucket or not key.startswith("files-private/") or not valid_key(key):
        raise ValueError("目标不在私有文件域")
    target = {"Bucket": bucket, "Key": key}
    condition = {"IfNoneMatch": "*"}
    if policy.config.create_mode == "reserved":
        if not re.fullmatch(
            r"files-private/(?:(?:telegram|[0-9a-f]{32})/allocated/[0-9a-f]{32}/[0-9a-f]{64}|derived/allocated/[0-9a-f]{32}/[0-9a-f]{32}\.jpg)",
            key,
        ):
            raise ValueError("私有文件写入缺少独立分配的路径")
        try:
            await client.head_object(**target)
        except ClientError as exc:
            if str(exc.response.get("Error", {}).get("Code")) not in {"404", "NotFound", "NoSuchKey"}:
                raise
        else:
            if key.startswith("files-private/telegram/"):
                raise ValueError("私有采集对象键已存在，禁止覆盖")
            return
        condition = {}
    try:
        await client.put_object(
            **target, Body=stream, ContentLength=size, ContentType=mime,
            ContentDisposition="attachment", **condition,
        )
    except ClientError as exc:
        if key.startswith("files-private/telegram/") or str(exc.response.get("Error", {}).get("Code")) not in {"412", "PreconditionFailed"}:
            raise


async def checked_get(
    client, args: dict, head: dict, *, raw_if_match=False, **kwargs
) -> dict:
    """绑定 HEAD 的版本和 ETag，未返回版本号的兼容存储须保持相同对象头。

    Args:
        client: 当前存储客户端。
        args: 经授权的桶、键、可选版本和范围。
        head: 读取前的对象头。
        raw_if_match: 是否采用存储端要求的无引号 ETag。
        kwargs: 由服务端计算的读取范围。
    """
    tag = head["ETag"]
    request = {**args, **kwargs}
    if head.get("VersionId") and head["VersionId"] != "null":
        request["VersionId"] = head["VersionId"]
    if raw_if_match:
        if not re.fullmatch(r'"[A-Za-z0-9_.-]+"|[A-Za-z0-9_.-]+', tag):
            raise ValueError("对象条件标签不可用")
        tag = tag.strip('"')
    response = await client.get_object(**request, IfMatch=tag)
    if (
        (raw_if_match and not response.get("ETag"))
        or any(
            response.get(k) is not None and response[k] != head.get(k)
            for k in ("ETag", "VersionId", "LastModified")
        )
        or (raw_if_match and response.get("LastModified") != head.get("LastModified"))
        or (
            response.get("ContentRange")
            and response["ContentRange"]
            != f"bytes {request.get('Range', '')[6:]}/{head['ContentLength']}"
        )
    ):
        async with response["Body"]:
            raise ValueError("对象内容与已经核验的版本不一致")
    return response


async def streamed_digest(
    client, args: dict, head: dict, *, throttle=None, raw_if_match=False
) -> tuple[str, str, dict]:
    """在指定对象版本内按块核验长度和摘要，限制元信息探测读取量。

    Args:
        client: 异步对象客户端。
        args: 经服务端解析的对象定位。
        head: 读取前的对象头。
        throttle: 后台任务对每次对象请求单独限速。
        raw_if_match: 当前实例的 ETag 条件格式。
    """
    expected = head["ContentLength"]
    if throttle:
        await throttle()
    response = await checked_get(client, args, head, raw_if_match=raw_if_match)
    total, h, sample, tail = 0, sha256(), bytearray(), b""
    body = response["Body"]
    window = BLOCK
    async with body:
        while chunk := await body.read(window):
            total += len(chunk)
            if total > expected:
                raise ValueError("读取期间对象发生变化")
            h.update(chunk)
            # 影片的 moov 可能位于任一端。仅在文件头出现 ftyp 时扩大保留窗口。
            if len(sample) < 8 and (sample + chunk[:8])[4:8] == b"ftyp":
                window = 2 * BLOCK
            if len(sample) < window:
                sample.extend(chunk[: window - len(sample)])
            if expected > window:
                tail = chunk if len(chunk) == window else (tail + chunk)[-window:]
    if total != expected:
        raise ValueError("读取字节数不完整")
    if throttle:
        await throttle()
    after = await client.head_object(**args)
    if any(
        head.get(k) != after.get(k)
        for k in ("ContentLength", "ETag", "LastModified", "VersionId")
    ):
        raise ValueError("读取期间对象版本已改变")
    detected = filetype.guess_mime(bytes(sample)) or ""
    info = {}
    if detected in IMAGES and not (detected == "image/webp" and total > len(sample)):
        try:
            info = await asyncio.to_thread(
                image_data, BytesIO(sample), partial=total > len(sample)
            )
        except (
            OSError,
            SyntaxError,
            ValueError,
            Image.DecompressionBombError,
            UnidentifiedImageError,
        ):
            pass
    elif detected:
        try:
            info = await asyncio.to_thread(
                media_metadata, detected, bytes(sample), tail if total > len(sample) else b"", total
            )
        except Exception:
            # 容器损坏或超出探测窗口时保留已核验的摘要，技术字段留空。
            info = {}
    if info:
        info["probe_version"] = 1
    return h.hexdigest(), detected, info


async def verify_object(
    db,
    client,
    policy: Policy,
    row: dict,
    run: str,
    *,
    write: bool,
    binary: bool,
    throttle=None,
) -> str:
    """处理核验结果，只在两次独立核查均确认不存在后标记丢失。

    Args:
        db: 目录数据库。
        client: 只读存储连接。
        policy: 受控存储身份。
        row: 当前对象版本。
        run: 核验任务编号。
        write: 试算关闭写入。
        binary: 是否在明确的字节限额内读取原文。
        throttle: 后台核验的速率和租约控制器。
    """
    args = object_args(row, policy)
    match = {
        "_id": row["_id"],
        "current": True,
        "status": row["status"],
        "observed_at": row["observed_at"],
    }
    try:
        head = await client.head_object(**args)
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code not in ("NoSuchKey", "NoSuchVersion", "404", "NotFound"):
            return "cannot_confirm"
        # 只有已能列举相同前缀且一个精确键也未找到时才接受负结论。
        if throttle:
            await throttle()
        check = await client.list_objects_v2(
            Bucket=args["Bucket"], Prefix=args["Key"], MaxKeys=1
        )
        if (
            "IsTruncated" not in check
            or not check.get("Contents")
            and check["IsTruncated"]
        ):
            return "cannot_confirm"
        if any(x["Key"] == args["Key"] for x in check.get("Contents", [])):
            return "cannot_confirm"
        runs = list(dict.fromkeys([*row.get("missing_runs", []), run]))[-2:]
        update = {"missing_runs": runs, "error": "not_found"}
        if len(runs) >= 2:
            update["status"] = "missing"
        if write:
            await db.files.update_one(match, {"$set": update})
        return "missing" if len(runs) >= 2 else "missing_suspected"
    if not same_object(row, head):
        if write:
            await observe(db, policy, {**head, "Key": args["Key"]}, run,
                          collected=row["policy_domain"] == "collected_private", manual=row["policy_domain"] == "manual")
        return "object_changed"
    if not binary:
        if write:
            await observe(db, policy, {**head, "Key": args["Key"]}, run,
                          collected=row["policy_domain"] == "collected_private", manual=row["policy_domain"] == "manual")
        return "metadata_checked"
    actual, mime, info = await streamed_digest(
        client, args, head, throttle=throttle, raw_if_match=policy.config.raw_if_match
    )
    expected = row.get("sha256") or row["sha256_candidate"]
    now = datetime.now(timezone.utc)
    update = {"updated_at": now, "observed_at": now, "last_seen_run": run}
    for key, field in (
        ("VersionId", "version_id"),
        ("ETag", "etag"),
        ("LastModified", "last_modified"),
    ):
        if head.get(key):
            update["storage." + field] = head[key]
    if head.get("LastModified"):
        update["storage.modified_via"] = "head"
    if expected and expected != actual:
        update.update(
            status="corrupted", verification_status="mismatch", error="digest_mismatch"
        )
    else:
        update.update(
            sha256=actual,
            metadata=info,
            verification_status="verified",
            verified_at=now,
            status="available",
            missing_runs=[],
            error="",
        )
        if mime:
            update.update(
                detected_mime=mime, file_type=file_type(mime, row["extension"])
            )
    if write:
        result = await db.files.update_one(match, {"$set": update})
        if not result.matched_count:
            return "stale"
    return update["verification_status"]
