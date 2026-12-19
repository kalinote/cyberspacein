"""代码型采集器契约和发布行为，不启动真实请求或队列。"""

import json
from unittest.mock import MagicMock, Mock

import pytest

from csi_base_component_sdk import ComponentCancelled, ComponentContext, ComponentFailure, ComponentTimedOut
from csi_base_component_sdk.backend_client import AccountRetry
from csi_base_component_sdk.collector import CollectorContext, validate_manifest
from csi_base_component_sdk.collector.main import run

MANIFEST = {
    "id": "news",
    "name": "新闻",
    "type": "collector",
    "spec_version": "1.0",
    "runtime": "python",
    "version": "1.0.0",
    "domains": ["example.org"],
    "capabilities": ["default", "keyword"],
    "output": {"type": "article", "schema_version": "1.0"},
}
ITEM = {
    "uuid": "record",
    "source_id": "1",
    "data_version": 1,
    "entity_type": "article",
    "platform": "新闻",
    "url": "https://example.org/1",
    "raw_content": "正文",
    "crawled_at": "2026-12-15 12:00:00",
}
NYTIMES = {**MANIFEST, "id": "nytimes_cn_news", "domains": ["cn.nytimes.com"]}
WFORUM = {**MANIFEST, "id": "wforum", "domains": ["www.wforum.com", "wforum.com"]}


def test_account_feedback_is_independent_from_read_access():
    """单站点反馈不能越权取凭据、指定账号或绕过取消和离线限制。"""
    check = Mock()
    reporter = Mock(return_value={"applied": True})
    site = CollectorContext(MANIFEST, {}, {}, check, account_reporter=reporter)
    assert site.report_account_status("limited", retry_after=600)["applied"]
    assert check.call_count == 2
    with pytest.raises(RuntimeError):
        site.get_credentials()
    with pytest.raises(TypeError):
        site.report_account_status("expired", account_id="other")
    for blocked in (CollectorContext(MANIFEST, {}, {}, check),
                    CollectorContext(MANIFEST, {}, {}, check, {}, account_reporter=reporter)):
        with pytest.raises(RuntimeError):
            blocked.report_account_status("expired")
    check.side_effect = ComponentCancelled("停止")
    with pytest.raises(ComponentCancelled):
        site.report_account_status("risk")
    reporter.assert_called_once_with("news", "limited", 600)


def test_collector_account_access_is_bound_and_cancellable():
    """离线、未授权和已取消的采集器都不能触发账号请求。"""
    check = Mock()
    reader = Mock(return_value={"items": [1]})
    site = CollectorContext(MANIFEST, {}, {}, check, credential_reader=reader)
    assert site.get_credentials() == {"items": [1]}
    assert check.call_count == 2
    with pytest.raises(RuntimeError):
        CollectorContext(MANIFEST, {}, {}, check).get_credentials()
    with pytest.raises(RuntimeError):
        CollectorContext(MANIFEST, {}, {}, check, {}, credential_reader=reader).get_credentials()
    check.side_effect = ComponentCancelled("停止")
    with pytest.raises(ComponentCancelled):
        site.get_credentials()
    reader.assert_called_once_with("news")


def test_credentials_preserve_custom_fields_and_do_not_select_an_account():
    """凭据原样交付当前站点，采集器不能传入其他账号标识。"""
    credentials = {"application": {"api_id": "sample"}, "account": {"custom": "x", "session": "a\nb"}}
    reader = Mock(return_value=credentials)
    site = CollectorContext(MANIFEST, {}, {}, Mock(), credential_reader=reader)
    assert site.has_credentials and site.get_credentials() == credentials
    reader.assert_called_once_with("news")
    with pytest.raises(TypeError):
        site.get_credentials(account_id="other")
    assert not CollectorContext(MANIFEST, {}, {}, Mock(), {}, credential_reader=reader).has_credentials


def test_account_backoff_cancels_before_next_request():
    """账号等待期可以立即停止，不重复发送不确定结果的请求。"""
    check = Mock(side_effect=[None, ComponentCancelled("取消")])
    reader = Mock(side_effect=AccountRetry(900))
    site = CollectorContext(MANIFEST, {}, {}, check, credential_reader=reader)
    with pytest.raises(ComponentCancelled):
        site.get_credentials()
    reader.assert_called_once_with("news")
    reader.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        CollectorContext(MANIFEST, {}, {}, Mock(), credential_reader=reader).get_credentials()
    assert reader.call_count == 2


@pytest.fixture
def group(tmp_path, monkeypatch):
    """创建两个同名入口、互相隔离的站点。"""
    paths = {}
    for name in ("first", "second"):
        path = tmp_path / name
        path.mkdir()
        paths[name] = str(path)
        (path / "manifest.json").write_text(json.dumps({**MANIFEST, "id": name}))
        (path / "collector.py").write_text(
            f"def collect(ctx):\n    assert ctx.site == '{name}'\n"
            f"    yield {dict(ITEM, spider_name=name)!r}\n",
            encoding="utf8",
        )
    monkeypatch.setenv("CSI_COLLECTOR_PATHS", json.dumps(paths))
    ctx = ComponentContext(
        "a",
        "n",
        "run",
        "component",
        1,
        {},
        {"platforms": {"type": "value", "value": ["first", "second", "first"]}},
        {
            "articles": {"type": "reference", "streams": [{"queue_name": "a"}], "value": "ignored"},
            "legacy": {"type": "reference", "value": ["a", "b"]},
        },
        Mock(),
    )
    ctx._rabbitmq = Mock()
    ctx._rabbitmq.send_messages_batch.return_value = 2
    return ctx


