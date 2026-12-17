"""用同一份合成响应核对表单论坛及授权搜索的历史行为。"""

import json
import unittest
from urllib.parse import parse_qs

from scrapy import Request
from scrapy.http import HtmlResponse, TextResponse

from csi_crawlers.spiders.javbus import JavbusSpider
from csi_crawlers.spiders.twitter import TwitterSpider
from test_news_modes import load_site
from validator import validate_and_transform


class TestSocial(unittest.TestCase):
    def test_contract(self):
        """核对两种模式下旧请求参数、去重键、媒体及跨页父子关联。"""
        for site in ("twitter", "javbus"):
            for mode in ("default", "keyword"):
                with self.subTest(site=site, mode=mode):
                    module, ctx, samples = load_site(site, mode)
                    if site == "twitter":
                        spider = TwitterSpider(
                            tweet_ids="101,102",
                            crawler_type=mode,
                            keywords="样本",
                            platform_cookies=json.dumps({"auth_token": "sample", "ct0": "sample"}),
                            page="2",
                        )
                    else:
                        spider = JavbusSpider(crawler_type=mode, keywords="样本", page="2")
                    pending = list(
                        spider.search_start(None) if mode == "keyword" else spider.default_start(None)
                    )
                    old = []
                    while pending:
                        req = pending.pop(0)
                        entry = samples[req.url]
                        if req.method == "POST":
                            if site == "twitter":
                                body = json.loads(req.body)
                                entry = json.dumps(next(e["response"] for e in entry if e["request"] == body))
                            else:
                                self.assertEqual(
                                    {k: v[0] for k, v in parse_qs(req.body.decode()).items()},
                                    entry["post"][0]["request"],
                                )
                                entry = entry["post"][0]["response"]
                        elif isinstance(entry, dict):
                            entry = entry["get"]
                        response = (HtmlResponse if site == "javbus" else TextResponse)(
                            req.url, request=req, body=entry, encoding="utf8"
                        )
                        for result in req.callback(response):
                            if isinstance(result, Request):
                                pending.append(result)
                            else:
                                old.append(dict(result))
                    records = list(module.collect(ctx))
                    if site == "twitter":
                        self.assertEqual([r["post_type"] for r in records], ["original", "reply"])
                        self.assertTrue(records[0]["files_urls"][0].endswith("high.mp4"))
                    else:
                        self.assertEqual([r["parent_id"] for r in records], ["99", "100", "101"])
                    for before, after in zip(old, records, strict=True):
                        self.assertEqual(validate_and_transform(dict(after))["uuid"], before["uuid"])
                        before.pop("crawled_at")
                        after.pop("crawled_at")
                        self.assertEqual(before, after)

    def test_twitter_guards(self):
        """拒绝无授权搜索、错误目标和不完整的公开长文。"""
        module, ctx, samples = load_site("twitter", "keyword", pages=10)
        self.assertEqual(len(list(module.collect(ctx))), 2)
        ctx.offline = False
        with self.assertRaisesRegex(ValueError, "授权"):
            list(module.collect(ctx))
        module, ctx, samples = load_site("twitter", "default")
        url = next(k for k in samples if "id=101" in k)
        data = json.loads(samples[url])
        for change in ({"note_tweet": {"id": "123"}}, {"id_str": "102"}):
            samples[url] = json.dumps({**data, **change})
            with self.assertRaisesRegex(ValueError, "公开贴文"):
                list(module.collect(ctx))
        ctx.params["tweet_urls"] = "https://example.org/user/status/101"
        with self.assertRaisesRegex(ValueError, "采集目标"):
            list(module.collect(ctx))

    def test_javbus_guards(self):
        """缺失表单标识时禁止提交，翻页限制同时约束回复。"""
        module, ctx, samples = load_site("javbus", "default", pages=1)
        self.assertEqual([r["source_id"] for r in module.collect(ctx)], ["100"])
        ctx.mode = "keyword"
        samples[module.HOME + "search.php?mod=forum"]["get"] = "<html></html>"
        with self.assertRaisesRegex(ValueError, "表单"):
            list(module.collect(ctx))
