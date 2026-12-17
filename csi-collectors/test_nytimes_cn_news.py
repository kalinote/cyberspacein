"""纽约时报中文网的样本消息与下游离线对照。"""

import importlib.util
import json
import unittest
from pathlib import Path
from unittest.mock import Mock

from csi_base_component_sdk.collector import CollectorContext
from test_news_modes import check_records


class TestNytimes(unittest.TestCase):
    def setUp(self):
        """从同一份脱敏页面创建采集上下文。"""
        root = Path(__file__).resolve().parent
        source = root / "nytimes_cn_news"
        spec = importlib.util.spec_from_file_location("nytimes_cn_news", source / "collector.py")
        self.site = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.site)
        manifest = json.loads((source / "manifest.json").read_bytes())
        self.samples = json.loads((root / "samples/nytimes_cn_news.json").read_bytes())["config"]["samples"][
            manifest["id"]
        ]
        self.ctx = CollectorContext(manifest, {"page": 2}, {}, Mock(), self.samples)

    def test_contract(self):
        """逐页读取样本，核对业务标识、HTML、标题和全部非采集时间字段。"""
        new = list(self.site.collect(self.ctx))
        self.assertEqual([item["source_id"] for item in new], ["sample-id", "20260210_second"])
        check_records(self.ctx, new)

    def test_paging(self):
        """别名栏目去重，拦截外站翻页并遵守单页上限。"""
        self.ctx.sections = ["中国", "__default__"]
        self.ctx.page_limit = 1
        self.samples.pop(self.site.BASE + "/china/page2/")
        self.assertEqual(len(list(self.site.collect(self.ctx))), 1)
        self.ctx.page_limit = 2
        url = self.site.BASE + "/china/"
        for target in ("https://example.org/next", "/china/"):
            self.samples[url] = self.samples[url].split('<div class="pagination">')[0] + (
                f'<div class="pagination"><li class="next"><a href="{target}">下一页</a></li></div>'
            )
            self.assertEqual(len(list(self.site.collect(self.ctx))), 1)


if __name__ == "__main__":
    unittest.main()
