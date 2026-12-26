"""统一采集入口，站点只产出记录，输出流由组件 Runner 统一关闭。"""

import importlib.util
import json
import os
import time
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread
from uuid import uuid4

from ..context import ComponentCancelled, ComponentFailure, ComponentTimedOut
from . import CollectorContext, validate_manifest
from ..messaging import MessageFailure, collect_page
from .context import FIXED_PROXY, TELEGRAM_FIELDS, collector_setting, values
from .diagnostics import MESSAGES, failure_code
from .export import CollectorExport


class DeliveryFailure(ComponentFailure):
    """一条数据未被全部输出队列确认，必须终止本次组件。"""


def _collect_site(ctx, name, folder, options, resource, offline, events, stop):
    """采集一个站点，每条记录等待主线程确认后才继续。

    Args:
        ctx: 组件运行上下文，不传递给站点代码。
        name: 清单中的站点标识。
        folder: 已核验的代码目录。
        options: 本次采集使用的公共参数。
        resource: 本站独立的资源设置。
        offline: 是否使用离线样本。
        events: 只向主线程发送已校验记录或结束通知。
        stop: 主线程停止后不可继续请求和投递。
    """

    def check():
        """检查业务取消、超时与同组输出失败引起的停止。"""
        ctx.raise_if_cancelled()
        if stop.is_set():
            raise ComponentCancelled("采集组已停止")

    start = time.monotonic()
    site = error = None
    confirmed = Event()
    try:
        check()
        path = Path(folder)
        manifest = json.loads((path / "manifest.json").read_bytes())
        validate_manifest(manifest)
        if manifest["id"] != name:
            raise ValueError("站点与清单不匹配")
        samples = (ctx.config.get("samples") or {}).get(name, {}) if offline else None
        if offline and not isinstance(samples, dict):
            raise ValueError("离线站点样本必须是对象")
        site = CollectorContext(
            manifest, options, resource, check, samples,
            credential_reader=getattr(ctx, "_credential_reader", None),
            account_reporter=getattr(ctx, "_account_reporter", None),
        )
        if manifest["runtime"] == "rules":
            from .rules import collect_articles, validate_rules

            rules = json.loads((path / "rules.json").read_bytes())
            validate_rules(rules, manifest["domains"])
            expected = None
            if offline and "rule_expectations" in ctx.config:
                expected = ctx.config["rule_expectations"]
                if not isinstance(expected, dict):
                    raise ValueError("离线规则预期必须为对象")
            records = collect_articles(site, rules, manifest["name"], expected=expected)
        else:
            if offline and "article_expectations" in ctx.config:
                from .checks import ArticleCheck

                if manifest["output"]["type"] != "article" or len(options["platforms"]) != 1:
                    raise ValueError("文章对照仅支持单个文章采集器")
                site.article_check = ArticleCheck(site, ctx.config["article_expectations"])
            spec = importlib.util.spec_from_file_location(f"csi_collector_{name}", path / "collector.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            records = collect_page(ctx, site, module) if name == "telegram" else module.collect(site)
        entity = manifest["output"]["type"]
        for index, item in enumerate(records):
            check()
            if entity == "message":
                if offline and index < 3 and (preview := os.getenv("CSI_SAMPLE_PREVIEW")):
                    row = {"source_id": item["kind"], "title": item["payload"].get("record_type", item["kind"])}
                    with Path(preview).open("a", encoding="utf8") as output:
                        output.write(json.dumps(row) + "\n")
                events.put((name, item, confirmed))
                while not confirmed.wait(0.1):
                    check()
                confirmed.clear()
                continue
            if (
                not isinstance(item, dict)
                or not all(isinstance(key, str) for key in item)
                or item.get("entity_type") != entity
                or item.get("spider_name") != name
                or type(item.get("data_version")) is not int
                or item["data_version"] != 1
                or not all(
                    isinstance(item.get(k), str) and item[k].strip()
                    for k in ("uuid", "source_id", "platform", "raw_content", "url", "crawled_at")
                )
                or not site.allows(item["url"])
            ):
                raise ValueError("采集输出不符合协议")
            if entity == "forum" and (
                not all(isinstance(item.get(k), str) and item[k].strip() for k in ("topic_id", "parent_id"))
                or item.get("thread_type") not in ("thread", "comment", "featured")
                or type(item.get("floor")) is not int
                or (
                    item["thread_type"] == "thread"
                    and (
                        item["floor"] != 1
                        or (
                            item["parent_id"] != item["source_id"]
                            and not (
                                manifest["spec_version"] == "1.3" and item["parent_id"] == item["topic_id"]
                            )
                        )
                    )
                )
            ):
                raise ValueError("论坛主题、父级或楼层不符合协议")
            if entity == "post" and (
                item.get("post_type") not in ("original", "reply", "repost")
                or not isinstance(item.get("clean_content"), str)
                or not item["clean_content"].strip()
                or (
                    item["post_type"] != "original"
                    and not (isinstance(item.get("parent_id"), str) and item["parent_id"].strip())
                )
            ):
                raise ValueError("贴文类型、正文或父级不符合协议")
            json.dumps(item, allow_nan=False)
            if site.article_check:
                body = item["raw_content"]
                if item["url"] in site.article_check.details and isinstance(item.get("clean_content"), str):
                    body = item["clean_content"]
                site.article_check.record(item["url"], item.get("title"), body)
            if offline and index < 3 and os.getenv("CSI_SAMPLE_PREVIEW"):
                preview = {
                    key: str(item.get(key, ""))[:500]
                    for key in ("source_id", "title", "section", "url", "raw_content")
                }
                if entity == "post":
                    preview.update(
                        post_type=item["post_type"],
                        parent_id=item.get("parent_id"),
                        raw_content=item["clean_content"][:500],
                    )
                if entity == "forum":
                    preview.update({k: item[k] for k in ("topic_id", "parent_id", "thread_type", "floor")})
                with Path(os.environ["CSI_SAMPLE_PREVIEW"]).open("a", encoding="utf8") as output:
                    output.write(json.dumps(preview, ensure_ascii=False) + "\n")
            events.put((name, item, confirmed))
            while not confirmed.wait(0.1):
                check()
            confirmed.clear()
            check()
        if site.article_check:
            site.article_check.finish()
    except BaseException as exc:
        error = exc
    finally:
        # 站点代码异常改写统计时也必须发送结束通知，防止主线程永久等待。
        raw_stats = getattr(site, "request_stats", None)
        stats = raw_stats.copy() if type(raw_stats) is dict else None
        if site is not None and stats is None and error is None:
            error = ValueError("站点请求统计无效")
        events.put((name, None, (error, stats, round(time.monotonic() - start, 3), getattr(site, "messaging_stats", None))))


def run(ctx) -> dict:
    """按冻结目录并发采集，主线程独占输出流和导出文件。

    Args:
        ctx: SDK 组件上下文，目录由执行服务注入，业务输入无权指定代码路径。
    """
    paths = json.loads(os.environ["CSI_COLLECTOR_PATHS"])
    offline = os.environ.get("CSI_COLLECTOR_OFFLINE") == "1"
    options = {
        key: ctx.get_config(key)
        for key in (
            "page",
            "output",
            "proxy_url",
            "rabbitmq_queue",
            "crawler_type",
            "keywords",
            "sections",
            "start_time",
            "end_time",
            "tweet_ids",
            "tweet_urls",
            "search_query_id",
            "search_features",
            "search_product",
        )
    }
    options.update(
        {k: v["value"] for k, v in ctx.inputs.items() if isinstance(v, dict) and v.get("type") == "value"}
    )
    platforms = values(options.get("platforms") or ctx.get_config("platforms"))
    resources = options.get("resources_config") or ctx.get_config("resources_config") or {}
    if not platforms or set(platforms) != set(paths):
        raise ComponentFailure("站点选择与已冻结制品不一致")
    queues = []
    for output in ctx.outputs.values():
        if output.get("type") != "reference":
            continue
        names = [
            s["queue_name"].strip() for s in output.get("streams") or [] if s.get("queue_name", "").strip()
        ]
        queues.extend(names or values(output.get("value")))
    queues = list(dict.fromkeys(queues))
    if offline and ctx.outputs:
        raise ComponentFailure("样本模式禁止连接业务输出")
    if not queues and any(v.get("type") == "reference" for v in ctx.outputs.values()):
        raise ComponentFailure("缺少有效的 Reference 输出队列")

    if not isinstance(resources, dict) or any(
        not isinstance(resources.get(name) or {}, dict) for name in platforms
    ):
        raise ComponentFailure("采集资源配置无效")
    if not offline:
        proxies = [options.get("proxy_url"), *((resources.get(n) or {}).get("proxy") for n in platforms)]
        if any(p and (not isinstance(p, str) or p.strip().rstrip("/") != FIXED_PROXY) for p in proxies):
            raise ComponentFailure("旧代理与固定采集出口不一致，请移除旧代理配置")
        queue = options.get("rabbitmq_queue")
        if not queues and queue and str(queue).strip().lower() not in {"", "false", "none"}:
            raise ComponentFailure("旧任务指定了独立队列，请改用 Reference 输出")
    if "telegram" in platforms:
        if platforms != ["telegram"] or ctx.inputs or resources or any(
            options.get(k) for k in ("output", "rabbitmq_queue", "proxy_url", "keywords", "sections")
        ):
            raise ComponentFailure("Telegram 仅支持独立采集节点")
        options.update({key: ctx.get_config(key) for key in TELEGRAM_FIELDS})
        mode = options["telegram_mode"]
        if not offline and (mode not in {"verify", "history", "incremental", "members", "refresh", "recheck", "media_backfill"}
                            or len(queues) != int(mode not in {"verify", "media_backfill"})
                            or not getattr(ctx, "_message_exchange", None)):
            raise ComponentFailure("请检查 Telegram 专用节点和入库连接")
        if mode == "media_backfill" and (offline or not options["media_enabled"]
                                         or "candidates" not in ctx.files.operations
                                         or options["media_dry_run"] != ("upload" not in ctx.files.operations)):
            raise ComponentFailure("补采需要已验收的在线 SDK、专用站点和文件授权")
    options["platforms"] = platforms
    capacity = 1 if offline else collector_setting("CONCURRENCY")
    # 不同站点并发首次导入 bs4 和 bs4.dammit 时可能发生循环等待。
    if capacity > 1 and len(platforms) > 1 and importlib.util.find_spec("bs4") is not None:
        importlib.import_module("bs4")
    pending = list(reversed(platforms))
    counts = dict.fromkeys(platforms, 0)
    failures, durations, request_stats = {}, {}, {}
    events = SimpleQueue()
    stop = Event()
    messaging = None
    export = None
    try:
        if options["output"] and not offline:
            export = CollectorExport(options["output"], ctx.component_run_id)
        while len(durations) < len(platforms):
            ctx.raise_if_cancelled()
            while pending and len(platforms) - len(pending) - len(durations) < capacity:
                name = pending.pop()
                Thread(
                    target=_collect_site,
                    args=(ctx, name, paths[name], options, resources.get(name) or {}, offline, events, stop),
                    name=f"collector-{name}",
                    daemon=True,
                ).start()
            try:
                name, item, result = events.get(timeout=0.1)
            except Empty:
                continue
            ctx.raise_if_cancelled()
            if item is not None:
                if export:
                    export.write(item)
                if queues:
                    message_id = uuid4().hex
                    try:
                        sent = ctx.rabbitmq.send_messages_batch(queues, item, message_id=message_id)
                    except (ComponentCancelled, ComponentTimedOut):
                        raise
                    except Exception:
                        raise DeliveryFailure(f"{name} 发布失败，message_id={message_id}") from None
                    if sent != len(queues):
                        raise DeliveryFailure(f"{name} 队列确认不完整，message_id={message_id}")
                    ctx.mark_successful_result()
                counts[name] += 1
                result.set()
                continue

            error, stats, durations[name], messaging = result
            code = None
            if error is not None:
                if isinstance(error, (ComponentCancelled, ComponentTimedOut, DeliveryFailure, MessageFailure)):
                    raise error
                if not isinstance(error, Exception):
                    raise ComponentFailure("站点采集意外终止") from None
                code = failure_code(error) if stats is not None else "setup"
                failures[name] = dict(
                    name=name, error=type(error).__name__, code=code, diagnosis=MESSAGES[code]
                )
                ctx.logger.warning("站点采集失败", site=name, reason=code, diagnosis=MESSAGES[code])
            if stats is not None:
                request_stats[name] = stats
                ctx.logger.info("站点请求统计", site=name, **stats)
            if offline and len(platforms) == 1 and (preview := os.getenv("CSI_SAMPLE_PREVIEW")):
                report = dict(code=code, request_stats=stats)
                Path(preview + ".trial").write_bytes(json.dumps(report).encode())
            ctx.report_progress(100 * len(durations) / len(platforms), f"站点 {name} 已结束")
            ctx.logger.info("站点采集结束", site=name, count=counts[name], seconds=durations[name])

        success = [name for name in platforms if name not in failures]
        failed = [failures[name] for name in platforms if name in failures]
        if not success:
            reasons = " ".join(f"{item['name']} {item['diagnosis']}" for item in failed)
            raise ComponentFailure("全部采集器失败 " + reasons[:1000])
        summary = {
            "total_spiders": len(platforms),
            "success_spiders": success,
            "failed_spiders": failed,
            "total_items_scraped": sum(counts.values()),
            "item_counts": counts,
            "site_seconds": durations,
            "request_stats": request_stats,
        }
        if messaging is not None:
            summary["telegram"] = messaging
            if messaging.get("media_archived"):
                ctx.mark_successful_result()
        if export:
            summary["output_file"] = export.publish(ctx.raise_if_cancelled)
            ctx.mark_successful_result()
        return summary
    except (OSError, UnicodeError) as exc:
        raise ComponentFailure(
            f"采集文件读写失败，请检查导出目录、权限及剩余空间（{type(exc).__name__}）"
        ) from None
    finally:
        stop.set()
        if export:
            export.close()