def test_stream_and_close_owner(group):
    """同一记录只发送一次，不同站点投递 ID 不重复，关闭由外层负责。"""
    result = run(group)
    assert result["success_spiders"] == ["first", "second"]
    assert result["total_items_scraped"] == 2 and group.has_successful_result
    assert set(result["request_stats"]) == {"first", "second"}
    calls = group.rabbitmq.send_messages_batch.call_args_list
    assert len(calls) == 2 and len({call.kwargs["message_id"] for call in calls}) == 2
    assert all(call.args[0] == ["a", "b"] for call in calls)
    group.rabbitmq.close_reference_outputs.assert_not_called()


def test_site_failure_and_zero(group, tmp_path):
    """空结果可成功，单站异常不回显异常文本，全部失败应中止。"""
    (tmp_path / "first/collector.py").write_text("def collect(ctx):\n    raise ValueError('private')\n")
    (tmp_path / "second/collector.py").write_text("def collect(ctx):\n    return iter(())\n")
    result = run(group)
    assert result["success_spiders"] == ["second"] and result["total_items_scraped"] == 0
    assert "private" not in str(result) and not group.has_successful_result
    assert result["request_stats"]["first"]["total"] == 0
    assert result["failed_spiders"][0]["code"] == "unknown"
    (tmp_path / "second/collector.py").write_text("def collect(ctx):\n    yield {'bad': True}\n")
    with pytest.raises(ComponentFailure, match="全部采集器失败") as error:
        run(group)
    assert "不符合协议" in str(error.value) and "private" not in str(error.value)


@pytest.mark.parametrize("failure", [1, RuntimeError("private")])
def test_partial_delivery_is_fatal(group, failure):
    """另一站已经成功也不能掩盖部分投递失败。"""
    group.rabbitmq.send_messages_batch.side_effect = [2, failure]
    with pytest.raises(ComponentFailure, match="message_id=") as error:
        run(group)
    assert "private" not in str(error.value)


@pytest.mark.parametrize("error", [ComponentTimedOut, ComponentCancelled])
def test_cancel_during_publication(group, error):
    """超时与取消必须穿透站点聚合，后续站点不得继续发布。"""
    group.rabbitmq.send_messages_batch.side_effect = error("停止")
    with pytest.raises(error):
        run(group)
    assert not group.has_successful_result
    group.rabbitmq.send_messages_batch.assert_called_once()


@pytest.mark.parametrize(
    "change",
    [
        {"runtime": "shell"},
        {"domains": ["*"]},
        {"domains": ["127.0.0.1"]},
        {"token": "forbidden"},
        {"spec_version": "9"},
        {"capabilities": ["other"]},
    ],
)
def test_manifest(change):
    """拒绝命令、私有配置和未声明的协议能力。"""
    with pytest.raises(ValueError):
        validate_manifest({**MANIFEST, **change})


def test_http_boundary(monkeypatch):
    """离线缺页不访问网络，线上请求和跳转均验证目标。"""
    import socket

    dns = Mock(return_value=[(None, None, None, None, ("127.0.0.1", 443))])
    monkeypatch.setattr(socket, "getaddrinfo", dns)
    site = CollectorContext(MANIFEST, {"page": 500}, {}, Mock(), {})
    assert site.page_limit == 100
    assert site.allows("https://foo.example.org/a")
    for url in (
        "http://example.org",
        "https://badexample.org",
        "https://example.org:444",
        "https://x@example.org",
    ):
        assert not site.allows(url)
    with pytest.raises(ValueError, match="样本"):
        site.get("https://example.org")
    dns.assert_not_called()
    online = CollectorContext(MANIFEST, {}, {}, Mock())
    with pytest.raises(ValueError, match="地址"):
        online.get("https://example.org")


def test_resources_and_streaming(group, tmp_path, monkeypatch):
    """第一个站点的输出应在下一站开始前确认，资源只影响对应站点。"""
    monkeypatch.setenv("CSI_COLLECTOR_CONCURRENCY", "1")
    group.inputs["resources_config"] = {"type": "value", "value": {"first": {"sections": ["栏目"]}}}
    marker = tmp_path / "ack"
    group.rabbitmq.send_messages_batch.side_effect = lambda *args, **kwargs: marker.touch() or 2
    (tmp_path / "first/collector.py").write_text(
        "def collect(ctx):\n    assert ctx.sections == ['栏目']\n"
        f"    yield {dict(ITEM, spider_name='first')!r}\n",
        encoding="utf8",
    )
    (tmp_path / "second/collector.py").write_text(
        "from pathlib import Path\ndef collect(ctx):\n    assert ctx.sections == ['__default__']\n"
        f"    assert Path({str(marker)!r}).exists()\n    return iter(())\n",
        encoding="utf8",
    )
    result = run(group)
    assert not result["failed_spiders"]
    assert result["item_counts"] == {"first": 1, "second": 0}


def test_no_reference(group):
    """没有下游时不创建 RabbitMQ 连接。"""
    group.outputs.clear()
    assert run(group)["total_items_scraped"] == 2
    group.rabbitmq.send_messages_batch.assert_not_called()


