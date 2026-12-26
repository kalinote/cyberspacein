"""文件协议在离线、分批、取消、短时失败和输出清理时的契约。"""

import json
from unittest.mock import Mock

import pytest
import requests

from csi_base_component_sdk.backend_client import BackendClient
from csi_base_component_sdk.files import (
    CONTROL,
    PROTOCOL,
    FileChannel,
    FileProtocolError,
    describe_entity,
    fingerprint,
    validate_target,
    without_manifests,
)


def channel(exchange, *, mode="required", check=None, **options):
    """创建实验用最小生产权限，网络及运行身份均由测试提供。"""
    return FileChannel({
        "mode": mode, "protocol": PROTOCOL, "forward": True, "storage_aliases": ["main"],
        "operations": ["resolve", "register", "status", "receipts"], "max_items": 2,
        "binding": fingerprint(["https://store.test", "data"]), **options,
    }, attempt=2, exchange=exchange, check=check or Mock())


def test_private_media_single_write():
    """丢失写入响应只查回执。普通、旧版本和预演通道不能上传。"""
    from io import BytesIO

    exchange = Mock(return_value={"items": [{"position": 0, "status": "archived"}]})
    upload = Mock(side_effect=requests.Timeout)
    cfg = {"protocol": PROTOCOL, "mode": "required", "storage_aliases": ["private"],
           "operations": ["candidates", "receipts"], "max_items": 1}
    for disabled in (FileChannel(), channel(exchange), FileChannel(cfg, attempt=1, exchange=exchange, check=Mock())):
        with pytest.raises(FileProtocolError):
            disabled.telegram("upload", stream=BytesIO(b"test"), handle="h", upload_id="u")
    cfg["operations"].extend(["resolve", "register", "upload", "status"])
    with pytest.raises(FileProtocolError):
        FileChannel(cfg, attempt=1, exchange=exchange, check=Mock())
    files = FileChannel(cfg, attempt=1, exchange=exchange, check=Mock(), upload=upload)
    body = BytesIO(b"test")
    assert files.telegram("upload", stream=body, handle="h", upload_id="u")["status"] == "archived"
    upload.assert_called_once_with("h", "u", body)
    assert exchange.call_args.args[0] == "register"
    assert exchange.call_args.args[1]["items"] == [{"handle": "h"}]


def test_no_credentials_or_storage_fallback():
    """旧图禁用，来源权限与存储绑定不允许由调用方自行扩展。"""
    disabled = FileChannel()
    assert not disabled.enabled
    with pytest.raises(FileProtocolError):
        disabled.resolve([])
    active = channel(Mock())
    with pytest.raises(FileProtocolError):
        active.commit_references([])
    with pytest.raises(FileProtocolError):
        channel(Mock(), protocol="other")
    assert active.check_storage("https://store.test/", "data")
    with pytest.raises(FileProtocolError):
        active.check_storage("https://store.test", "other")
    shadow = channel(Mock(), mode="shadow")
    assert not shadow.check_storage("https://other.test", "data") and not shadow.enabled


def test_split_by_count_and_bytes_and_keep_order():
    """按数量与 UTF-8 字节双重分批，重放键不随重试变化。"""
    calls = []

    def transport(operation, payload):
        """记录真实有效载荷的长度、执行次数及原顺序。"""
        assert operation == "status" and payload["attempt"] == 2
        assert len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()) < 600
        calls.append(payload)
        return {"items": [{"status": "recorded", "position": i, "value": part["v"]} for i, part in enumerate(payload["items"])]}

    client = channel(transport, max_bytes=600)
    items = [{"v": "档" * size} for size in (70, 70, 1, 1, 1, 2)]
    first = client.report_status(items, request_id="repeat")
    assert [r["position"] for r in first] == list(range(len(items)))
    assert [r["value"] for r in first] == [part["v"] for part in items]
    assert [len(payload["items"]) for payload in calls] == [1, 2, 2, 1]
    assert client.report_status(items, request_id="repeat") == first and calls[:4] == calls[4:]
    with pytest.raises(FileProtocolError):
        client.report_status([{"v": "档" * 300}])


