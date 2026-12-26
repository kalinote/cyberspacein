from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

import requests

def _suppress_internal_http_debug_logs() -> None:
    """Prevent SDK transport diagnostics from feeding back into component logs.

    Some component frameworks install their own root handlers and enable DEBUG
    globally.  urllib3 then logs every SDK request, including the request that
    uploads logs.  Capturing that diagnostic creates another upload and can form
    an unbounded feedback loop.  HTTP warnings and errors remain visible.
    """
    for logger_name in ("requests", "urllib3", "urllib3.connectionpool"):
        logging.getLogger(logger_name).setLevel(logging.WARNING)


class AccountRetry(RuntimeError):
    """后端明确要求等待，平台连接已经释放。"""

    def __init__(self, seconds: float):
        super().__init__("采集账号暂时不可用，请稍后重试")
        self.seconds = max(1.0, seconds)


class BackendClient:
    def __init__(self, api_base_url: str, component_run_id: str):
        _suppress_internal_http_debug_logs()
        self.api_base_url = api_base_url.rstrip("/")
        self.component_run_id = component_run_id
        self.attempt: int | None = None
        self._token: str | None = None
        self._session = requests.Session()
        self._lock = threading.Lock()
        self._heartbeat_session = requests.Session()
        self._heartbeat_lock = threading.Lock()

    def _url(self, suffix: str) -> str:
        return f"{self.api_base_url}/action/sdk/{self.component_run_id}/{suffix}"

    def _request_with_channel(
        self,
        session: requests.Session,
        lock: threading.Lock,
        method: str,
        suffix: str,
        **kwargs,
    ) -> dict[str, Any]:
        """通过指定的独立会话和锁发送后端请求。"""
        headers = dict(kwargs.pop("headers", {}) or {})
        token = self._token
        if token and not any(key.lower() == "authorization" for key in headers):
            headers["Authorization"] = f"Bearer {token}"
        if headers:
            kwargs["headers"] = headers
        with lock:
            response = session.request(method, self._url(suffix), **kwargs)
        response.raise_for_status()
        body = response.json()
        if body.get("code") != 0:
            # 仅重试后端明确拒绝且提供等待时间的读取，通信失败不得盲目重放。
            if suffix == "account/credentials":
                detail = body.get("data") or {}
                if body.get("code") == 240911 and detail.get("retry_seconds"):
                    raise AccountRetry(float(detail["retry_seconds"]))
                if body.get("code") == 240915 and detail.get("retry_at"):
                    until = datetime.fromisoformat(detail["retry_at"])
                    raise AccountRetry((until - datetime.now(timezone.utc)).total_seconds())
            raise RuntimeError(body.get("message") or f"CSI API {suffix} 调用失败")
        return body.get("data") or {}

    def _request(self, method: str, suffix: str, **kwargs) -> dict[str, Any]:
        return self._request_with_channel(
            self._session,
            self._lock,
            method,
            suffix,
            **kwargs,
        )

    def exchange_token(self, bootstrap: str) -> str:
        data = self._request(
            "POST",
            "token",
            headers={"X-Component-Bootstrap": bootstrap},
            timeout=10,
        )
        token = data.get("component_token")
        if not token:
            raise RuntimeError("组件短期凭证交换失败")
        attempt = data.get("attempt")
        if not isinstance(attempt, int) or attempt < 1:
            raise RuntimeError("组件短期凭证响应缺少有效运行次数")
        self.attempt = attempt
        self.set_token(token)
        return token

    def set_token(self, token: str) -> None:
        self._token = token

    def get_credentials(self, site: str) -> dict[str, dict[str, str]]:
        """获取运行绑定的两组凭据，不接受客户端指定的账号或平台 ID。"""
        if not self._token or self.attempt is None:
            raise RuntimeError("无法在初始化前读取采集凭据")
        return self._request(
            "POST", "account/credentials", json={"site": site, "attempt": self.attempt},
            timeout=15, allow_redirects=False,
        )

    def file_batch(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        """在已有组件通道提交有界文件批次，凭据仅随当前运行发送。"""
        if not self._token or self.attempt is None or payload.get("attempt") != self.attempt:
            raise RuntimeError("文件操作的执行次数失效")
        if operation not in {"resolve", "register", "status", "prepare", "commit", "receipts", "candidates"}:
            raise RuntimeError("文件操作不受支持")
        return self._request(
            "POST", "files/" + operation, headers={"Content-Type": "application/json"},
            data=json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode(),
            timeout=(4, 25), allow_redirects=False,
        )

    def upload_media(self, handle, upload_id, stream):
        """按本轮单次授权流式上传，不重发原始请求体或跟随重定向。"""
        if not self._token or self.attempt is None:
            raise RuntimeError("文件执行凭据未就绪")
        return self._request(
            "POST", "files/upload", params={"attempt": self.attempt}, data=stream,
            headers={"Content-Type": "application/octet-stream", "X-Media-Handle": handle,
                     "X-Media-Upload": upload_id}, timeout=(5, 40), allow_redirects=False,
        )

    def message_batch(self, operation: str, **data) -> dict[str, Any]:
        """为本次运行登记消息页、复核身份或确认持久写入。

        Args:
            operation: 消息同步协议的操作名。
            data: 本次操作的参数，绑定身份由服务端从冻结计划获取。
        """
        if not self._token or self.attempt is None:
            raise RuntimeError("消息批次需要有效的运行凭证")
        return self._request(
            "POST", "messaging", json={"attempt": self.attempt, "operation": operation, "data": data},
            timeout=30, allow_redirects=False,
        )

    def report_account_status(self, site: str, status: str, retry_after: int | None = None) -> dict[str, Any]:
        """向后端反馈本轮站点状态，网络重试沿用同一个事件标识和发生时间。

        Args:
            site: 由采集上下文绑定的站点。
            status: SDK 允许的状态码。
            retry_after: 平台要求等待的秒数，仅限 limited。
        """
        if not self._token or self.attempt is None:
            raise RuntimeError("无法在初始化前反馈采集账号状态")
        if status not in ("expired", "risk", "captcha", "banned", "limited", "proxy", "denied", "success"):
            raise ValueError("不支持的采集账号状态")
        payload = {
            "site": site, "attempt": self.attempt, "event_id": uuid4().hex,
            "observed_at_us": time.time_ns() // 1000, "status": status,
        }
        if status == "limited":
            if type(retry_after) is not int or not 1 <= retry_after <= 31536000:
                raise ValueError("限流等待时间须为 1 至 31536000 秒的整数")
            payload["retry_after"] = retry_after
        elif retry_after is not None:
            raise ValueError("仅限流反馈可指定等待时间")
        for attempt in range(2):
            try:
                return self._request(
                    "POST", "account/report", json=payload, timeout=10, allow_redirects=False,
                )
            except (requests.Timeout, requests.ConnectionError):
                if attempt:
                    raise RuntimeError("采集账号反馈结果未确认") from None

    def initialize(self) -> dict[str, Any]:
        return self._request(
            "GET",
            "init",
            timeout=15,
        )

    def heartbeat(self, progress: float, message: str) -> dict[str, Any]:
        data = self._request_with_channel(
            self._heartbeat_session,
            self._heartbeat_lock,
            "POST",
            "heartbeat",
            json={"progress": progress, "message": message},
            timeout=5,
        )
        refreshed = data.get("component_token")
        if refreshed:
            self.set_token(refreshed)
        return data

    def submit_logs(self, entries: list[dict[str, Any]], dropped_count: int) -> None:
        """提交一个可重试日志批次。"""
        self._request(
            "POST",
            "log-batches",
            json={"entries": entries, "dropped_count": dropped_count},
            timeout=4,
        )

    def submit_result(self, payload: dict[str, Any]) -> None:
        delay = 0.5
        last_error: Exception | None = None
        for _ in range(5):
            try:
                self._request("POST", "result", json=payload, timeout=15)
                return
            except Exception as exc:
                last_error = exc
                time.sleep(delay)
                delay = min(delay * 2, 5)
        raise RuntimeError(f"组件结果提交失败: {last_error}")

    def submit_signals(self, payload: dict[str, Any]) -> dict[str, Any]:
        """使用固定次数指数退避提交组件信号。"""
        try:
            attempts = max(
                1,
                int(os.getenv("COMPONENT_SIGNAL_HTTP_RETRY_ATTEMPTS", "5")),
            )
            max_delay = max(
                0.1,
                float(
                    os.getenv(
                        "COMPONENT_SIGNAL_HTTP_RETRY_MAX_SECONDS",
                        "5",
                    )
                ),
            )
        except ValueError as exc:
            raise RuntimeError("组件信号 SDK 重试配置无效") from exc
        delay = min(0.5, max_delay)
        last_error: Exception | None = None
        for index in range(attempts):
            try:
                return self._request(
                    "POST",
                    "signals",
                    json=payload,
                    timeout=15,
                )
            except Exception as exc:
                last_error = exc
                if index + 1 < attempts:
                    time.sleep(delay)
                    delay = min(delay * 2, max_delay)
        raise RuntimeError(f"组件信号提交失败: {last_error}")

    def close(self) -> None:
        with self._heartbeat_lock:
            self._heartbeat_session.close()
        with self._lock:
            self._session.close()