def test_redirect_guard_and_credentials(monkeypatch):
    """跳转至子域不携带主域凭据，越界跳转在下一次连接前拒绝。"""
    from csi_base_component_sdk.collector import context

    connection = MagicMock()
    first, second = MagicMock(status=302), MagicMock(status=302)
    first.getheader.return_value = "https://sub.example.org/post"
    second.getheader.return_value = "https://other.example.net/"
    connection.return_value.getresponse.return_value.__enter__.side_effect = [first, second]
    monkeypatch.setattr(context.http.client, "HTTPSConnection", connection)
    monkeypatch.setattr(
        context.socket, "getaddrinfo", Mock(return_value=[(None, None, None, None, ("1.1.1.1", 443))])
    )
    monkeypatch.setattr(context.http.client, "HTTPConnection", MagicMock())
    monkeypatch.setattr(context.ssl, "create_default_context", MagicMock())
    site = CollectorContext(MANIFEST, {}, {"cookies": {"session": "sample"}}, Mock())
    with pytest.raises(ValueError, match="请求目标"):
        site.get("https://example.org/")
    assert site.request_stats["listing"] == site.request_stats["redirect"] == 1
    assert site.request_stats["sent"] == site.request_stats["total"] == 2
    first_call, second_call = connection.return_value.request.call_args_list
    assert first_call.kwargs["headers"]["Cookie"] == "session=sample"
    assert second_call.kwargs["headers"] == {}


def test_json_samples(monkeypatch):
    """同一接口按请求体匹配页面，缺失、重复、越界和超限时不访问网络。"""
    from csi_base_component_sdk.collector import context

    dns = Mock(side_effect=AssertionError("离线模式禁止联网"))
    monkeypatch.setattr(context.socket, "getaddrinfo", dns)
    url = "https://example.org/api"
    rows = [{"request": {"q": "样本", "page": i}, "response": {"number": i}} for i in (1, 2)]
    old = CollectorContext(MANIFEST, {}, {}, Mock(), {})
    with pytest.raises(ValueError):
        old.post_json(url, {})
    with pytest.raises(ValueError):
        old.html(url, encoding="auto-cn")
    site = CollectorContext({**MANIFEST, "spec_version": "1.1"}, {}, {}, Mock(), {url: rows})
    assert site.post_json(url, {"page": 2, "q": "样本"}) == {"number": 2}
    for invalid in ({"page": 3}, {"q": "x" * 65536}, {"page": float("nan")}):
        with pytest.raises(ValueError):
            site.post_json(url, invalid)
    with pytest.raises(ValueError, match="请求目标"):
        site.post_json("https://other.example.net", {})
    rows.append(rows[0])
    with pytest.raises(ValueError, match="重复"):
        site.post_json(url, rows[0]["request"])
    dns.assert_not_called()


def test_extended_transport(monkeypatch):
    """验证旧编码识别、实际 JSON 请求头与禁止重放规则。"""
    from csi_base_component_sdk.collector import context

    connection = MagicMock()
    monkeypatch.setattr(context.http.client, "HTTPSConnection", connection)
    monkeypatch.setattr(
        context.socket, "getaddrinfo", Mock(return_value=[(None, None, None, None, ("1.1.1.1", 443))])
    )
    monkeypatch.setattr(context.http.client, "HTTPConnection", MagicMock())
    monkeypatch.setattr(context.ssl, "create_default_context", MagicMock())
    monkeypatch.setattr(context.time, "monotonic", Mock(side_effect=range(0, 100, 2)))
    response = connection.return_value.getresponse.return_value.__enter__.return_value
    response.status = 200
    url = "https://example.org/api?p=1"
    site = CollectorContext(
        {**MANIFEST, "spec_version": "1.1"}, {}, {"headers": {"content-type": "text/plain"}}, Mock()
    )
    for charset, codec in [("gb2312", "gbk"), (None, "gbk"), (None, "utf-8")]:
        response.headers.get_content_charset.return_value = charset
        response.read1.side_effect = ["中文样本".encode(codec), b""]
        assert site.get(url, encoding="auto-cn")[1] == "中文样本"
    response.read1.side_effect = [b'{"ok":true}', b""]
    assert site.post_json(url, {"word": "样本"}) == {"ok": True}
    call = connection.return_value.request.call_args
    assert call.args == ("POST", "/api?p=1")
    assert call.kwargs["headers"] == {"Content-Type": "application/json"}
    assert json.loads(call.kwargs["body"]) == {"word": "样本"}
    response.status = 307
    response.getheader.return_value = "https://sub.example.org/api"
    with pytest.raises(ValueError, match="重定向"):
        site.post_json(url, {})
    assert connection.call_count == 5
    image_site = CollectorContext({**MANIFEST, "spec_version": "1.2"}, {}, {"cookies": "private"}, Mock())
    response.status = 200
    response.read1.side_effect = [b"abc", b""]
    response.headers.get_content_type.return_value = "image/png"
    assert image_site.image_data_uri(url, url) == "data:image/png;base64,YWJj"
    assert connection.return_value.request.call_args.kwargs["headers"] == {"Referer": url}


def test_image_samples():
    """验证协议、来源和离线图片类型限制。"""
    url = "https://example.org/picture"
    entries = {url: {"base64": "YWJj", "content_type": "image/png"}}
    site = CollectorContext({**MANIFEST, "spec_version": "1.2"}, {}, {}, Mock(), entries)
    assert site.image_data_uri(url, url) == "data:image/png;base64,YWJj"
    with pytest.raises(ValueError):
        CollectorContext(MANIFEST, {}, {}, Mock(), entries).image_data_uri(url, url)
    with pytest.raises(ValueError):
        site.image_data_uri(url, "https://badexample.org")
    entries[url]["content_type"] = "text/html"
    with pytest.raises(ValueError):
        site.image_data_uri(url, url)


