"""对照旧站点的默认栏目、搜索和分页输出，全程仅使用本地合成页面。"""

import importlib.util
import json
import unittest
from pathlib import Path
from unittest.mock import Mock

from scrapy import Request
from scrapy.http import HtmlResponse
from csi_crawlers.spiders.anwangxia import AnwangxiaSpider
from csi_crawlers.spiders.ifeng_news import IfengNewsSpider
from csi_crawlers.spiders.thepaper import ThepaperSpider
from csi_crawlers.spiders.wforum import WForumNewsSpider
from csi_base_component_sdk.collector import CollectorContext, validate_manifest
from validator import validate_and_transform

ROOT = Path(__file__).resolve().parent
SITES = (AnwangxiaSpider, IfengNewsSpider, WForumNewsSpider, ThepaperSpider)


def load_site(name, mode, pages=2):
    """用同一份本地样本装载站点实现和 SDK 上下文。"""
    source = ROOT / name
    manifest = json.loads((source / "manifest.json").read_bytes())
    validate_manifest(manifest)
    config = json.loads((ROOT / "samples" / f"{name}.json").read_bytes())["config"]
    samples = config.pop("samples")[name]
    config.update(crawler_type=mode, page=pages)
    spec = importlib.util.spec_from_file_location(name, source / "collector.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, CollectorContext(manifest, config, {}, Mock(), samples), samples


class TestNewsModes(unittest.TestCase):
    def test_contract(self):
        """用真实旧回调和下游校验器核对各站两种模式的正文、标识及可选字段。"""
        for spider_class in SITES:
            for mode in ("default", "keyword"):
                with self.subTest(site=spider_class.name, mode=mode):
                    module, ctx, samples = load_site(spider_class.name, mode)
                    spider = spider_class(page="2", crawler_type=mode, keywords=ctx.keywords)
                    start = spider.search_start if mode == "keyword" else spider.default_start
                    pending = list(start(None))
                    old = []
                    while pending:
                        request = pending.pop(0)
                        body = samples[request.url]
                        if request.method == "POST":
                            (entry,) = [row for row in body if row["request"] == json.loads(request.body)]
                            body = json.dumps(entry["response"])
                        response = HtmlResponse(request.url, request=request, body=body, encoding="utf-8")
                        for record in request.callback(response):
                            if isinstance(record, Request):
                                pending.append(record)
                            else:
                                old.append(dict(record))
                    self.assertEqual(len(old), 2)
                    new = list(module.collect(ctx))
                    for before, after in zip(old, new, strict=True):
                        self.assertEqual(validate_and_transform(dict(after))["uuid"], before["uuid"])
                        before.pop("crawled_at")
                        after.pop("crawled_at")
                        self.assertEqual(before, after)

    def test_page_limit(self):
        """限制为一页时，默认和搜索模式均不发起翻页请求。"""
        for spider_class in SITES:
            for mode in ("default", "keyword"):
                with self.subTest(site=spider_class.name, mode=mode):
                    module, ctx, _ = load_site(spider_class.name, mode, 1)
                    with unittest.mock.patch.object(ctx, "_request", wraps=ctx._request) as requests:
                        self.assertEqual(len(list(module.collect(ctx))), 1)
                        self.assertEqual(requests.call_count, 2)

    def test_dedup_and_domains(self):
        """重复链接和域名相似的站外链接不会触发第二次详情请求。"""
        for spider_class in (AnwangxiaSpider, IfengNewsSpider):
            module, ctx, samples = load_site(spider_class.name, "default", 1)
            if ctx.site == "ifeng_news":
                samples["https://news.ifeng.com/"] += (
                    '<a href="//news.ifeng.com/c/first">重复</a><a href="https://badifeng.com/c/third">外站</a>'
                )
            else:
                samples["https://www.anwangxia.com/category/exclusive/page/1"] += (
                    '<h2><a href="/story/101">重复</a><a href="https://badanwangxia.com/a">外站</a></h2>'
                )
            self.assertEqual(len(list(module.collect(ctx))), 1)

    def test_bad_search(self):
        """搜索响应格式变化不能被当成正常的零条采集。"""
        module, ctx, samples = load_site("ifeng_news", "keyword")
        samples[next(key for key in samples if "getSoFengData" in key)] = "unexpected"
        with self.assertRaisesRegex(ValueError, "搜索响应"):
            list(module.collect(ctx))

    def test_cursor_and_page_selection(self):
        """澎湃栏目缺游标停止，搜索仅在显式指定页数时忽略提前结束标识。"""
        module, ctx, samples = load_site("thepaper", "default")
        samples["https://api.thepaper.cn/contentapi/nodeCont/getByChannelId"][0]["response"]["data"].pop(
            "startTime"
        )
        self.assertEqual(len(list(module.collect(ctx))), 1)
        module, ctx, _ = load_site("thepaper", "keyword", 0)
        self.assertEqual(len(list(module.collect(ctx))), 1)

    def test_wforum_cycle(self):
        """重复翻页和站外地址不产生额外请求。"""
        for target in ("?dynamic_page=2", "https://badwforum.com/?dynamic_page=3"):
            module, ctx, samples = load_site("wforum", "default", 0)
            url = "https://www.wforum.com/news/breaking/?dynamic_page=2"
            samples[url] += f'<table width="630"><a href="{target}">下页</a></table>'
            self.assertEqual(len(list(module.collect(ctx))), 2)


if __name__ == "__main__":
    unittest.main()
