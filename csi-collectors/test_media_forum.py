"""用相同合成页面对照媒体字段、论坛关系和下游消息。"""

import unittest
from unittest.mock import patch

from test_news_modes import check_records, load_site


class TestMediaForum(unittest.TestCase):
    def test_contract(self):
        """核对原始正文去重、图片替换、跨页父级和实际下游转换。"""
        for site in ("huanqiu_news", "sdm_bbs"):
            with self.subTest(site=site):
                module, ctx, _ = load_site(site, "default")
                new = list(module.collect(ctx))
                if ctx.site == "sdm_bbs":
                    self.assertEqual(
                        [(r["source_id"], r["parent_id"]) for r in new],
                        [("10", "10"), ("11", "10"), ("13", "11"), ("14", "10"), ("14_1", "14")],
                    )
                else:
                    self.assertEqual(len(new), 2)
                    self.assertEqual(new[0]["raw_content"].count("data:image/"), 4)
                check_records(ctx, new)

    def test_media_failure(self):
        """下载故障保留原始链接，去重标识不随图片下载结果变化。"""
        module, ctx, _ = load_site("huanqiu_news", "default", 1)
        (good,) = module.collect(ctx)
        with patch.object(ctx, "image_data_uri", side_effect=OSError("服务不可用")) as download:
            (failed,) = module.collect(ctx)
            self.assertEqual(download.call_count, 2)
        self.assertEqual(failed["uuid"], good["uuid"])
        self.assertNotIn("base64,", failed["raw_content"])

    def test_paging(self):
        """版块和主题均遵守单页上限，隐藏楼层不产出。"""
        module, ctx, samples = load_site("sdm_bbs", "default", 1)
        samples.pop("https://bbs.3dmgame.com/forum-406-2.html")
        samples.pop("https://bbs.3dmgame.com/thread-99-2-1.html")
        self.assertEqual(
            [row["thread_type"] for row in module.collect(ctx)], ["thread", "comment", "featured"]
        )


if __name__ == "__main__":
    unittest.main()