def test_forum_output(group, tmp_path, monkeypatch):
    """论坛清单只接受匹配的主帖和回复，禁止错误的父级关系。"""
    output = {"type": "forum", "schema_version": "1.0"}
    with pytest.raises(ValueError):
        validate_manifest({**MANIFEST, "output": output})
    site = tmp_path / "first"
    monkeypatch.setenv("CSI_COLLECTOR_PATHS", json.dumps({"first": str(site)}))
    group.inputs["platforms"]["value"] = ["first"]
    (site / "manifest.json").write_text(
        json.dumps({**MANIFEST, "spec_version": "1.2", "id": "first", "output": output})
    )
    row = dict(
        ITEM,
        spider_name="first",
        entity_type="forum",
        topic_id="topic",
        parent_id="1",
        floor=1,
        thread_type="thread",
    )
    for change in ({}, {"parent_id": "other"}, {"entity_type": "article"}, {"topic_id": ""}, {"floor": True}):
        (site / "collector.py").write_text(
            f"def collect(ctx):\n    yield {dict(row, **change)!r}\n", encoding="utf8"
        )
        if change:
            with pytest.raises(ComponentFailure):
                run(group)
        else:
            assert run(group)["total_items_scraped"] == 1
    group.rabbitmq.send_messages_batch.assert_called_once()


def test_form_transport(monkeypatch):
    """验证表单跳转和 Cookie 轮换，凭据不发往子域名。"""
    from csi_base_component_sdk.collector import context

    connection = MagicMock()
    monkeypatch.setattr(context.http.client, "HTTPSConnection", connection)
    monkeypatch.setattr(
        context.socket, "getaddrinfo", Mock(return_value=[(None, None, None, None, ("1.1.1.1", 443))])
    )
    monkeypatch.setattr(context.http.client, "HTTPConnection", MagicMock())
    monkeypatch.setattr(context.ssl, "create_default_context", MagicMock())
    monkeypatch.setattr(context.time, "monotonic", Mock(side_effect=range(0, 100, 2)))
    response = connection.return_value.getresponse.return_value.__enter__.return_value

    url = "https://example.org/search"
    site = CollectorContext(
        {**MANIFEST, "spec_version": "1.3"},
        {},
        {"headers": {"Cookie": "name=sample", "Authorization": "sample"}, "cookies": {"ct0": "before"}},
        Mock(),
    )
    response.getheaders.return_value = [("Set-Cookie", "ct0=after; Secure")]
    response.getheader.return_value = "/result"
    response.read1.side_effect = [b"<p>ok</p>", b"", b"ok", b""]
    response.status = 302
    second = MagicMock(status=200)
    second.read1.side_effect = [b"<p>ok</p>", b"", b"ok", b""]
    connection.return_value.getresponse.return_value.__enter__.side_effect = [
        response,
        second,
        second,
        response,
        response,
    ]
    final, doc = site.post_form(url, {"q": "a b"})
    assert final == "https://example.org/result" and doc.p.text == "ok"
    site.get("https://sub.example.org/result")
    first, redirected, sub = connection.return_value.request.call_args_list
    assert first.kwargs["body"] == b"q=a+b" and first.kwargs["headers"]["Cookie"] == "name=sample; ct0=before"
    assert (
        redirected.args == ("GET", "/result")
        and redirected.kwargs["headers"]["Cookie"] == "name=sample; ct0=after"
    )
    assert sub.kwargs["headers"] == {}
    response.getheader.return_value = "https://sub.example.org/"
    with pytest.raises(ValueError, match="跨站"):
        site.post_form(url, {"q": "a"})
    response.status = 307
    response.getheader.return_value = "/again"
    with pytest.raises(ValueError, match="重放"):
        site.post_form(url, {"q": "a"})


def test_post_output(group, tmp_path, monkeypatch):
    """贴文要求完整正文，回复和转发需要关联编号。"""
    output = {"type": "post", "schema_version": "1.0"}
    with pytest.raises(ValueError):
        validate_manifest({**MANIFEST, "spec_version": "1.2", "output": output})
    site = tmp_path / "first"
    monkeypatch.setenv("CSI_COLLECTOR_PATHS", json.dumps({"first": str(site)}))
    group.inputs["platforms"]["value"] = ["first"]
    (site / "manifest.json").write_text(
        json.dumps({**MANIFEST, "spec_version": "1.3", "id": "first", "output": output})
    )
    row = dict(
        ITEM, spider_name="first", entity_type="post", post_type="reply", clean_content="正文", parent_id="2"
    )
    for change in ({}, {"parent_id": ""}, {"clean_content": " "}, {"post_type": "other"}):
        (site / "collector.py").write_text(
            f"def collect(ctx):\n    yield {dict(row, **change)!r}\n", encoding="utf8"
        )
        if change:
            with pytest.raises(ComponentFailure):
                run(group)
        else:
            assert run(group)["total_items_scraped"] == 1
    group.rabbitmq.send_messages_batch.assert_called_once()


