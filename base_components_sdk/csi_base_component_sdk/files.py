"""按行动运行授权的文件登记、投递与入库回执。"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from uuid import uuid4

import requests

PROTOCOL = "csi.files.v1"
CONTROL = "_csi_files"
REGISTER = {"resolve", "register", "status"}
COMMIT = {"prepare", "commit"}
MEDIA_FIELDS = {
    "post": ("media_resources", "files_urls", "cover_image"),
    "article": ("safe_raw_content", "cover_image", "snapshot", "screenshot"),
    "forum": ("safe_raw_content", "files_urls", "snapshot", "screenshot"),
}
logger = logging.getLogger(__name__)


PROTECTED_COLLECTIONS = {"files", "file_references", "file_sync_heads", "file_jobs"}


def validate_target(target, name):
    """禁止普通存储节点直接访问文件目录内部集合。"""
    if target == "mongodb" and str(name).strip().lower().split(".")[-1] in PROTECTED_COLLECTIONS:
        raise ValueError("文件目录内部集合仅能通过文件接口访问")


def without_manifests(value):
    """从交互结果、普通导出与存储中去除控制字段，原业务字典不做原地修改。"""
    if isinstance(value, dict):
        return {k: without_manifests(v) for k, v in value.items() if k != CONTROL}
    if isinstance(value, list):
        return [without_manifests(v) for v in value]
    if isinstance(value, str) and CONTROL in value and value.lstrip().startswith(("{", "[")):
        try:
            parsed = json.loads(value)
            clean = without_manifests(parsed)
            if clean != parsed:
                return json.dumps(clean, ensure_ascii=False)
        except (ValueError, RecursionError):
            pass
    return value


class FileProtocolError(RuntimeError):
    """当前行动不能证明文件操作已经完成。"""


def fingerprint(value) -> str:
    """按协议顺序计算业务载荷指纹，拒绝非 JSON 数值。"""
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def layer_signatures(document: dict) -> dict:
    """只对最终实体保留的已处理字段做定位，区分缺省和显式空清单。"""
    kind = document["entity_type"]
    layers = {}
    if kind in ("article", "forum") and document.get("safe_raw_content") is not None:
        layers["collected_html"] = fingerprint(document["safe_raw_content"])
    if kind in ("article", "post") and document.get("cover_image") is not None:
        layers["cover"] = fingerprint(document["cover_image"])
    if kind in ("post", "forum"):
        primary = "media_resources" if kind == "post" and document.get("media_resources") is not None else "files_urls"
        if document.get(primary) is not None:
            layers["attachments"] = fingerprint(document[primary])
    return layers


def describe_entity(document: dict, manifests: list) -> dict:
    """只传业务摘要和文件字段摘要，不将原文或向量再次发送给后端。"""
    kind = document["entity_type"]
    fields = {key: document[key] for key in MEDIA_FIELDS[kind] if key in document}
    return {
        "entity_type": kind, "uuid": document["uuid"],
        "business_hash": fingerprint({k: v for k, v in document.items() if k not in ("update_at", CONTROL)}),
        "projection_hash": fingerprint([fields, document.get("url") or "", document.get("platform")]),
        "supplied": sorted(k for k, v in fields.items() if v is not None),
        "empty": sorted(k for k, v in fields.items() if v in ("", [])),
        "manifests": manifests, "layers": layer_signatures(document),
    }


class FileChannel:
    """只接受初始化响应授予的操作。禁用、旁路和强制运行各自独立。"""

    def __init__(self, config=None, *, attempt=0, exchange=None, check=None, upload=None):
        """绑定单次运行的能力和取消检查。

        Args:
            config: 后端根据执行快照生成的文件能力。
            attempt: 当前组件执行次数。
            exchange: SDK 私有的后端通道。
            check: 运行取消及超时检查。
            upload: 单次私有文件写入通道。
        """
        self.enabled = False
        self.required = self.forward = False
        self.operations = frozenset()
        self.mode = "off"
        self._allocations = {}
        self.create_mode = "conditional"
        self.storage_aliases = ()
        self.failures = 0
        self._resume_at = 0.0
        if not config or config.get("mode") == "off":
            return
        self.mode = config.get("mode")
        self.required = self.mode == "required"
        self.operations = frozenset(config.get("operations", ()))
        self.max_items = min(config.get("max_items", 100), 100)
        self.max_bytes = min(config.get("max_bytes", 524288), 524288)
        self.storage_aliases = tuple(config.get("storage_aliases", ()))
        self.binding = config.get("binding")
        self.create_mode = config.get("create_mode", "conditional")
        self.forward = config.get("forward") is True
        if (
            config.get("protocol") != PROTOCOL or self.mode not in ("shadow", "required")
            or self.create_mode not in {"conditional", "reserved"}
            or (not self.required and self.create_mode != "conditional")
            or not exchange or not check or attempt < 1 or self.max_items < 1 or self.max_bytes < 512
            or (self.operations & REGISTER and len(self.storage_aliases) != 1)
            or not self.operations <= REGISTER | COMMIT | {"receipts", "candidates", "upload"}
            or self.operations.intersection({"candidates", "upload"}) and (
                not self.required or self.forward or self.operations not in (
                    {"candidates", "receipts"}, REGISTER | {"candidates", "upload", "receipts"}
                ) or "upload" in self.operations and not upload
            )
            or (self.operations and "receipts" not in self.operations)
        ):
            raise FileProtocolError("文件能力或执行范围不兼容")
        self.attempt, self._exchange, self._check = attempt, exchange, check
        self._upload = upload
        self.enabled = True

    def telegram(self, operation, *, stream=None, **item):
        """处理单个媒体位置。写入响应丢失时按原句柄确认，绝不重传文件。

        Args:
            operation: 本轮允许的受限操作。
            stream: 已通过预算检查的可定位文件流。
            item: 仅包含当前句柄、摘要、长度或固定结果。
        """
        if "candidates" not in self.operations or operation not in self.operations:
            raise FileProtocolError("本轮没有媒体操作权限")
        if operation == "upload":
            self._check()
            stream.seek(0)
            try:
                result = self._upload(item["handle"], item["upload_id"], stream)
                if result.get("status") == "failed":
                    return result
            except (requests.Timeout, requests.ConnectionError, requests.HTTPError):
                self._check()
            operation, item = "register", {"handle": item["handle"]}
        result = self._batch(operation, [item])[0]
        if result["status"] in {"unconfirmed", "conflict", "unknown"}:
            raise FileProtocolError("媒体回执尚未确认，保留当前任务等待复核")
        return result

    def check_storage(self, endpoint, bucket) -> bool:
        """检查执行器绑定的实际存储，禁止将相同键登记到另一个桶。"""
        if not self.enabled:
            return False
        if self.binding != fingerprint([str(endpoint).rstrip("/"), bucket]):
            if self.required:
                raise FileProtocolError("文件服务与本次运行的存储绑定不一致")
            self.failures += 1
            self.enabled = False
            logger.warning("本次运行的文件存储绑定不一致，已停止旁路登记")
        return self.enabled

    def _send(self, operation, items, request_id):
        """只对连接故障、限流或服务短暂异常做有界恢复，重发前核对回执。

        Args:
            operation: 已获准的文件操作。
            items: 单次有界批次。
            request_id: 本次操作的稳定请求键。
        """
        payload = {"schema": PROTOCOL, "attempt": self.attempt, "request_id": request_id, "items": items}
        for turn in range(3):
            self._check()
            try:
                if turn and operation != "receipts":
                    previous = self._exchange("receipts", {
                        **payload, "request_id": uuid4().hex, "items": [{"request_id": request_id}],
                    })
                    known = previous["items"][0]
                    if known.get("status") == "completed" and known.get("payload_hash") == fingerprint(payload):
                        return known["results"]
                return self._exchange(operation, payload)["items"]
            except (requests.ConnectionError, requests.Timeout, requests.HTTPError) as exc:
                if (isinstance(exc, requests.HTTPError) and exc.response is not None
                        and exc.response.status_code not in {408, 429, 500, 502, 503, 504}):
                    break
                if not self.required:
                    break
                if turn < 2:
                    self._check()
                    time.sleep(0.2 * (turn + 1))
        raise FileProtocolError("文件操作暂未确认，请按回执恢复")

    def _batch(self, operation, items, request_id=None):
        """每批同时限制数量和字节，保持逐项返回顺序，按分批序号派生请求键。"""
        if not self.enabled or operation not in self.operations:
            raise FileProtocolError("当前组件未获得此文件操作权限")
        seed = request_id or uuid4().hex
        if not isinstance(seed, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", seed):
            raise FileProtocolError("文件请求标识无效")
        items = list(items)
        if not self.required and time.monotonic() < self._resume_at:
            self._check()
            self.failures += len(items)
            return [{"status": "unconfirmed", "retryable": True} for _ in items]
        results, batch, size = [], [], 256
        try:
            for item in [*items, None]:
                length = len(json.dumps(item, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()) + 1
                if item is not None and (not isinstance(item, dict) or length + 256 > self.max_bytes):
                    raise FileProtocolError("单条文件操作超出协商上限")
                if batch and (item is None or len(batch) == self.max_items or size + length > self.max_bytes):
                    key = seed if not results else fingerprint([seed, len(results)])[:32]
                    response = self._send(operation, batch, key)
                    if len(response) != len(batch) or any(r.get("position") != i for i, r in enumerate(response)):
                        raise FileProtocolError("文件批次未完整返回")
                    # 仅重试明确的单项临时故障。请求响应丢失由 _send 先查原回执。
                    if self.required and operation != "receipts":
                        for turn in range(2):
                            waiting = [i for i, result in enumerate(response) if result.get("retryable")]
                            if not waiting:
                                break
                            self._check()
                            delay = max(response[i].get("wait_seconds", 1) for i in waiting)
                            time.sleep(max(0.1, min(delay, 2)))
                            retried = self._send(
                                operation, [batch[i] for i in waiting], fingerprint([key, turn, waiting])[:32]
                            )
                            if len(retried) != len(waiting) or any(r.get("position") != i for i, r in enumerate(retried)):
                                raise FileProtocolError("文件重试结果与原批次不符")
                            for i, result in zip(waiting, retried):
                                response[i] = {**result, "position": i}
                    offset = len(results)
                    results.extend({**r, "position": offset + i} for i, r in enumerate(response))
                    batch, size = [], 256
                if item is not None:
                    batch.append(item)
                    size += length
            self._check()
        except Exception as exc:
            self._check()
            if self.required:
                raise FileProtocolError("文件操作未确认，保留未完成输入") from exc
            # 旁路故障短暂退避，避免逐张图片占满采集预算。
            self._resume_at = time.monotonic() + 30
            self.failures += len(items) - len(results)
            logger.warning("文件旁路调用失败，需补扫，操作=%s，条数=%d", operation, len(items)-len(results))
            results.extend({"status": "unconfirmed", "retryable": True} for _ in range(len(items)-len(results)))
        if len(results) != len(items):
            raise FileProtocolError("文件批次条目不完整")
        return results

    def plan_object(self, document, layer, key, size, sha256, mime_type, *, source=None):
        """在写入前核验绑定，并为当前业务身份生成可重用的有界上传意图。

        Args:
            document: 含实体身份的原始数据，不传输其正文。
            layer: 当前生产者声明的引用层。
            key: 当前执行器按摘要生成的对象键。
            size: 临时内容的字节数。
            sha256: 下载或生成期间计算的摘要。
            mime_type: 简化的内容类型。
            source: 只用于生成指纹的原始地址。
        """
        if not self.enabled:
            return {}, False
        mime = (mime_type or "").split(";")[0].strip().lower()
        info = {
            "storage_alias": self.storage_aliases[0], "key": key, "sha256": sha256, "size": size,
            "mime_type": mime if re.fullmatch(r"[a-z0-9_./+-]{1,120}", mime) else "",
        }
        if source:
            info["source_hash"] = fingerprint(source)
        target = {"entity_type": document.get("entity_type"), "uuid": str(document.get("uuid") or "").strip(), "layer": layer, "slot": 0}
        answer = self.resolve([{**target, **info}])[0]
        if answer.get("status") not in ("upload", "reuse") or not answer.get("intent_id"):
            if self.required:
                raise FileProtocolError("无法验证文件上传目标")
            return {**info, "existing": True}, False
        chosen = answer.get("key", key)
        if chosen != key:
            root, sep, tail = key.partition("/")
            pattern = re.escape(root) + r"/allocated/[0-9a-f]{32}/" + re.escape(tail)
            if (
                self.create_mode != "reserved" or root not in ("media_resource", "content_resource")
                or not sep or not isinstance(chosen, str) or not re.fullmatch(pattern, chosen)
            ):
                raise FileProtocolError("后端分配的文件地址不在当前归档范围")
            info["key"] = chosen
            if answer["status"] == "upload":
                self._allocations[chosen] = size
        elif self.create_mode == "reserved" and answer["status"] == "upload":
            raise FileProtocolError("兼容存储未分配独立的新对象键")
        info["intent_id"] = answer["intent_id"]
        return info, answer["status"] == "reuse"

    def put_if_absent(self, client, bucket, key, body, size, mime_type):
        """已获得上传意图后做条件写入。并发抢先写入时只允许复用等长对象。

        Args:
            client: 组件按既有执行器绑定创建的对象客户端。
            bucket: 已核对的目标桶。
            key: 上传意图对应的摘要地址。
            body: 已定位至起始位置的受限字节流或字节串。
            size: 已实际计算的字节长度。
            mime_type: 上传的媒体类型。
        """
        if not self.enabled or not self.required or "resolve" not in self.operations:
            raise FileProtocolError("本次运行不能进行受控写入")
        self._check()
        if self.create_mode == "reserved":
            # 只接受本次 resolve 分配的一次性随机路径，绝不对共享键降级为无条件写入。
            if self._allocations.pop(key, None) != size:
                raise FileProtocolError("当前运行没有该对象的有效分配")
            try:
                client.head_object(Bucket=bucket, Key=key)
            except Exception as exc:
                detail = getattr(exc, "response", None)
                if not isinstance(detail, dict) or detail.get("Error", {}).get("Code") not in ("404", "NotFound", "NoSuchKey"):
                    raise
            else:
                raise FileProtocolError("分配的新对象键已被占用")
            self._check()
            return client.put_object(
                Bucket=bucket, Key=key, Body=body, ContentLength=size,
                ContentType=mime_type or "application/octet-stream",
            )
        try:
            return client.put_object(
                Bucket=bucket, Key=key, Body=body, ContentLength=size,
                ContentType=mime_type or "application/octet-stream", IfNoneMatch="*",
            )
        except Exception as exc:
            # SDK 不要求没有对象存储能力的站点安装 boto3。
            response = getattr(exc, "response", None)
            if not isinstance(response, dict) or response.get("Error", {}).get("Code") not in ("412", "PreconditionFailed"):
                raise
            self._check()
            existing = client.head_object(Bucket=bucket, Key=key)
            if existing.get("ContentLength") != size or not existing.get("ETag"):
                raise FileProtocolError("并发写入的对象身份无法确认") from None
            return existing

    def resolve(self, items, *, request_id=None):
        """查询已授权位置的复用或上传意图。"""
        return self._batch("resolve", items, request_id)

    def register(self, item, *, request_id=None):
        """登记一个已完成上传的对象。"""
        return self.register_batch([item], request_id=request_id)[0]

    def register_batch(self, items, *, request_id=None):
        """登记已完成上传或已存在的对象，逐项返回清单引用。"""
        return self._batch("register", items, request_id)

    def report_status(self, items, *, request_id=None):
        """记录未下载、处理失败或显式空清单，不生成可用文件。"""
        return self._batch("status", items, request_id)

    def prepare_references(self, items, *, request_id=None):
        """在业务写入前申请逐条持久回执与版本条件。"""
        return self._batch("prepare", items, request_id)

    def commit_references(self, items, *, request_id=None):
        """只对已经落库的记录请求发布。"""
        return self._batch("commit", items, request_id)

    def receipts(self, items):
        """查询本次执行的批次或实体回执。"""
        return self._batch("receipts", items)

    def publish(self, document, layer, entries, *, forward):
        """登记最终输出中的对象或失败位置，仅向已协商的队列透传句柄。

        Args:
            document: 原业务字典，内部字段独立于实体白名单。
            layer: 本组件实际处理的引用层。
            entries: 有限的来源位置描述，不含原始地址、字节或认证信息。
            forward: 当前结果是否投递至已冻结的消费链。
        """
        if not self.enabled:
            return document
        owner = {"uuid": str(document.get("uuid") or "").strip(), "entity_type": document.get("entity_type"), "layer": layer}
        if not owner["uuid"] or owner["entity_type"] not in MEDIA_FIELDS:
            if self.required:
                raise FileProtocolError("缺少可确认的文件来源身份")
            self.failures += 1
            return document
        layer_hash = layer_signatures(document).get(layer)
        if not layer_hash or len(entries) > 2000:
            if self.required:
                raise FileProtocolError("文件层未提供或超过位置上限")
            self.failures += 1
            return document
        parts = [
            {**record, **owner, "layer_hash": layer_hash, "slot": i}
            for i, record in enumerate(entries or [{"status": "empty"}])
        ]
        # 先对有序分片做摘要。各请求可分批重发，最终只投递一个整组句柄。
        group = fingerprint([fingerprint(item) for item in parts])
        stored, skipped = [], []
        for part in parts:
            item = {**part, "group_hash": group, "total": len(parts)}
            (stored if item.get("key") else skipped).append(item)
        results = (self.register_batch(stored) if stored else []) + (self.report_status(skipped) if skipped else [])
        manifest = results[0].get("manifest")
        complete = manifest and manifest.get("digest") == group and all(
            r.get("status") in {"registered", "recorded"} and r.get("manifest") == manifest for r in results
        )
        if not complete:
            if self.required:
                raise FileProtocolError("文件清单尚未完成，停止本轮投递")
            self.failures += 1
        if not self.forward or not forward:
            document.pop(CONTROL, None)
        elif complete:
            existing = document.get(CONTROL, {})
            previous = existing.get("manifests", []) if isinstance(existing, dict) and existing.get("schema") == PROTOCOL else []
            other = [m for m in previous if isinstance(m, dict) and m.get("layer") != layer]
            document[CONTROL] = {"schema": PROTOCOL, "manifests": other + [manifest]}
        return document