def test_response_lost_receipt_first(monkeypatch):
    """连接中断先查同次回执，响应完整时禁止重复提交。"""
    monkeypatch.setattr("csi_base_component_sdk.files.time.sleep", Mock())
    payload = {"schema": PROTOCOL, "attempt": 2, "request_id": "lost", "items": [{"slot": 1}]}
    done = {"status": "completed", "payload_hash": fingerprint(payload), "results": [{"position": 0, "status": "recorded"}]}
    transport = Mock(side_effect=[requests.Timeout(), {"items": [done]}])
    result = channel(transport).report_status(payload["items"], request_id="lost")
    assert result == done["results"]
    assert [call.args[0] for call in transport.call_args_list] == ["status", "receipts"]


def test_retry_only_temporary_failures(monkeypatch):
    """单条依赖错误不会重投已完成的同批操作。"""
    monkeypatch.setattr("csi_base_component_sdk.files.time.sleep", Mock())
    transport = Mock(side_effect=[
        {"items": [{"position": 0, "status": "recorded"}, {"position": 1, "status": "unconfirmed", "retryable": True}]},
        {"items": [{"position": 0, "status": "recorded"}]},
    ])
    rows = [{"slot": 1}, {"slot": 2}]
    assert [item["status"] for item in channel(transport).report_status(rows)] == ["recorded", "recorded"]
    assert transport.call_args.args[1]["items"] == rows[1:]
    assert transport.call_args_list[0].args[1]["request_id"] != transport.call_args.args[1]["request_id"]


def test_shadow_preserves_document_but_not_cancel():
    """失败旁路只记录缺口，取消与退订不被旁路掩盖。"""
    row = {"uuid": "p", "entity_type": "post", "media_resources": []}
    shadow = channel(Mock(side_effect=RuntimeError("临时错误")), mode="shadow")
    assert shadow.publish(dict(row), "attachments", [], forward=True) == row
    assert shadow.failures and not shadow.required
    stopped = channel(Mock(), mode="shadow", check=Mock(side_effect=InterruptedError("已取消")))
    with pytest.raises(InterruptedError):
        stopped.report_status([{}])


def test_stripping_is_not_a_business_edit():
    """交互输出、导出与业务身份不应携带文件控制数据。"""
    original = {"text": "正文", "entity_type": "post", "uuid": "z", "files_urls": [], "update_at": "a"}
    payload = {**original, CONTROL: {"manifests": [{"handle": "internal"}]}}
    assert without_manifests([payload])[0] == original and CONTROL in payload
    assert json.loads(without_manifests(json.dumps(payload))) == original
    first = describe_entity(payload, [])
    assert first == describe_entity({**original, "update_at": "b"}, [])
    assert first["empty"] == ["files_urls"] and "正文" not in str(first)
    assert first["business_hash"] != describe_entity({**original, "text": "修订"}, [])["business_hash"]
    for name in ["files", "db.FILE_REFERENCES", "file_sync_heads", "file_jobs"]:
        with pytest.raises(ValueError):
            validate_target("mongodb", name)
    validate_target("mongodb", "business")


def test_sdk_transport_no_redirect_and_attempt_match():
    """组件令牌仅发送至本次运行对应的固定操作路由。"""
    client = BackendClient("https://backend.test/api/v1", "r")
    client._token, client.attempt = "example", 2
    client._session.request = Mock()
    client._session.request.return_value.json.return_value = {"code": 0, "data": {"items": []}}
    try:
        payload = {"attempt": 2, "items": [{"note": "中文"}]}
        assert client.file_batch("status", payload) == {"items": []}
        call = client._session.request.call_args
        assert not call.kwargs["allow_redirects"]
        assert call.args[-1].endswith("/r/files/status")
        assert json.loads(call.kwargs["data"]) == payload and "中文".encode() in call.kwargs["data"]
        with pytest.raises(RuntimeError):
            client.file_batch("status", {"attempt": 1})
        with pytest.raises(RuntimeError):
            client.file_batch("../credentials", payload)
        assert client._session.request.call_count == 1
    finally:
        client.close()