def test_article_comparison(group, tmp_path, monkeypatch):
    """核对实际 GET 顺序、重复输出、缺失文章和脱敏报告。"""
    group.outputs.clear()
    group.inputs["platforms"]["value"] = ["first"]
    page = "https://example.org/feed?key=private"
    link = "https://example.org/1"
    preview = tmp_path / "preview"
    monkeypatch.setenv("CSI_COLLECTOR_PATHS", json.dumps({"first": str(tmp_path / "first")}))
    monkeypatch.setenv("CSI_SAMPLE_PREVIEW", str(preview))
    monkeypatch.setenv("CSI_COLLECTOR_OFFLINE", "1")
    group.config.update(
        samples={"first": {page: "[]"}},
        article_expectations={"pages": [page], "articles": {link: {"title": "标题", "contains": "正文"}}},
    )
    item = dict(ITEM, spider_name="first", title="标题")
    source = tmp_path / "first" / "collector.py"
    source.write_text(f"def collect(ctx):\n    ctx.get({page!r})\n    yield {item!r}\n", encoding="utf8")
    assert run(group)["total_items_scraped"] == 1
    report = tmp_path / "preview.check"
    assert json.loads(report.read_bytes())["errors"] == 0
    group.config["article_expectations"]["articles"][link]["title"] = "不匹配"
    group.config["article_expectations"]["articles"]["https://example.org/2?key=private"] = {}
    group.config["article_expectations"]["pages"].append("https://example.org/page2")
    source.write_text(source.read_text("utf8") + f"    yield {item!r}\n", encoding="utf8")
    with pytest.raises(ComponentFailure):
        run(group)
    assert {v["reason"] for v in json.loads(report.read_bytes())["issues"]} == {
        "标题不符",
        "漏采",
        "重复输出",
        "列表页顺序或数量不符",
    }
    assert b"private" not in report.read_bytes()
    group.config["samples"]["first"] = None
    with pytest.raises(ComponentFailure):
        run(group)


def test_detail_request_accounting(tmp_path, monkeypatch):
    """同站详情只统计一次，重复读取和未请求的预期详情均须提示。"""
    from csi_base_component_sdk.collector.checks import ArticleCheck

    page = "https://example.org/api"
    detail = "https://example.org/news?key=private"
    ctx = CollectorContext(MANIFEST, {}, {}, Mock(), {page: "[]", detail: "详情"})
    expected = {"pages": [page], "articles": {detail: {}}}
    check = ctx.article_check = ArticleCheck(ctx, expected)
    preview = tmp_path / "report"
    monkeypatch.setenv("CSI_SAMPLE_PREVIEW", str(preview))
    ctx.get(page)
    ctx.get(detail, detail=True)
    check.record(detail, "标题", "正文")
    check.finish()
    report = tmp_path / "report.check"
    result = json.loads(report.read_bytes())
    assert result["pages"] == result["detail_requests"] == result["unique_details"] == 1
    ctx.get(detail, detail=True)
    check.articles["https://example.org/missing"] = {}
    with pytest.raises(ValueError):
        check.finish()
    assert {item["reason"] for item in json.loads(report.read_bytes())["issues"]} == {
        "重复请求详情",
        "未请求详情",
        "漏采",
    }
    assert "private" not in report.read_text("utf8")


@pytest.mark.parametrize(
    "reason,code",
    [
        ("分页结束字段缺失或不是布尔值", "pagination"),
        ("下一页游标无效", "pagination"),
        ("缺少离线页面样本", "sample"),
        ("站点请求预算耗尽，次数不符合站点约束", "budget"),
        ("未匹配独立的详情标题与正文", "detail"),
        ("文章数组路径无效", "listing"),
        ("包含令牌的未知错误", "unknown"),
    ],
)
def test_safe_failure_codes(reason, code):
    """只返回固定诊断分类，避免直接暴露站点异常内容。"""
    from csi_base_component_sdk.collector.diagnostics import failure_code

    assert failure_code(ValueError(reason)) == code


@pytest.mark.parametrize("ext", ["json", "jsonl", "csv", "xml"])
def test_export_group(group, tmp_path, monkeypatch, ext):
    """导出分组结果并验证每个格式可解析，禁止重跑覆盖同名运行。"""
    import csv
    from xml.etree import ElementTree

    root = tmp_path / "exports"
    root.mkdir()
    monkeypatch.setenv("CSI_COLLECTOR_EXPORT_DIR", str(root))
    group.config["output"] = "日报/文章." + ext
    row = dict(ITEM, spider_name="second", title="=演示", raw_content="<正文>\n&文本", images=["截图"])
    (tmp_path / "second/collector.py").write_text(f"def collect(ctx):\n    yield {row!r}\n", encoding="utf8")
    result = run(group)
    assert result["output_file"] == "run/日报/文章." + ext
    path = root / result["output_file"]
    if ext == "csv":
        with path.open(encoding="utf-8-sig", newline="") as reader:
            rows = list(csv.DictReader(reader))
        second = next(r for r in rows if r["spider_name"] == "second")
        assert second["title"] == "'=演示" and json.loads(second["images"]) == ["截图"]
    elif ext == "xml":
        rows = [{col.tag: col.text for col in record} for record in ElementTree.parse(path).getroot()]
    elif ext == "jsonl":
        rows = [json.loads(line) for line in path.read_text("utf8").splitlines()]
    else:
        rows = json.loads(path.read_bytes())
    assert sorted(r["spider_name"] for r in rows) == ["first", "second"]
    assert next(r for r in rows if r["spider_name"] == "second")["raw_content"] == row["raw_content"]
    published = [c.args[1] for c in group.rabbitmq.send_messages_batch.call_args_list]
    assert row in published and len(published) == 2
    before = path.read_bytes()
    with pytest.raises(ComponentFailure, match="禁止覆盖"):
        run(group)
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "path",
    [
        "/other.json",
        "../other.jsonl",
        "a/../other.xml",
        r"C:\file.csv",
        r"\\server\dir\file.csv",
        "a//a.xml",
        "./data.csv",
        "con.csv",
        "a.exe",
        "null\u0000.json",
        True,
    ],
)
def test_export_bounds(group, tmp_path, monkeypatch, path):
    """非法路径、设备、类型和扩展名均需在投递前拒绝。"""
    monkeypatch.setenv("CSI_COLLECTOR_EXPORT_DIR", str(tmp_path))
    group.config["output"] = path
    with pytest.raises(ComponentFailure, match="导出"):
        run(group)
    assert not (tmp_path / "run").exists()
    group.rabbitmq.send_messages_batch.assert_not_called()


