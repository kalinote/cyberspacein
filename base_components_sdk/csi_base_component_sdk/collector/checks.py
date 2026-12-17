"""离线文章采集对照。只记录统计及去除查询参数的地址。"""

import json
import os
from collections import Counter
from pathlib import Path


class ArticleCheck:
    """逐条检查真实输出，独立于审核预览的条数限制。"""

    def __init__(self, ctx, expected):
        """校验预期地址、页序和可选文本条件。"""
        if not ctx.offline or not isinstance(expected, dict) or set(expected) != {"pages", "articles"}:
            raise ValueError("仅离线样本支持列表页和文章对照")
        targets, articles = expected["pages"], expected["articles"]
        if (
            not isinstance(targets, list)
            or not 1 <= len(targets) <= 100
            or not isinstance(articles, dict)
            or not 1 <= len(articles) <= 1000
            or not all(
                isinstance(u, str) and len(u) <= 2048 and ctx.allows(u) and "#" not in u
                for u in [*targets, *articles]
            )
            or len(set(targets)) != len(targets)
            or set(targets).intersection(articles)
            or not all(
                isinstance(v, dict)
                and set(v) <= {"title", "contains"}
                and all(isinstance(t, str) and t.strip() for t in v.values())
                for v in articles.values()
            )
        ):
            raise ValueError("离线文章预期格式错误")
        self.targets = targets
        self.articles = articles
        self.seen = set()
        self.checked = set()
        self.visited = []
        self.details = Counter()
        self.duplicates = Counter()
        self.issues = []

    def record(self, url, title, body):
        """核对每篇实际产出的文章，区分已去重的链接与重复输出。"""
        if url in self.checked:
            self.issues.append(("重复输出", url))
            return
        self.seen.add(url)
        self.checked.add(url)
        if url not in self.articles:
            self.issues.append(("误采", url))
            return
        target = self.articles[url]
        if not isinstance(title, str) or not title.strip() or not body.strip():
            self.issues.append(("未匹配有效标题或正文", url))
        elif "title" in target and target["title"] != title:
            self.issues.append(("标题不符", url))
        if "contains" in target and target["contains"] not in body:
            self.issues.append(("正文缺少预期文字", url))

    def finish(self):
        """汇总漏采和页序异常，写入限长报告后阻止不合格版本登记。"""
        targets, visited, articles = self.targets, self.visited, self.articles
        issues, seen, checked, duplicates = self.issues, self.seen, self.checked, self.duplicates
        if len(visited) > len(targets):
            issues.append(("意外列表页", visited[len(targets)]))
        elif visited != targets:
            issues.append(
                (
                    "列表页顺序或数量不符",
                    next((u for i, u in enumerate(targets) if i >= len(visited) or visited[i] != u), ""),
                )
            )
        if self.details:
            for url, count in self.details.items():
                if count > 1:
                    issues.append(("重复请求详情", url))
                if url not in articles:
                    issues.append(("意外详情页", url))
            issues.extend(("未请求详情", url) for url in articles if url not in self.details)
        issues.extend(("漏采", u) for u in articles if u not in seen)
        report = dict(
            pages=len(visited),
            expected_pages=len(targets),
            articles=len(checked),
            expected_articles=len(articles),
            duplicate_count=sum(duplicates.values()),
            errors=len(issues),
            issues=[
                {"reason": reason, "url": u.partition("?")[0].partition("#")[0][:256]}
                for reason, u in issues[:20]
            ],
            duplicates=[
                {"url": u.partition("?")[0].partition("#")[0][:256], "count": n}
                for u, n in list(duplicates.items())[:10]
            ],
        )
        if self.details:
            report.update(detail_requests=sum(self.details.values()), unique_details=len(self.details))
        if preview := os.getenv("CSI_SAMPLE_PREVIEW"):
            Path(preview + ".check").write_text(json.dumps(report, ensure_ascii=False), encoding="utf8")
        if issues:
            raise ValueError("离线文章对照未通过")
