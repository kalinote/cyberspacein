"""用站点离线样本验证分页边界，所有请求都经过 SDK 的实际计数逻辑。"""

import json
import unittest
from unittest.mock import patch

from test_news_modes import load_site


class TestPagination(unittest.TestCase):
    def test_huanqiu_offset(self):
        """环球网按原始列表长度翻页，栏目、详情和图片共用请求预算。"""
        for count, limit, pages in ((24, 0, 2), (24, 1, 1), (23, 0, 1), (0, 0, 1)):
            with self.subTest(count=count, limit=limit):
                module, ctx, samples = load_site("huanqiu_news", "default", limit)
                first = "https://china.huanqiu.com/api/list?node=%22/test%22&offset=0&limit=24"
                second = first.replace("offset=0", "offset=24")
                items = json.loads(samples[first])["list"]
                self.assertEqual(len(items), 24)
                self.assertEqual(len(json.loads(samples[second])["list"]), 1)
                samples[first] = json.dumps({"list": items[:count]})
                with patch.object(ctx, "get", wraps=ctx.get) as get:
                    articles = list(module.collect(ctx))
                self.assertEqual(
                    [call.args[0] for call in get.call_args_list if "offset=" in call.args[0]],
                    [first, second][:pages],
                )
                self.assertEqual(len(articles), pages if count else 0)
                total = 1 + pages + len(articles) + (2 if count else 0)
                self.assertEqual(
                    ctx.request_stats,
                    dict(
                        listing=pages,
                        detail=len(articles),
                        auxiliary=1,
                        media=2 if count else 0,
                        redirect=0,
                        total=total,
                        sent=0,
                        limit=2000,
                        offline=True,
                    ),
                )

    def test_ifeng_cursor(self):
        """凤凰网在结束标志、缺失游标或游标重复时不请求第三页。"""
        for ended, last_id in ((True, "new"), (False, None), (False, "first")):
            with self.subTest(ended=ended, last_id=last_id):
                module, ctx, samples = load_site("ifeng_news", "default", 0)
                url = (
                    "https://shankapi.ifeng.com/api/_/getColumnInfo/_/dynamicFragment/"
                    "first/1767225600000/30/demo"
                )
                data = json.loads(samples[url])["data"]
                data["isEnd"] = ended
                data["newsstream"][-1].update(id=last_id, newsTime="2026-01-01 08:00:00")
                samples[url] = json.dumps({"data": data})
                self.assertEqual(len(list(module.collect(ctx))), 2)
                self.assertEqual(ctx._requests, 4)

    def test_thepaper_page_selection(self):
        """澎湃短页可继续，搜索显式页数和默认栏目采用不同终止规则。"""
        for mode, limit, pages in (
            ("default", 0, 2),
            ("default", 1, 1),
            ("keyword", 0, 1),
            ("keyword", 2, 2),
        ):
            with self.subTest(mode=mode, limit=limit):
                module, ctx, _ = load_site("thepaper", mode, limit)
                with patch.object(ctx, "post_json", wraps=ctx.post_json) as post:
                    self.assertEqual(len(list(module.collect(ctx))), pages)
                params = [call.args[1] for call in post.call_args_list]
                self.assertEqual([p["pageNum"] for p in params], list(range(1, pages + 1)))
                self.assertEqual([p["pageSize"] for p in params], [50 if mode == "default" else 100] * pages)
                if mode == "default":
                    self.assertEqual([p["startTime"] for p in params], ["", "12345"][:pages])
                self.assertEqual(ctx._requests, pages * 2)
                self.assertEqual(ctx.request_stats["listing"], pages)
                self.assertEqual(ctx.request_stats["detail"], pages)

    def test_thepaper_page_cap(self):
        """显式搜索最多请求一百页，跨页重复的文章只请求一次详情。"""
        module, ctx, samples = load_site("thepaper", "keyword", 101)
        entries = samples[module.API + "search/web/news"]
        first = entries[0]
        entries[:] = [
            {"request": dict(first["request"], pageNum=n), "response": first["response"]}
            for n in range(1, 101)
        ]
        self.assertEqual(len(list(module.collect(ctx))), 1)
        self.assertEqual(ctx._requests, 101)

    def test_thepaper_request_cap(self):
        """实跑四十个满页，核对第两千次请求成功及下一次被拒绝的位置。"""
        module, ctx, samples = load_site("thepaper", "default", 40)
        entries = samples[module.API + "contentapi/nodeCont/getByChannelId"]
        template = entries[0]["request"]
        entries.clear()
        detail = "https://www.thepaper.cn/newsDetail_forward_"
        html = samples[detail + "411"]
        for page in range(1, 41):
            items = []
            for index in range(50):
                key = str(10000 + (page - 1) * 50 + index)
                samples[detail + key] = html.replace('"411"', f'"{key}"')
                items.append({"contId": key})
            entries.append(
                {
                    "request": dict(template, pageNum=page, startTime=str(page - 1) if page > 1 else ""),
                    "response": {"data": {"list": items, "hasNext": page < 40, "startTime": page}},
                }
            )
        articles = module.collect(ctx)
        # 前 39 页消耗 1989 次请求，第 40 页还能取列表和 10 篇详情。
        for index in range(1960):
            self.assertEqual(next(articles)["source_id"], str(10000 + index))
        self.assertEqual(ctx._requests, 2000)
        with self.assertRaisesRegex(ValueError, "次数不符合站点约束"):
            next(articles)
        self.assertEqual(ctx.request_stats["total"], 2000)
        self.assertEqual(ctx.request_stats["detail"], 1960)
        self.assertEqual(ctx.request_stats["listing"], 40)