def test_export_offline_and_abort(group, tmp_path, monkeypatch):
    """离线不产生业务文件，投递中断或取消时不留下最终文件或临时文件。"""
    root = tmp_path / "exports"
    root.mkdir()
    monkeypatch.setenv("CSI_COLLECTOR_EXPORT_DIR", str(root))
    group.config["output"] = "test.json"
    group.rabbitmq.send_messages_batch.side_effect = [2, 0, ComponentCancelled("取消")]
    for error in (ComponentFailure, ComponentCancelled):
        with pytest.raises(error):
            run(group)
        assert not list(root.iterdir())
    group.outputs.clear()
    monkeypatch.setenv("CSI_COLLECTOR_OFFLINE", "1")
    assert "output_file" not in run(group)
    assert not list(root.iterdir())


def test_export_missing_root_and_existing_directory(group, tmp_path, monkeypatch):
    """缺少执行服务的授权目录或目录已存在时不尝试自行创建或复用。"""
    monkeypatch.delenv("CSI_COLLECTOR_EXPORT_DIR", raising=False)
    group.config["output"] = "test.json"
    with pytest.raises(ComponentFailure, match="导出目录"):
        run(group)
    monkeypatch.setenv("CSI_COLLECTOR_EXPORT_DIR", str(tmp_path))
    (tmp_path / "run").mkdir()
    with pytest.raises(ComponentFailure, match="禁止覆盖"):
        run(group)
    group.rabbitmq.send_messages_batch.assert_not_called()


def test_parallel_sites_with_single_publisher(group, tmp_path, monkeypatch):
    """主线程先初始化解析器，再并发运行两个相互等待的站点并独占消息投递。"""
    import sys
    import threading
    from unittest.mock import patch

    barrier = threading.Barrier(2, timeout=4)
    monkeypatch.setattr(threading, "_csi_barrier", barrier, raising=False)
    monkeypatch.setenv("CSI_COLLECTOR_CONCURRENCY", "2")
    calls = []

    def publish(*args, **kwargs):
        """记录队列调用线程并模拟全部队列确认。"""
        calls.append(threading.get_ident())
        return 2

    group.rabbitmq.send_messages_batch.side_effect = publish
    monkeypatch.syspath_prepend(str(tmp_path))
    (tmp_path / "bs4.py").write_text("import threading\nloaded_by = threading.get_ident()\n", encoding="utf8")
    for name in ("first", "second"):
        (tmp_path / name / "collector.py").write_text(
            "import bs4, threading\ndef collect(ctx):\n    threading._csi_barrier.wait()\n"
            f"    yield {dict(ITEM, spider_name=name)!r}\n",
            encoding="utf8",
        )
    with patch.dict(sys.modules):
        sys.modules.pop("bs4", None)
        result = run(group)
        assert sys.modules["bs4"].loaded_by == threading.get_ident()
    assert result["success_spiders"] == ["first", "second"]
    assert calls == [threading.get_ident()] * 2


@pytest.mark.parametrize("key", ["proxy", "proxy_url"])
def test_no_task_proxy_override(group, key):
    """任务输入不能把其他站点的请求或凭证发往用户指定的地址。"""
    if key == "proxy":
        group.inputs["resources_config"] = {"type": "value", "value": {"second": {"proxy": "http://other"}}}
    else:
        group.config[key] = "http://other"
    with pytest.raises(ComponentFailure, match="固定采集出口"):
        run(group)
    group.rabbitmq.send_messages_batch.assert_not_called()


@pytest.fixture
def transport(monkeypatch):
    """构造不连接实际代理和目标的隧道、TLS 及 HTTP 响应。"""
    from csi_base_component_sdk.collector import context

    tunnel, connection, tls = MagicMock(), MagicMock(), MagicMock()
    monkeypatch.setattr(context.http.client, "HTTPConnection", tunnel)
    monkeypatch.setattr(context.http.client, "HTTPSConnection", connection)
    monkeypatch.setattr(context.socket, "getaddrinfo", Mock(return_value=[(0, 0, 0, "", ("1.1.1.1", 443))]))
    monkeypatch.setattr(context.socket, "create_connection", Mock(side_effect=AssertionError("禁止直连")))
    monkeypatch.setattr(context.ssl, "create_default_context", tls)
    monkeypatch.setattr(context.time, "monotonic", Mock(side_effect=range(0, 5000, 5)))
    response = connection.return_value.getresponse.return_value.__enter__.return_value
    response.status = 200
    response.read1.side_effect = [b"ok", b""]
    return tunnel, connection, tls, response


