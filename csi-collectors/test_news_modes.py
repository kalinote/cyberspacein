"""核对站点的默认栏目、搜索和分页输出，全程仅使用本地合成页面。"""

import importlib.util
import json
import unittest
from pathlib import Path
from unittest.mock import Mock

from csi_base_component_sdk.collector import CollectorContext, validate_manifest
from validator import validate_and_transform

ROOT = Path(__file__).resolve().parent
SITES = ("anwangxia", "ifeng_news", "wforum", "thepaper")
EXPECTED = json.loads((ROOT / "expected.json").read_bytes())


def check_records(ctx, rows):
    """对照已核验的脱敏基线，逐字段检查采集结果及下游去重标识。"""
    expected = EXPECTED[f"{ctx.site}:{ctx.mode}"]
    for row, original in zip(rows, expected, strict=True):
        assert validate_and_transform(dict(row))["uuid"] == original["uuid"]
        assert row["crawled_at"]
        assert {key: value for key, value in row.items() if key != "crawled_at"} == original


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
        """用脱敏基线和下游校验器核对各站两种模式的正文、标识及可选字段。"""
        for site in SITES:
            for mode in ("default", "keyword"):
                with self.subTest(site=site, mode=mode):
                    module, ctx, _ = load_site(site, mode)
                    check_records(ctx, list(module.collect(ctx)))

    def test_page_limit(self):
        """限制为一页时，默认和搜索模式均不发起翻页请求。"""
        for site in SITES:
            for mode in ("default", "keyword"):
                with self.subTest(site=site, mode=mode):
                    module, ctx, _ = load_site(site, mode, 1)
                    with unittest.mock.patch.object(ctx, "_request", wraps=ctx._request) as requests:
                        self.assertEqual(len(list(module.collect(ctx))), 1)
                        self.assertEqual(requests.call_count, 2)

    def test_dedup_and_domains(self):
        """重复链接和域名相似的站外链接不会触发第二次详情请求。"""
        for site in ("anwangxia", "ifeng_news"):
            module, ctx, samples = load_site(site, "default", 1)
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

    def test_thepaper_live_and_invalid_details(self):
        """有类型的直播不请求详情，缺少类型的直播和异常详情不影响后续文章。"""
        for mode, path in (("default", "contentapi/nodeCont/getByChannelId"), ("keyword", "search/web/news")):
            with self.subTest(mode=mode):
                module, ctx, samples = load_site("thepaper", mode)
                entries = samples[module.API + path][0]["response"]["data"]["list"]
                entries[:0] = [{"contId": "live", "contType": 8}, {"contId": "other"}, {"contId": "bad"}]
                prefix = "https://www.thepaper.cn/newsDetail_forward_"
                samples[prefix + "other"] = samples[prefix + "411"].replace("contentDetail", "liveDetail")
                samples[prefix + "bad"] = '<script id="__NEXT_DATA__">{"props":{}}</script>'
                with self.assertLogs(module.__name__, level="WARNING") as logs:
                    check_records(ctx, list(module.collect(ctx)))
                self.assertEqual(len(logs.output), 1)
                self.assertIn("bad", logs.output[0])
                self.assertEqual(ctx.request_stats["detail"], 4)

    def test_thepaper_invalid_page(self):
        """整批详情损坏时应报告解析失败。"""
        module, ctx, samples = load_site("thepaper", "default", 1)
        samples["https://www.thepaper.cn/newsDetail_forward_411"] = '<script id="__NEXT_DATA__">{</script>'
        with self.assertLogs(module.__name__), self.assertRaisesRegex(ValueError, "详情页"):
            list(module.collect(ctx))

    def test_thepaper_external_redirect(self):
        """外站详情不影响后续文章，全部被拦截时仍提示授权问题，预算错误直接上报。"""
        module, ctx, _ = load_site("thepaper", "default")
        blocked = ValueError("请求目标或次数不符合站点约束")
        ctx.html = Mock(side_effect=[blocked, ctx.html("https://www.thepaper.cn/newsDetail_forward_412")])
        self.assertEqual([x["source_id"] for x in module.collect(ctx)], ["412"])
        for message in (str(blocked), "站点请求预算耗尽，次数不符合站点约束"):
            module, ctx, _ = load_site("thepaper", "default")
            ctx.html = Mock(side_effect=ValueError(message))
            with self.assertRaisesRegex(ValueError, message):
                list(module.collect(ctx))
            self.assertEqual(ctx.html.call_count, 2 if message == str(blocked) else 1)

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
