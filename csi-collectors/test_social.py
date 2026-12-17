"""用同一份合成响应核对表单论坛及授权搜索的历史行为。"""

import json
import unittest


from test_news_modes import check_records, load_site


class TestSocial(unittest.TestCase):
    def test_contract(self):
        """核对两种模式下样本参数、去重键、媒体及跨页父子关联。"""
        for site in ("twitter", "javbus"):
            for mode in ("default", "keyword"):
                with self.subTest(site=site, mode=mode):
                    module, ctx, samples = load_site(site, mode)
                    records = list(module.collect(ctx))
                    if site == "twitter":
                        self.assertEqual([r["post_type"] for r in records], ["original", "reply"])
                        self.assertTrue(records[0]["files_urls"][0].endswith("high.mp4"))
                    else:
                        self.assertEqual([r["parent_id"] for r in records], ["99", "100", "101"])
                    check_records(ctx, records)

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