def test_proxy_tunnel_and_tls(transport, monkeypatch):
    """隧道使用公网地址，TLS 使用原域名，代理不接收网站凭据。"""
    tunnel, connection, tls, _ = transport
    monkeypatch.setenv("HTTPS_PROXY", "http://untrusted.example.org")
    site = CollectorContext(MANIFEST, {}, {"cookies": "test=1"}, Mock())
    assert site.get("https://example.org/path?a=1")[1] == "ok"
    tunnel.assert_called_once_with("192.168.31.200", 7890, timeout=10)
    tunnel.return_value.set_tunnel.assert_called_once_with("1.1.1.1", 443)
    tls.return_value.wrap_socket.assert_called_once_with(
        tunnel.return_value.sock, server_hostname="example.org"
    )
    assert connection.return_value.request.call_args.kwargs["headers"] == {"Cookie": "test=1"}
    assert connection.return_value.auto_open == 0
    tunnel.return_value.close.assert_called_once()
    connection.return_value.close.assert_called_once()


@pytest.mark.parametrize("manifest", [NYTIMES, WFORUM])
def test_proxy_dns_exact_site_and_tls(transport, monkeypatch, manifest):
    """仅将授权主机交给固定代理解析，保留 TLS 校验和站点请求头。"""
    tunnel, connection, tls, _ = transport
    dns = Mock(side_effect=AssertionError("授权主机不应由本地解析"))
    monkeypatch.setattr("socket.getaddrinfo", dns)
    headers = {"user-agent": "CSI-Test", "Cookie": "session=sample"}
    host = manifest["domains"][0]
    site = CollectorContext(manifest, {}, {"headers": headers}, Mock())
    assert site.get(f"https://{host}/")[1] == "ok"
    tunnel.assert_called_once_with("192.168.31.200", 7890, timeout=10)
    tunnel.return_value.set_tunnel.assert_called_once_with(host, 443)
    tls.return_value.wrap_socket.assert_called_once_with(
        tunnel.return_value.sock, server_hostname=host
    )
    assert connection.return_value.request.call_args.kwargs["headers"] == headers
    assert connection.return_value.auto_open == 0
    dns.assert_not_called()


@pytest.mark.parametrize("manifest", [NYTIMES, WFORUM])
def test_proxy_dns_redirect_and_scope(transport, monkeypatch, manifest):
    """子域跳转和其他站点不能继承主机授权，拒绝内网解析结果。"""
    tunnel, connection, _, response = transport
    dns = Mock(return_value=[(0, 0, 0, "", ("127.0.0.1", 443))])
    monkeypatch.setattr("socket.getaddrinfo", dns)
    response.status = 302
    host = manifest["domains"][0]
    response.getheader.return_value = f"https://sub.{host}/"
    site = CollectorContext(manifest, {}, {}, Mock())
    with pytest.raises(ValueError, match="站点地址"):
        site.get(f"https://{host}/")
    assert connection.return_value.request.call_args.kwargs["headers"] == {"User-Agent": "CSI-Collector"}
    assert site.request_stats["redirect"] == site.request_stats["sent"] == 1
    other = CollectorContext({**manifest, "id": "news"}, {"proxy_dns": True}, {}, Mock())
    with pytest.raises(ValueError, match="站点地址"):
        other.get(f"https://{host}/")
    assert [call.args[0] for call in dns.call_args_list] == [f"sub.{host}", host]
    tunnel.return_value.set_tunnel.assert_called_once_with(host, 443)


def test_proxy_dns_no_fallback(transport, monkeypatch):
    """离线模式和隧道故障均不回退到本地解析或直连。"""
    tunnel, connection, _, _ = transport
    monkeypatch.setattr("socket.getaddrinfo", Mock(side_effect=AssertionError("禁止回退")))
    url = "https://cn.nytimes.com/china/"
    assert CollectorContext(NYTIMES, {}, {}, Mock(), {url: "样本"}).get(url) == (url, "样本")
    tunnel.assert_not_called()
    tunnel.return_value.connect.side_effect = OSError()
    site = CollectorContext(NYTIMES, {}, {}, Mock())
    with pytest.raises(ValueError, match="固定采集代理"):
        site.get(url)
    assert site.request_stats["total"] == tunnel.call_count == 2
    assert site.request_stats["sent"] == 0
    connection.return_value.request.assert_not_called()


def test_proxy_failure_and_request_ceiling(transport):
    """隧道失败只有限重试，禁止直连，绝不能超过模板更低的预算。"""
    tunnel, connection, _, _ = transport
    tunnel.return_value.connect.side_effect = OSError("private")
    site = CollectorContext(MANIFEST, {}, {}, Mock())
    with pytest.raises(ValueError, match="固定采集代理") as exc:
        site.get("https://example.org")
    assert "private" not in str(exc.value)
    assert site.request_stats["sent"] == 0 and site.request_stats["total"] == tunnel.call_count == 2
    connection.return_value.request.assert_not_called()
    site.request_stats["limit"] = 3
    with pytest.raises(ValueError, match="预算"):
        site.get("https://example.org")
    assert site.request_stats["total"] == tunnel.call_count == 3


