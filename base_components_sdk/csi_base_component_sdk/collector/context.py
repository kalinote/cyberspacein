"""受限的站点请求与离线样本上下文。"""

import base64
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import time
from contextlib import closing
from http.cookies import CookieError, SimpleCookie
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit

from ..backend_client import AccountRetry


# 过渡期唯一出口。任务参数、站点配置和系统代理变量不能改写它。
FIXED_PROXY = "http://192.168.31.200:7890"
# 仅由 SDK 维护精确的站点和主机对，代理须对解析结果实施公网出口限制。
PROXY_DNS_TARGETS = frozenset({
    ("nytimes_cn_news", "cn.nytimes.com"),
    ("wforum", "www.wforum.com"),
})
COLLECTOR_SETTINGS = {
    "CONCURRENCY": (3, 1, 8),
    "TIMEOUT_SECONDS": (10, 1, 60),
    "INTERVAL_SECONDS": (1, 1, 60),
    "GET_RETRIES": (1, 0, 2),
}


def collector_setting(name: str) -> int:
    """读取执行服务提供的有界整数，禁止由任务参数覆盖运行策略。"""
    default, minimum, maximum = COLLECTOR_SETTINGS[name]
    try:
        value = int(os.environ.get("CSI_COLLECTOR_" + name, default))
    except ValueError:
        raise ValueError(f"采集设置 {name} 必须为整数") from None
    if not minimum <= value <= maximum:
        raise ValueError(f"采集设置 {name} 必须在 {minimum} 至 {maximum} 之间")
    return value


def values(value) -> list[str]:
    """兼容旧节点的数组与逗号分隔配置。"""
    items = value if isinstance(value, list) else str(value or "").split(",")
    return list(dict.fromkeys(item.strip() for item in items if isinstance(item, str) and item.strip()))


def checked_headers(headers):
    """检查平台配置及站点补充的请求头，禁止覆盖连接与传输字段。"""
    result = {}
    for key, value in headers.items():
        if (
            not re.fullmatch(r"[a-zA-Z0-9-]+", key)
            or key.lower()
            in {"host", "content-length", "transfer-encoding", "connection", "proxy-authorization", "upgrade"}
            or "\r" in str(value)
            or "\n" in str(value)
        ):
            raise ValueError("无效请求头，不能包含换行或传输控制字段")
        result[key] = str(value)
    return result


class CollectorHTTPError(ValueError):
    """只公开状态码和限流时间，供站点决定如何反馈账号状态。"""

    def __init__(self, response):
        super().__init__(f"站点响应异常 {response.status}")
        self.status_code = response.status
        self.retry_after = response.getheader("Retry-After")
        self.rate_limit_reset = response.getheader("X-Rate-Limit-Reset")


TELEGRAM_FIELDS = (
    "telegram_mode", "conversation_id", "conversation_username", "all_history", "incremental_start",
    "start_time", "end_time", "member_filter", "user_ids", "max_messages", "max_members", "max_runtime_seconds",
    "recheck_ids", "recheck_recent", "refresh_pins", "media_user_ids",
    "media_enabled", "media_dry_run", "media_periodic", "media_ids", "media_avatar", "media_types", "media_reasons",
    "media_retry", "media_limit", "media_file_mb", "media_total_mb", "media_retries",
)


