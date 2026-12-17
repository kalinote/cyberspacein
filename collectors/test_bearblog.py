"""仅在离线对照中使用旧采集仓库的 Scrapy 环境。"""

import importlib.util
import json
import unittest
from pathlib import Path
from unittest.mock import Mock

from scrapy.http import HtmlResponse
from csi_crawlers.spiders.bearblog import BearblogSpider
from csi_base_component_sdk.collector import CollectorContext
from validator import validate_and_transform


class TestBearblog(unittest.TestCase):
    def setUp(self):
        """读取同一套脱敏样本，不触发网络请求。"""
        root = Path(__file__).resolve().parent
        spec = importlib.util.spec_from_file_location("bearblog", root / "bearblog/collector.py")
        self.site = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.site)
        self.manifest = json.loads((root / "bearblog/manifest.json").read_bytes())
        self.samples = json.loads((root / "samples/bearblog.json").read_bytes())["config"]["samples"][
            "bearblog"
        ]

    def test_equal_to_scrapy(self):
        """对照原始消息、业务去重键与实际下游校验器。"""
        spider = BearblogSpider(page="2")
        (first,) = spider.default_start(None)
        listing = HtmlResponse(first.url, request=first, body=self.samples[first.url], encoding="utf-8")
        detail, following = first.callback(listing)
        self.assertIn(following.url, self.samples)
        (old,) = detail.callback(
            HtmlResponse(detail.url, request=detail, body=self.samples[detail.url], encoding="utf-8")
        )
        ctx = CollectorContext(self.manifest, {"page": 2}, {}, Mock(), self.samples)
        (new,) = self.site.collect(ctx)
        checked = validate_and_transform(dict(new))
        self.assertEqual(checked["source_id"], "sample")
        self.assertEqual(checked["uuid"], old["uuid"])
        self.assertEqual(checked["title"], "样本标题")
        for key in set(old) | set(new):
            if key != "crawled_at":
                self.assertEqual(old[key], new[key], key)

    def test_limit_and_time(self):
        """页数上限、时间范围与外部链接过滤不依赖真实网站。"""
        self.samples.pop("https://bearblog.dev/discover/?page=1")
        listing = "https://bearblog.dev/discover/?page=0"
        self.samples[listing] = self.samples[listing].replace(
            "</ul>", '<li><div><a href="https://badbearblog.dev/a">外站</a></div></li></ul>'
        )
        ctx = CollectorContext(self.manifest, {"page": 1}, {}, Mock(), self.samples)
        self.assertEqual(len(list(self.site.collect(ctx))), 1)
        ctx.start_time = 1900000000
        self.assertEqual(list(self.site.collect(ctx)), [])
        with self.assertRaises(ValueError):
            CollectorContext(self.manifest, {"crawler_type": "keyword"}, {}, Mock(), self.samples)


if __name__ == "__main__":
    unittest.main()