def test_shadow_transport_backoff_is_bounded_and_cancelable(monkeypatch):
    """旁路请求超时后暂时停止网络请求，恢复窗口到期再按实际状态登记。"""
    clock = Mock(return_value=100)
    monkeypatch.setattr("csi_base_component_sdk.files.time.monotonic", clock)
    send = Mock(side_effect=[requests.Timeout(), {"items": [{"position": 0, "status": "recorded"}]}])
    check = Mock()
    files = channel(send, mode="shadow", check=check)
    assert files.report_status([{}])[0]["status"] == "unconfirmed"
    assert files.report_status([{}, {}])[1]["status"] == "unconfirmed"
    assert send.call_count == 1 and files.failures == 3
    check.side_effect = InterruptedError("任务已取消")
    with pytest.raises(InterruptedError):
        files.report_status([{}])
    check.side_effect = None
    clock.return_value += 31
    assert files.report_status([{}])[0]["status"] == "recorded"


def test_conditional_object_put_does_not_overwrite_competitor():
    """并发条件写入失败后复核对象头；其他错误或大小冲突必须中止。"""
    files = channel(Mock())
    storage = Mock()
    error = RuntimeError("目标已存在")
    error.response = {"Error": {"Code": "PreconditionFailed"}}
    storage.put_object.side_effect = error
    storage.head_object.return_value = {"ETag": "v", "ContentLength": 3}
    assert files.put_if_absent(storage, "data", "a", b"raw", 3, "")["ETag"] == "v"
    assert storage.put_object.call_args.kwargs["IfNoneMatch"] == "*"
    with pytest.raises(FileProtocolError):
        files.put_if_absent(storage, "data", "a", b"body", 4, "")
    storage.put_object.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        files.put_if_absent(storage, "data", "a", b"body", 4, "")
    with pytest.raises(FileProtocolError):
        FileChannel().put_if_absent(storage, "data", "a", b"body", 4, "")


def test_reserved_mode_single_issue_and_failure_is_closed():
    """严格限制独立键的发放、复用和写入次数，拒绝共享路径及权限异常。"""
    sha = "a" * 64
    target = f"media_resource/aa/{sha}"
    reserved = target.replace("media_resource/", "media_resource/allocated/" + "1" * 32 + "/")
    response = {"position": 0, "status": "upload", "key": reserved, "intent_id": "b" * 64}
    exchange = Mock(return_value={"items": [response]})
    channel_ = channel(exchange, create_mode="reserved")
    args = ({"entity_type": "post", "uuid": "one"}, "attachments", target, 3, sha, "image/png")
    info, reused = channel_.plan_object(*args)
    assert not reused and info["key"] == reserved
    storage = Mock()
    missing = RuntimeError("测试对象不存在")
    missing.response = {"Error": {"Code": "NoSuchKey"}}
    storage.head_object.side_effect = missing
    put = (storage, "data", reserved, b"raw", 3, "image/png")
    channel_.put_if_absent(*put)
    assert "IfNoneMatch" not in storage.put_object.call_args.kwargs
    with pytest.raises(FileProtocolError):
        channel_.put_if_absent(*put)
    storage.head_object.side_effect = None
    channel_.plan_object(*args)
    with pytest.raises(FileProtocolError):
        channel_.put_if_absent(*put)
    storage.head_object.side_effect = PermissionError("测试拒绝")
    channel_.plan_object(*args)
    with pytest.raises(PermissionError):
        channel_.put_if_absent(*put)
    storage.put_object.assert_called_once()
    for response["key"] in (target, "other/" + reserved, reserved + ".jpg"):
        with pytest.raises(FileProtocolError):
            channel_.plan_object(*args)
    with pytest.raises(FileProtocolError):
        channel(exchange, create_mode="reserved", mode="shadow")