def test_retry_get_but_not_post(transport):
    """重试 GET 仍计入实际发送和用途，JSON POST 失败不重放。"""
    tunnel, connection, _, response = transport
    site = CollectorContext({**MANIFEST, "spec_version": "1.1"}, {}, {}, Mock())
    transient = MagicMock(status=503)
    connection.return_value.getresponse.return_value.__enter__.side_effect = [transient, response, transient]
    assert site.get("https://example.org", detail=True)[1] == "ok"
    assert site.request_stats["detail"] == site.request_stats["sent"] == 2
    with pytest.raises(ValueError, match="503"):
        site.post_json("https://example.org", {"page": 1})
    assert site.request_stats["listing"] == 1
    assert site.request_stats["total"] == tunnel.call_count == 3


def test_offline_proxy_never_connects(transport):
    """离线试跑不建立隧道，携带旧代理的样本也不能转为在线请求。"""
    tunnel, connection, _, _ = transport
    url = "https://example.org/"
    site = CollectorContext(MANIFEST, {}, {"proxy": "旧代理"}, Mock(), {url: "样本"})
    assert site.get(url) == (url, "样本")
    tunnel.assert_not_called()
    connection.assert_not_called()


def test_real_loopback_proxy_and_origin_tls(tmp_path, monkeypatch):
    """用回环代理验证实际 CONNECT、域名校验和凭据边界，不访问局域网或公网。"""
    import socket
    import ssl
    import threading
    from datetime import datetime, timedelta, timezone
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    pytest.importorskip("cryptography")
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from csi_base_component_sdk.collector import context

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "example.org")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("example.org")]), False)
        .sign(key, hashes.SHA256())
    )
    pem = cert.public_bytes(serialization.Encoding.PEM)
    bundle = tmp_path / "loopback.pem"
    bundle.write_bytes(
        pem
        + key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_tls.load_cert_chain(bundle)
    tunnels, requests, hosts = [], [], []
    server_tls.set_servername_callback(lambda sock, host, ctx: hosts.append(host))
    trust = ssl.create_default_context(cadata=pem.decode("ascii"))

    class Proxy(BaseHTTPRequestHandler):
        def do_CONNECT(self):
            """记录明文隧道请求，在隧道中模拟目标网站的加密响应。"""
            tunnels.append((self.path, dict(self.headers)))
            self.send_response_only(200)
            self.end_headers()
            self.close_connection = True
            try:
                with server_tls.wrap_socket(self.connection, server_side=True) as conn:
                    conn.settimeout(4)
                    payload = b""
                    while b"\r\n\r\n" not in payload:
                        block = conn.recv(4096)
                        if not block:
                            return
                        payload += block
                    requests.append(payload)
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
            except ssl.SSLError:
                # 域名不匹配时客户端应在发送 HTTP 数据前终止握手。
                return

    addrinfo = socket.getaddrinfo
    with ThreadingHTTPServer(("127.0.0.1", 0), Proxy) as proxy:

        def resolve(host, port, *args, **kwargs):
            """模拟 DNS，所有真实套接字仅允许连接本机代理。"""
            if host in {"example.org", "bad.example.org"}:
                assert port == 443
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 443))]
            assert (host, port) == proxy.server_address
            return addrinfo(host, port, *args, **kwargs)

        monkeypatch.setattr(socket, "getaddrinfo", resolve)
        monkeypatch.setattr(context, "FIXED_PROXY", f"http://127.0.0.1:{proxy.server_port}")
        monkeypatch.setattr(ssl, "create_default_context", lambda: trust)
        thread = threading.Thread(target=proxy.serve_forever, daemon=True)
        thread.start()
        try:
            site = CollectorContext(MANIFEST, {}, {"cookies": "test=1"}, Mock())
            assert site.get("https://example.org/a?k=2")[1] == "ok"
            with pytest.raises(ssl.SSLCertVerificationError):
                site.get("https://bad.example.org/a")
            assert site.request_stats["total"] == 2 and site.request_stats["sent"] == 1
        finally:
            proxy.shutdown()
            thread.join(5)
    assert [path for path, headers in tunnels] == ["1.1.1.1:443"] * 2
    assert all("Cookie" not in headers and "Authorization" not in headers for _, headers in tunnels)
    assert hosts == ["example.org", "bad.example.org"]
    assert len(requests) == 1 and requests[0].startswith(b"GET /a?k=2 HTTP/")
    assert b"Host: example.org\r\n" in requests[0] and b"Cookie: test=1\r\n" in requests[0]


def test_corrupt_site_stats_does_not_block_other_sites(group, tmp_path):
    """站点误覆盖统计时记录失败，其他站点照常结束，主线程能够收敛。"""
    (tmp_path / "first/collector.py").write_text(
        "def collect(ctx):\n    ctx.request_stats = None\n    return iter(())\n", encoding="utf8"
    )
    summary = run(group)
    assert summary["success_spiders"] == ["second"]
    assert summary["failed_spiders"][0]["name"] == "first"


@pytest.mark.parametrize("queue", ["false", "None", None, "", "legacy-queue"])
def test_legacy_queue_without_reference(group, queue):
    """旧空值不改变输出方式，非空直写队列必须显式改为引用输出。"""
    group.outputs.clear()
    group.config["rabbitmq_queue"] = queue
    if queue == "legacy-queue":
        with pytest.raises(ComponentFailure, match="Reference"):
            run(group)
    else:
        assert run(group)["total_items_scraped"] == 2
    group.rabbitmq.send_messages_batch.assert_not_called()