class CollectorContext:
    """每站独立的参数和请求能力，不向站点传入完整组件上下文。"""

    def __init__(self, manifest, options, resources, cancelled, samples=None, *, credential_reader=None, account_reporter=None):
        """按站点拆分参数，样本模式禁止任何真实请求。"""
        self.site = manifest["id"]
        self._extended = manifest.get("spec_version") in ("1.1", "1.2", "1.3")
        self._images = manifest.get("spec_version") in ("1.2", "1.3")
        self._session = manifest.get("spec_version") == "1.3"
        self.params = (
            {
                k: options[k]
                for k in ("tweet_ids", "tweet_urls", "search_product", "search_query_id", "search_features")
                if options.get(k) is not None
            }
            if self.site == "twitter"
            else {}
        )
        if self.site == "telegram":
            proxy = urlsplit(FIXED_PROXY)
            self.proxy = (proxy.scheme, proxy.hostname, proxy.port)
            self.params = {key: options[key] for key in TELEGRAM_FIELDS if options.get(key) is not None}
            self.messaging_stats = {"rpc_calls": 0}
            self.cursor = {}
            self.next_cursor = None
            self.media = None
        self.mode = options.get("crawler_type") or "default"
        if self.mode not in manifest["capabilities"]:
            raise ValueError("采集器不支持该采集模式")
        self.sections = values(resources.get("sections") or options.get("sections")) or ["__default__"]
        self.keywords = values(options.get("keywords"))
        if self.mode == "keyword" and not self.keywords:
            raise ValueError("关键词不能为空")
        page = int(options.get("page") or 0)
        self.page_specified = page > 0
        self.page_limit = min(page, 100) if page > 0 else 100
        self.start_time = int(options["start_time"]) if options.get("start_time") else None
        self.end_time = int(options["end_time"]) if options.get("end_time") else None
        self.raise_if_cancelled = cancelled
        self._domains = tuple(manifest["domains"])
        self.article_check = None
        self.offline = samples is not None
        self._credential_reader = None if self.offline else credential_reader
        self.has_credentials = self._credential_reader is not None
        self._account_reporter = None if self.offline else account_reporter
        self._samples = samples
        self._next = 0
        self._requests = 0
        self.request_stats = dict(
            listing=0,
            detail=0,
            media=0,
            auxiliary=0,
            redirect=0,
            total=0,
            sent=0,
            limit=2000,
            offline=self.offline,
        )
        if not self.offline:
            self._timeout = collector_setting("TIMEOUT_SECONDS")
            self._interval = collector_setting("INTERVAL_SECONDS")
            self._retries = collector_setting("GET_RETRIES")
            for proxy in (options.get("proxy_url"), resources.get("proxy")):
                if proxy and (not isinstance(proxy, str) or proxy.strip().rstrip("/") != FIXED_PROXY):
                    raise ValueError("旧代理与固定采集出口不一致，请移除旧代理配置")
        self._headers = checked_headers(resources.get("headers") or {})
        cookies = resources.get("cookies")
        if self._session:
            self.headers = {k.lower(): v for k, v in self._headers.items()}
            self.cookies = {}
            for raw in (self.headers.pop("cookie", ""), cookies if isinstance(cookies, str) else ""):
                for part in raw.split(";"):
                    key, sep, value = part.strip().partition("=")
                    if sep and key:
                        self.cookies[key] = value
            if isinstance(cookies, dict):
                self.cookies.update({str(k): str(v) for k, v in cookies.items()})
            if any("\r" in v or "\n" in v for v in [*self.cookies, *self.cookies.values()]):
                raise ValueError("站点 Cookie 不能包含换行")
        elif cookies:
            self._headers["Cookie"] = (
                "; ".join(f"{k}={v}" for k, v in cookies.items())
                if isinstance(cookies, dict)
                else str(cookies)
            )
        if any("\r" in v or "\n" in v for v in self._headers.values()):
            raise ValueError("请求头不能包含换行")

    def confirm_identity(self, user_id: str) -> None:
        """先核对普通用户的稳定身份，再允许解析会话或读取目标。"""
        if self.site != "telegram" or self.offline:
            raise RuntimeError("当前站点不支持在线身份核验")
        self.raise_if_cancelled()
        self._confirm_identity(user_id)
        self.messaging_stats["verified"] = True

    def report_account_status(self, status: str, *, retry_after: int | None = None) -> dict:
        """反馈当前任务绑定账号的已知状态，返回后端回执。

        Args:
            status: 平台明确返回的状态或实际访问结果。
            retry_after: limited 对应的平台等待秒数。
        """
        if self._account_reporter is None:
            raise RuntimeError("当前采集任务没有账号反馈授权")
        self.raise_if_cancelled()
        receipt = self._account_reporter(self.site, status, retry_after)
        self.raise_if_cancelled()
        return receipt

    def get_credentials(self) -> dict[str, dict[str, str]]:
        """按绑定站点读取 application 和 account 两组原始字段，不缓存到配置或采集输出。"""
        if not self.has_credentials:
            raise RuntimeError("当前采集任务没有凭据读取授权")
        while True:
            self.raise_if_cancelled()
            try:
                result = self._credential_reader(self.site)
            except AccountRetry as wait:
                until = time.monotonic() + wait.seconds
                while (remaining := until - time.monotonic()) > 0:
                    self.raise_if_cancelled()
                    time.sleep(min(remaining, 0.5))
                continue
            self.raise_if_cancelled()
            return result

    def allows(self, url: str) -> bool:
        """精确匹配 HTTPS 主机或其子域名。"""
        parts = urlsplit(url)
        host = parts.hostname or ""
        return (
            parts.scheme == "https"
            and parts.username is None
            and parts.port in (None, 443)
            and re.fullmatch(r"[a-z0-9.-]+", host) is not None
            and any(host == d or host.endswith("." + d) for d in self._domains)
        )

    def get(
        self, url: str, *, encoding: str = "utf-8", detail: bool = False, auxiliary: bool = False
    ) -> tuple[str, str]:
        """读取页面，detail 标记的请求单独统计，不占用离线列表页序。"""
        if encoding != "utf-8" and not (self._extended and encoding == "auto-cn"):
            raise ValueError("不支持的页面编码")
        if self.article_check and self.allows(url):
            if detail:
                self.article_check.details[url] += 1
            else:
                self.article_check.visited.append(url)
        category = "detail" if detail else "auxiliary" if auxiliary else "listing"
        return self._request(url, encoding, category=category)

    def post_json(self, url: str, payload: dict) -> dict:
        """向声明的 HTTPS 接口提交 JSON 对象，禁止重定向重放。

        Args:
            url: 站点接口地址。
            payload: 不超过 64 KiB 的 JSON 参数。

        Returns:
            解析后的 JSON 对象。
        """
        if not self._extended or not isinstance(payload, dict):
            raise ValueError("JSON 请求需要协议 1.1 和对象参数")
        body = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
        if len(body) > 65536:
            raise ValueError("JSON 请求体过大")
        _, text = self._request(url, "utf-8", body)
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("接口响应必须为 JSON 对象")
        return data

    def post_form(self, url: str, fields: dict):
        """提交同站表单并返回最终地址和 HTML 文档。

        Args:
            url: 清单首域名下的表单地址。
            fields: 字符串字段，编码后不超过 64 KiB。
        """
        from bs4 import BeautifulSoup

        if (
            not self._session
            or urlsplit(url).hostname != self._domains[0]
            or not isinstance(fields, dict)
            or not all(isinstance(k, str) and isinstance(v, str) for k, v in fields.items())
        ):
            raise ValueError("表单请求需要协议 1.3、主站地址及字符串参数")
        body = urlencode(sorted(fields.items())).encode()
        if not body or len(body) > 65536:
            raise ValueError("表单请求体长度无效")
        final, text = self._request(url, "utf-8", body, form=True)
        return final, BeautifulSoup(text, "html.parser")

    def image_data_uri(self, url: str, referer: str) -> str:
        """按站点约束获取图片，只向媒体服务器发送来源页，不转发站点凭据。"""
        if not self._images or not self.allows(referer):
            raise ValueError("图片请求需要协议 1.2 和有效来源页")
        return self._request(url, "utf-8", referer=referer)[1]

    def _request(
        self,
        url: str,
        encoding: str,
        body: bytes | None = None,
        referer: str | None = None,
        form: bool = False,
        category: str = "listing",
    ) -> tuple[str, str]:
        """统一处理离线匹配、域名校验、取消和请求预算。

        Args:
            url: 清单许可的 HTTPS 绝对地址。
            encoding: UTF-8 或兼容 GB 系列的 auto-cn。
            body: 非空时使用 POST。
            form: 使用表单编码，允许同站跳转为 GET。
            referer: 图片请求的来源页。
            category: 初始请求用途，后续跳转独立统计。
        """
        hop = retries = 0
        while hop < 4:
            self.raise_if_cancelled()
            if self._requests >= min(2000, self.request_stats["limit"]):
                raise ValueError("站点请求预算耗尽，次数不符合站点约束")
            if not self.allows(url):
                raise ValueError("请求目标或次数不符合站点约束")
            # 每次获准的尝试只占一类，网络失败仍消耗预算，离线不计入发送数。
            self._requests += 1
            self.request_stats["total"] = self._requests
            self.request_stats["redirect" if hop else "media" if referer else category] += 1
            if self._samples is not None:
                if referer:
                    entry = self._samples.get(url)
                    if not isinstance(entry, dict) or not isinstance(entry.get("base64"), str):
                        raise ValueError("缺少图片样本")
                    return url, image_uri(
                        entry.get("content_type"), base64.b64decode(entry["base64"], validate=True)
                    )
                if body is not None:
                    entries = self._samples.get(url)
                    if form and isinstance(entries, dict):
                        entries = entries.get("post")
                    if not isinstance(entries, list):
                        raise ValueError("缺少离线接口样本")
                    if form:
                        matches = [
                            e["response"]
                            for e in entries
                            if isinstance(e, dict)
                            and isinstance(e.get("response"), str)
                            and isinstance(e.get("request"), dict)
                            and urlencode(sorted(e["request"].items())).encode() == body
                        ]
                        if len(matches) != 1:
                            raise ValueError("表单样本缺失或重复")
                        return url, matches[0]
                    matches = [
                        entry["response"]
                        for entry in entries
                        if isinstance(entry, dict)
                        and "response" in entry
                        and json.dumps(
                            entry.get("request"), ensure_ascii=False, sort_keys=True, allow_nan=False
                        ).encode()
                        == body
                    ]
                    if len(matches) != 1:
                        raise ValueError("接口样本缺失或重复")
                    return url, json.dumps(matches[0], allow_nan=False)
                page = self._samples.get(url)
                if self._session and isinstance(page, dict):
                    page = page.get("get")
                if not isinstance(page, str):
                    raise ValueError("缺少离线页面样本")
                return url, page
            while (delay := self._next - time.monotonic()) > 0:
                time.sleep(min(delay, 0.1))
                self.raise_if_cancelled()
            self._next = time.monotonic() + self._interval
            parts = urlsplit(url)
            host = parts.hostname
            # 每次跳转重新选择解析方式，其他域名仍锁定已校验的公网 IP。
            proxy_dns = (self.site, host) in PROXY_DNS_TARGETS and host == self._domains[0]
            target = host
            if not proxy_dns:
                addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
                ip = ipaddress.ip_address(addresses[0][4][0])
                if not ip.is_global or ip.is_multicast or ip.is_reserved:
                    raise ValueError("站点地址不允许访问")
                target = str(ip)
            proxy = urlsplit(FIXED_PROXY)
            conn = http.client.HTTPSConnection(host, timeout=self._timeout)
            conn.auto_open = 0
            try:
                with closing(
                    http.client.HTTPConnection(proxy.hostname, proxy.port, timeout=self._timeout)
                ) as tunnel:
                    tunnel.set_tunnel(target, 443)
                    try:
                        tunnel.connect()
                    except (OSError, http.client.HTTPException):
                        if body is None and retries < self._retries:
                            retries += 1
                            continue
                        raise ValueError("固定采集代理连接失败") from None
                    self.raise_if_cancelled()
                    conn.sock = ssl.create_default_context().wrap_socket(tunnel.sock, server_hostname=host)
                    headers = self._headers if host == self._domains[0] else {}
                    if self._session and host == self._domains[0] and not referer:
                        headers = checked_headers(self.headers)
                        if self.cookies:
                            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
                    if referer:
                        headers = {"Referer": referer}
                    if proxy_dns and not any(key.lower() == "user-agent" for key in headers):
                        headers = {**headers, "User-Agent": "CSI-Collector"}
                    if body is not None:
                        headers = {k: v for k, v in headers.items() if k.lower() != "content-type"}
                        headers["Content-Type"] = (
                            "application/x-www-form-urlencoded" if form else "application/json"
                        )
                    self.raise_if_cancelled()
                    conn.request(
                        "POST" if body is not None else "GET",
                        urlunsplit(("", "", parts.path or "/", parts.query, "")),
                        body=body,
                        headers=headers,
                    )
                    self.request_stats["sent"] += 1
                    with conn.getresponse() as response:
                        if self._session and host == self._domains[0] and not referer:
                            for key, value in response.getheaders():
                                if key.lower() != "set-cookie":
                                    continue
                                updated = SimpleCookie()
                                try:
                                    updated.load(value)
                                except CookieError:
                                    continue
                                for name, cookie in updated.items():
                                    if cookie["max-age"] == "0":
                                        self.cookies.pop(name, None)
                                    else:
                                        self.cookies[name] = cookie.value
                        if response.status in {301, 302, 303, 307, 308} and response.getheader("Location"):
                            url = urljoin(url, response.getheader("Location"))
                            if form:
                                if urlsplit(url).hostname != self._domains[0] or (
                                    body is not None and response.status not in (302, 303)
                                ):
                                    raise ValueError("禁止跨站跳转或重放表单")
                                body = None
                            elif body is not None:
                                raise ValueError("JSON 请求禁止重定向")
                            hop += 1
                            retries = 0
                            continue
                        if response.status in {502, 503, 504} and body is None and retries < self._retries:
                            retries += 1
                            continue
                        if response.status != 200:
                            if referer:
                                raise OSError("图片请求失败")
                            raise CollectorHTTPError(response)
                        data = bytearray()
                        while chunk := response.read1(65536):
                            self.raise_if_cancelled()
                            data.extend(chunk)
                            if len(data) > 4 * 1024 * 1024:
                                raise ValueError("页面超过大小限制")
                        if referer:
                            try:
                                return url, image_uri(response.headers.get_content_type(), data)
                            except ValueError as exc:
                                raise OSError("图片响应无效") from exc
                        if encoding == "auto-cn":
                            if response.headers.get_content_charset() in {"gb2312", "gbk", "gb18030"}:
                                return url, data.decode("gb18030")
                            try:
                                return url, data.decode("utf-8-sig")
                            except UnicodeDecodeError:
                                return url, data.decode("gb18030")
                        return url, data.decode("utf-8")
            except (TimeoutError, ConnectionError, http.client.IncompleteRead):
                # 只重试幂等读取，每次都重新校验、限速并消耗站点预算。
                if body is not None or retries >= self._retries:
                    raise OSError("采集连接中断或超时") from None
                retries += 1
            finally:
                conn.close()
        raise ValueError("重定向次数超过限制")

    def html(self, url: str, *, encoding: str = "utf-8", detail: bool = False, auxiliary: bool = False):
        """按需加载共享环境的 HTML 解析器，返回最终地址和文档。"""
        from bs4 import BeautifulSoup

        final, text = self.get(url, encoding=encoding, detail=detail, auxiliary=auxiliary)
        return final, BeautifulSoup(text, "html.parser")


def image_uri(mime: str, data: bytes) -> str:
    """仅编码有内容的常见位图，拒绝非图片响应与超限数据。"""
    if (
        mime not in ("image/jpeg", "image/png", "image/gif", "image/webp", "image/avif", "image/bmp")
        or not 0 < len(data) <= 4 * 1024 * 1024
    ):
        raise ValueError("图片类型或大小无效")
    return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")
