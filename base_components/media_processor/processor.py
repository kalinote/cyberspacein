"""处理净化正文、独立封面和结构化附件，共用归档预算和 SDK 登记。"""

from __future__ import annotations

import base64
import hashlib
import logging
import math
import os
import re
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from copy import deepcopy
from io import BytesIO
from tempfile import SpooledTemporaryFile
from typing import Callable
from urllib.parse import urldefrag, urljoin, urlsplit

import boto3
import requests
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from csi_base_component_sdk.files import CONTROL, FileProtocolError, fingerprint
from html_media import BodyMedia, OutputMedia

logger = logging.getLogger(__name__)


class MediaError(Exception):
    """携带可供下游判断和重试的媒体处理错误。"""

    def __init__(
        self, code: str, message: str, retryable: bool = False, status: str = "failed"
    ):
        """记录错误码、中文说明、可重试性及结果状态。"""
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.status = status


def parse_size(value: int | str) -> int:
    """将正整数字节数或带 K、M、G 单位的字符串转换为字节数。"""
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([KMG]?)(?:I?B)?\s*", str(value), re.I)
    if not match:
        raise ValueError("大小限制必须是正数字节数或带 K、M、G 单位的字符串")
    size = int(
        float(match[1]) * 1024 ** {"": 0, "K": 1, "M": 2, "G": 3}[match[2].upper()]
    )
    if not 0 < size <= 5 * 1024**3:
        raise ValueError("大小限制必须大于 0 且不超过 5 GiB")
    return size


class MediaProcessor:
    """下载媒体直链并归档到 S3 兼容存储，保留逐项处理结果。"""

    def __init__(self, config: dict):
        """校验处理配置并准备线程池，存储客户端在遇到媒体时初始化。

        Args:
            config: 下载限制、并发数、失败策略及可选请求头和代理。

        Raises:
            ValueError: 配置类型或取值无效。
        """
        self.max_workers = config.get("max_workers", 4)
        self.max_resources = config.get("max_resources", 100)
        self.max_retries = config.get("max_retries", 1)
        for name, value, lower, upper in (
            ("max_workers", self.max_workers, 1, 16),
            ("max_resources", self.max_resources, 1, 1000),
            ("max_retries", self.max_retries, 0, 5),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or not lower <= value <= upper
            ):
                raise ValueError(f"{name} 必须是 {lower} 到 {upper} 之间的整数")
        self.size_limit = parse_size(config.get("download_size_limit", "50M"))
        self.total_size_limit = parse_size(config.get("total_size_limit", "200M"))
        self.timeout = float(config.get("media_timeout_seconds", 600))
        self.connect_timeout = float(config.get("connect_timeout_seconds", 10))
        self.read_timeout = float(config.get("read_timeout_seconds", 15))
        if any(
            not math.isfinite(value) or value <= 0
            for value in (self.timeout, self.connect_timeout, self.read_timeout)
        ):
            raise ValueError("处理预算及连接、读取超时必须是有限正数")
        self.failure_policy = config.get("failure_policy", "continue")
        if self.failure_policy not in ("continue", "fail"):
            raise ValueError("failure_policy 只支持 continue 或 fail")
        self.headers = config.get("download_headers") or {}
        if not isinstance(self.headers, dict) or any(
            not isinstance(key, str) or not isinstance(value, str)
            for key, value in self.headers.items()
        ):
            raise ValueError("download_headers 必须是字符串键值对象")
        self.headers = requests.structures.CaseInsensitiveDict(self.headers)
        self.headers.setdefault("User-Agent", "CSI-MediaProcessor/1.0")
        self.proxy = config.get("proxy_url") or os.getenv("DOWNLOAD_PROXY")
        if self.proxy and not isinstance(self.proxy, str):
            raise ValueError("proxy_url 必须是字符串")
        self.prefix = config.get("object_prefix", "media_resource")
        if not isinstance(self.prefix, str) or not re.fullmatch(
            r"[\w-]+(?:/[\w-]+)*", self.prefix
        ):
            raise ValueError(
                "object_prefix 只能包含字母、数字、下划线、短横线和路径分隔符"
            )
        self.enabled = set()
        for option, layer in (("process_html", "collected_html"), ("process_cover", "cover"),
                              ("process_attachments", "attachments")):
            if not isinstance(config.get(option, True), bool):
                raise ValueError(f"{option} 必须是布尔值")
            if config.get(option, True):
                self.enabled.add(layer)
        self.base_field = config.get("base_url_field", "url")
        if not isinstance(self.base_field, str):
            raise ValueError("base_url_field 必须是字符串")
        self.origins = ()
        self.client = None
        self.bucket = ""
        self.base_url = ""
        self.stop = threading.Event()
        self.executor = ThreadPoolExecutor(
            max_workers=self.max_workers, thread_name_prefix="媒体处理"
        )

    def _check_budget(self, budget: dict) -> float:
        """检查取消标记和软时间预算，返回当前剩余秒数。"""
        if self.stop.is_set():
            raise MediaError("cancelled", "媒体处理已取消", True)
        remaining = budget["deadline"] - time.monotonic()
        if remaining <= 0:
            raise MediaError("timeout", "单条数据的媒体处理时间预算已耗尽", True)
        return remaining

    def _archive(
        self, source_url: str, previous: dict, referer: str | None, budget: dict
    ) -> dict:
        """处理一个源地址，执行有限重试并返回不含平台元数据的结果。

        Args:
            source_url: 原始媒体直链。
            previous: 上次处理结果，用于验证已归档对象并跳过重新下载。
            referer: 可选的来源页面地址。
            budget: 同一条数据共享的时间、累计下载大小与锁。

        Returns:
            包含状态、归档信息或结构化错误的字典。
        """
        attempts = 0
        inline = source_url.lower().startswith("data:")
        try:
            parsed = urlsplit(source_url)
            if not inline and (
                parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
            ):
                raise ValueError
            parsed.port
        except ValueError:
            error = MediaError("invalid_url", "媒体地址必须是无内嵌凭据的 HTTP 或 HTTPS 地址")
        else:
            for attempts in range(1, self.max_retries + 2):
                try:
                    self._check_budget(budget)
                    if parsed.path.lower().endswith((".m3u8", ".m3u", ".mpd")):
                        raise MediaError("unsupported_stream", "暂不支持分片媒体，请提供文件直链", status="skipped")
                    local = next((origin for origin in self.origins if source_url.startswith(origin + "/")), None)
                    key = source_url[len(local) + 1:].split("?", 1)[0] if local else previous.get("storage_key")
                    if local or (previous.get("status") == "stored" and isinstance(key, str)
                                 and previous.get("stored_url") == f"{self.base_url}/{key}"):
                        # 对已托管地址只检查对象头，避免将存储服务当成外部下载源。
                        match = re.fullmatch(
                            rf"(content_resource|{re.escape(self.prefix)})/(?:allocated/[0-9a-f]{{32}}/)?"
                            r"(?:([0-9a-f]{2})/)?([0-9a-f]{64})(\.[A-Za-z0-9]{1,12})?", key,
                        )
                        valid = match and (
                            (match[1] == "content_resource" and not match[2])
                            or (match[1] == self.prefix and match[2] == match[3][:2] and not match[4])
                        )
                        if valid and (local or previous.get("sha256") == match[3]):
                            try:
                                meta = self.client.head_object(Bucket=self.bucket, Key=key)
                            except ClientError as exc:
                                if str(exc.response.get("Error", {}).get("Code")) not in ("404", "NoSuchKey", "NotFound"):
                                    raise
                                if local:
                                    raise MediaError("missing_object", "原归档对象不存在") from None
                            else:
                                return {
                                    "status": "stored", "stored_url": source_url if local else previous["stored_url"],
                                    "sha256": match[3], "storage_key": key, "size": meta["ContentLength"],
                                    "content_type": meta.get("ContentType", "application/octet-stream"),
                                    "attempts": attempts, "error": None,
                                }
                        elif local:
                            raise MediaError("unknown_key", "保留既有存储地址，等待文件库核验", status="skipped")
                    if inline:
                        header, _, raw = source_url.partition(",")
                        if not re.fullmatch(r"data:image/(?:png|jpe?g|gif|webp|avif)(?:;charset=[\w-]+)?;base64", header, re.I):
                            raise MediaError("invalid_inline", "只支持内联位图", status="skipped")
                        encoded = "".join(raw.split())
                        if len(encoded) > 4 * ((self.size_limit + 2) // 3):
                            raise MediaError("size_limit", "内联图片超过单文件限制")
                        try:
                            value = base64.b64decode(encoded, altchars=b"-_", validate=True)
                        except ValueError:
                            raise MediaError("invalid_inline", "内联图片编码无效") from None
                        size = len(value)
                        if not size or size > self.size_limit:
                            raise MediaError("size_limit", "内联图片为空或超过单文件限制")
                        mime = header[5:].split(";")[0].lower()
                        valid = (
                            (mime == "image/png" and value.startswith(b"\x89PNG\r\n\x1a\n"))
                            or (mime in ("image/jpeg", "image/jpg") and value.startswith(b"\xff\xd8\xff"))
                            or (mime == "image/gif" and value.startswith((b"GIF87a", b"GIF89a")))
                            or (mime == "image/webp" and value.startswith(b"RIFF") and value[8:12] == b"WEBP")
                            or (mime == "image/avif" and value[4:12] in (b"ftypavif", b"ftypavis"))
                        )
                        if not valid:
                            raise MediaError("invalid_inline", "内联图片与声明的格式不符")
                        with budget["lock"]:
                            budget["downloaded"] += size
                            budget["inline"] += size
                            if budget["downloaded"] > self.total_size_limit or budget["inline"] > 100 * 1024**2:
                                raise MediaError("total_size_limit", "内联图片累计大小超过限制")
                        result = self._store(source_url, budget, BytesIO(value), size, hashlib.sha256(value).hexdigest(),
                                             mime, value[:1024])
                    else:
                        result = self._download_and_upload(source_url, referer, budget)
                    result.update(status="stored", attempts=attempts, error=None)
                    return result
                except MediaError as exc:
                    error = exc
                except requests.Timeout:
                    error = MediaError(
                        "download_timeout", "媒体下载连接或读取超时", True
                    )
                except requests.RequestException:
                    error = MediaError("download_error", "媒体下载请求失败", True)
                except ClientError as exc:
                    status = exc.response.get("ResponseMetadata", {}).get(
                        "HTTPStatusCode", 0
                    )
                    error = MediaError(
                        "storage_error",
                        "对象存储请求失败",
                        status in (408, 429) or status >= 500,
                    )
                except BotoCoreError:
                    error = MediaError("storage_error", "对象存储连接或上传失败", True)
                except OSError:
                    error = MediaError("local_io_error", "媒体临时文件读写失败")
                if not error.retryable or attempts > self.max_retries:
                    break
                self.stop.wait(
                    min(0.5 * attempts, max(0, budget["deadline"] - time.monotonic()))
                )
        return {
            "status": error.status,
            "stored_url": None,
            "storage_key": None,
            "sha256": None,
            "size": None,
            "content_type": None,
            "attempts": attempts,
            "error": {
                "code": error.code,
                "message": str(error),
                "retryable": error.retryable,
            },
        }

    def _download_and_upload(
        self, source_url: str, referer: str | None, budget: dict
    ) -> dict:
        """流式下载并计算哈希，检查对象存在性后按需上传。

        Args:
            source_url: 需要下载的媒体直链。
            referer: 可选的来源页面地址。
            budget: 当前数据的共享处理预算。

        Returns:
            归档地址、对象键、哈希、大小和实际响应类型。

        Raises:
            MediaError: 下载结果无效、超过限制或格式暂不支持。
            requests.RequestException: 请求失败，交由上层有限重试。
            BotoCoreError: 对象存储请求失败。
            ClientError: 对象存储返回错误。
        """
        remaining = self._check_budget(budget)
        with (
            requests.Session() as session,
            SpooledTemporaryFile(max_size=1024 * 1024, mode="w+b") as content,
        ):
            session.max_redirects = 5
            session.headers.update(self.headers)
            if referer:
                session.headers.setdefault("Referer", referer)
            if self.proxy:
                session.proxies.update(http=self.proxy, https=self.proxy)
            with session.get(
                source_url,
                stream=True,
                timeout=(
                    min(self.connect_timeout, remaining),
                    min(self.read_timeout, remaining),
                ),
            ) as response:
                if response.status_code != 200:
                    status = response.status_code
                    raise MediaError(
                        "http_error",
                        f"媒体服务器返回 HTTP {status}",
                        status in (408, 425, 429) or status >= 500,
                    )
                content_type = (
                    response.headers.get("Content-Type", "application/octet-stream")
                    .split(";", 1)[0]
                    .strip()
                    .lower()
                )
                if (
                    "mpegurl" in content_type
                    or content_type == "application/dash+xml"
                    or urlsplit(response.url)
                    .path.lower()
                    .endswith((".m3u8", ".m3u", ".mpd"))
                ):
                    raise MediaError(
                        "unsupported_stream",
                        "暂不支持 HLS/DASH 分片媒体，请提供媒体文件直链",
                        status="skipped",
                    )
                if content_type in ("text/html", "application/xhtml+xml"):
                    raise MediaError("html_response", "媒体地址返回了 HTML 页面")
                length = response.headers.get("Content-Length", "")
                if length.isdigit() and int(length) > self.size_limit:
                    raise MediaError("size_limit", "媒体大小超过单文件下载限制")
                digest = hashlib.sha256()
                size = 0
                prefix = b""
                for chunk in response.iter_content(chunk_size=8192):
                    self._check_budget(budget)
                    if not chunk:
                        continue
                    size += len(chunk)
                    if size > self.size_limit:
                        raise MediaError("size_limit", "媒体大小超过单文件下载限制")
                    with budget["lock"]:
                        budget["downloaded"] += len(chunk)
                        if budget["downloaded"] > self.total_size_limit:
                            raise MediaError(
                                "total_size_limit", "媒体累计下载量超过单条数据的限制"
                            )
                    prefix = (prefix + chunk)[:1024]
                    content.write(chunk)
                    digest.update(chunk)
            if size == 0:
                raise MediaError("empty_file", "媒体服务器返回了空文件")
            sniff = prefix.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
            if sniff.startswith(b"#extm3u") or (
                sniff.startswith(b"<") and b"<mpd" in sniff
            ):
                raise MediaError(
                    "unsupported_stream",
                    "响应内容为 HLS/DASH 播放清单",
                    status="skipped",
                )
            if sniff.startswith((b"<!doctype html", b"<html", b"<head", b"<body")):
                raise MediaError("html_response", "媒体地址返回了 HTML 页面")
            return self._store(source_url, budget, content, size, digest.hexdigest(), content_type, prefix)

    def _store(self, source_url, budget, content, size, file_hash, content_type, prefix):
        """为同条记录内相同字节只申请一次上传，复用原有两类摘要键。

        Args:
            source_url: 唯一化后的来源地址。
            budget: 实体共享的预算、登记通道和已归档结果。
            content: 已完成大小与摘要检查的可定位字节流。
            size: 正文字节数。
            file_hash: 文件的 SHA-256。
            content_type: 下载或内联资源的媒体类型。
            prefix: 用于兼容旧正文对象扩展名的开头字节。
        """
        with budget["lock"]:
            lock = budget["locks"].setdefault(file_hash, threading.Lock())
        with lock:
            if file_hash in budget["stored"]:
                return dict(budget["stored"][file_hash])
            layer = budget["layers"][source_url]
            key = f"{self.prefix}/{file_hash[:2]}/{file_hash}"
            if layer in ("collected_html", "cover") and self.prefix == "media_resource":
                ext = next((fmt for fmt in ("jpeg", "jpg", "png", "gif", "webp", "svg", "mp4", "webm", "ogg", "mp3", "wav")
                            if fmt in content_type), "")
                if not ext:
                    ext = next((fmt for magic, fmt in ((b"\xff\xd8", "jpg"), (b"\x89PNG", "png"), (b"GIF", "gif"))
                                if prefix.startswith(magic)), "")
                    if prefix.startswith(b"RIFF") and prefix[8:12] == b"WEBP":
                        ext = "webp"
                suffix = ".jpg" if ext == "jpeg" else "." + ext if ext else ""
                key = f"content_resource/{file_hash}{suffix}"
            self._check_budget(budget)
            channel = budget.get("files")
            reuse = False
            if channel:
                plan, reuse = channel.plan_object(
                    budget["owner"], layer, key, size, file_hash, content_type, source=source_url
                )
                key = plan["key"]
                with budget["lock"]:
                    budget["objects"][key] = (layer, plan)
                self._check_budget(budget)
            write = not reuse
            if write and not (channel and channel.create_mode == "reserved"):
                try:
                    existing = self.client.head_object(Bucket=self.bucket, Key=key)
                    if existing["ContentLength"] != size:
                        raise MediaError("size_mismatch", "已有对象长度不一致")
                    write = False
                except ClientError as exc:
                    if str(exc.response.get("Error", {}).get("Code")) not in ("404", "NoSuchKey", "NotFound"):
                        raise
            if write:
                self._check_budget(budget)
                content.seek(0)
                if channel and channel.required:
                    channel.put_if_absent(self.client, self.bucket, key, content, size, content_type)
                else:
                    self.client.put_object(
                        Bucket=self.bucket, Key=key, Body=content, ContentLength=size,
                        ContentType=content_type or "application/octet-stream",
                    )
            result = {
                "stored_url": f"{self.base_url}/{key}",
                "storage_key": key,
                "sha256": file_hash,
                "size": size,
                "content_type": content_type or "application/octet-stream",
            }
            budget["stored"][file_hash] = result
            return dict(result)

    def process(self, data: dict, heartbeat: Callable[[], None], *, files=None, forward=False) -> dict:
        """按实体实际保存的字段归档媒体，原文及不参与处理的字段原样保留。

        Args:
            data: 业务实体，结构化媒体清单优先于兼容地址数组。
            heartbeat: 在主线程维持 SDK 心跳并检查取消的回调。
            files: 可选的文件登记通道。
            forward: 仅在受控队列投递链中传递清单。
        """
        heartbeat()
        if not isinstance(data, dict):
            raise ValueError("输入数据必须是 JSON 对象")
        kind = data.get("entity_type")
        if data.get("schema") == "csi.messaging.v1" or kind == "message":
            raise ValueError("消息批次不能使用通用 HTTP 媒体处理")
        output = dict(data)
        output.pop(CONTROL, None)
        allowed = {
            "article": {"collected_html", "cover"}, "forum": {"collected_html", "attachments"},
            "post": {"cover", "attachments"},
        }
        scopes = self.enabled & allowed.get(kind, self.enabled)
        html = data.get("safe_raw_content") if "collected_html" in scopes else None
        cover = data.get("cover_image") if "cover" in scopes else None
        if (html is not None and not isinstance(html, str)) or (cover is not None and not isinstance(cover, str)):
            raise ValueError("正文和封面地址必须是字符串")
        body = BodyMedia(html) if html and "<" in html else None
        attachments = data.get("media_resources")
        if attachments is None:
            attachments = data.get("files_urls")
        if "attachments" not in scopes:
            attachments = None
        if attachments is not None and not isinstance(attachments, list):
            raise ValueError("media_resources 或 files_urls 必须是数组")
        entries, sources = [], []
        if cover and cover.strip():
            sources.append(("cover", cover, {}))
        if body:
            sources.extend(("collected_html", url, {}) for url in body.urls)
        for resource in attachments or []:
            entry = {"source_url": resource} if isinstance(resource, str) else deepcopy(resource)
            if isinstance(entry, dict) and not entry.get("source_url") and (entry.get("media_id") or entry.get("file_name")):
                entries.append({**entry, "status": "skipped", "attempts": 0, "error": {"code": "metadata_only"}})
                continue
            if not isinstance(entry, dict) or not isinstance(entry.get("source_url"), str) or not entry["source_url"].strip():
                raise ValueError("媒体项必须是地址字符串或带非空 source_url 的对象")
            entry["source_url"] = entry["source_url"].strip()
            entries.append(entry)
            sources.append(("attachments", entry["source_url"], entry))

        referer = data.get(self.base_field)
        if not isinstance(referer, str) or not referer.startswith(("http://", "https://")):
            referer = None
        unique, layers, aliases = {}, {}, {}
        for layer, raw, entry in sources:
            url = raw.strip()
            try:
                if url and not url.startswith("#"):
                    if url.startswith("//") and not referer:
                        url = "https:" + url
                    url = urldefrag(urljoin(referer or "", url)).url
            except ValueError:
                pass
            aliases[raw] = url
            if url not in unique or entry.get("status") == "stored":
                unique[url] = entry
            layers.setdefault(url, layer)
        if unique and self.client is None:
            settings = {
                name: os.getenv(name)
                for name in (
                    "COS_ENDPOINT",
                    "COS_ACCESS_KEY",
                    "COS_SECRET_KEY",
                    "COS_BUCKET",
                )
            }
            missing = [name for name, value in settings.items() if not value]
            if missing:
                raise ValueError(f"缺少对象存储环境变量：{', '.join(missing)}")
            self.bucket = settings["COS_BUCKET"]
            self.base_url = (
                os.getenv("COS_BASE_URL")
                or f"{settings['COS_ENDPOINT'].rstrip('/')}/{self.bucket}"
            ).rstrip("/")
            self.origins = (self.base_url, f"{settings['COS_ENDPOINT'].rstrip('/')}/{self.bucket}")
            self.client = boto3.client(
                "s3",
                endpoint_url=settings["COS_ENDPOINT"],
                aws_access_key_id=settings["COS_ACCESS_KEY"],
                aws_secret_access_key=settings["COS_SECRET_KEY"],
                region_name=os.getenv("COS_REGION", "us-east-1"),
                config=Config(
                    connect_timeout=self.connect_timeout,
                    read_timeout=self.read_timeout,
                    retries={"total_max_attempts": 1},
                    max_pool_connections=self.max_workers,
                    s3={"addressing_style": "path"},
                ),
            )
        budget = {
            "deadline": time.monotonic() + self.timeout, "downloaded": 0, "inline": 0,
            "lock": threading.Lock(), "locks": {}, "stored": {}, "objects": {}, "layers": layers,
        }
        channel = files if getattr(files, "enabled", False) is True and kind in allowed else None
        if channel and unique and not channel.check_storage(os.getenv("COS_ENDPOINT"), self.bucket):
            channel = None
        if channel:
            budget.update(files=channel, owner=data)
        inline_count = 0
        results = {}
        pending = {}
        try:
            for index, (source_url, previous) in enumerate(unique.items()):
                inline = source_url.lower().startswith("data:")
                inline_count += int(inline)
                if index >= self.max_resources or (inline and inline_count > 50):
                    results[source_url] = {
                        "status": "skipped",
                        "stored_url": None,
                        "storage_key": None,
                        "sha256": None,
                        "size": None,
                        "content_type": None,
                        "attempts": 0,
                        "error": {
                            "code": "resource_limit",
                            "message": "媒体数量超过单条数据的处理限制",
                            "retryable": False,
                        },
                    }
                    continue
                pending[
                    self.executor.submit(
                        self._archive, source_url, previous, referer, budget
                    )
                ] = source_url
            while pending:
                heartbeat()
                done, _ = wait(pending, timeout=0.2, return_when=FIRST_COMPLETED)
                for future in done:
                    results[pending.pop(future)] = future.result()
            heartbeat()
        except BaseException:
            self.stop.set()
            for future in pending:
                future.cancel()
            raise
        resolved = {raw: results[url] for raw, url in aliases.items()}
        mapping = {raw: result["stored_url"] for raw, result in resolved.items() if result.get("stored_url")}
        if body:
            output["safe_raw_content"] = body.replace(mapping)
        if cover in mapping:
            output["cover_image"] = mapping[cover]
        processed = [
            {**entry, **resolved[entry["source_url"]]} if entry.get("source_url") else entry for entry in entries
        ]
        if attachments is not None or (kind not in allowed and "attachments" in scopes):
            if kind != "forum":
                output["media_resources"] = processed
            output["files_urls"] = list(dict.fromkeys(
                item.get("stored_url") or item["source_url"] for item in processed if item.get("source_url")
            ))
        all_items = processed + [resolved[raw] for layer, raw, _ in sources if layer != "attachments"]
        counts = {state: sum(item["status"] == state for item in all_items) for state in ("stored", "failed", "skipped")}
        status = ("empty" if not all_items else "complete" if counts["stored"] == len(all_items)
                  else "partial" if counts["stored"] else "failed")
        output["media_summary"] = {"status": status, "total": len(all_items), **counts}
        if self.failure_policy == "fail" and (counts["failed"] or counts["skipped"]):
            raise ValueError(
                f"媒体归档未全部完成：成功 {counts['stored']}，失败 {counts['failed']}，跳过 {counts['skipped']}"
            )
        if not channel:
            return output

        def describe(layer, raw, result):
            """用实际对象生成引用，跨层复用只确认已存在的对象，不能复用另一层的上传意图。"""
            if result.get("status") != "stored":
                facts = {"status": result["status"] if raw else "metadata_only"}
            else:
                key = result["storage_key"]
                owner, plan = budget["objects"].get(key, (None, None))
                facts = plan if owner == layer else {
                    "storage_alias": channel.storage_aliases[0], "existing": True, "key": key,
                    "size": result["size"], "sha256": result["sha256"],
                }
            return {**facts, "source_hash": fingerprint(raw or result.get("media_id") or result.get("file_name"))}

        mirrored = set()
        if html is not None:
            records = {
                mapping.get(raw, raw): describe(layer, raw, resolved[raw])
                for layer, raw, _ in sources if layer == "collected_html"
            }
            positions = OutputMedia(records)
            try:
                positions.feed(output["safe_raw_content"])
                positions.close()
                mirrored = positions.addresses
                channel.publish(output, "collected_html", positions.items, forward=forward)
            except (ValueError, AssertionError, FileProtocolError):
                if channel.required:
                    raise FileProtocolError("正文文件登记失败，未确认输入") from None
                logger.warning("正文文件旁路登记失败，保留正文并等待补扫")
            heartbeat()
        if cover is not None:
            report = [dict(describe("cover", cover, resolved[cover]), role="cover")] if cover.strip() else []
            channel.publish(output, "cover", report, forward=forward)
            heartbeat()
        if attachments is not None:
            report = []
            seen = set()
            for entry in processed:
                raw = entry.get("source_url")
                if kind == "forum":
                    # 论坛最终只保留去重的 files_urls，正文已经覆盖的位置由正文层登记。
                    target = entry.get("stored_url") or raw
                    if not target or target in mirrored or target in seen:
                        continue
                    seen.add(target)
                record = describe("attachments", raw, entry)
                if re.fullmatch(r"[A-Za-z0-9_-]{1,48}", str(entry.get("role") or "")):
                    record["role"] = str(entry["role"])
                report.append(record)
            channel.publish(output, "attachments", report, forward=forward)
            heartbeat()
        return output

    def close(self) -> None:
        """停止待执行任务并释放本组件持有的线程和存储连接。"""
        self.stop.set()
        self.executor.shutdown(wait=True, cancel_futures=True)
        if self.client is not None:
            self.client.close()
