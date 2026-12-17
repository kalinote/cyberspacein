"""文章规则 1.0 仅支持列表、详情和下一页的 CSS 选择器。"""

import hashlib
from datetime import datetime
from urllib.parse import urldefrag, urljoin, urlsplit

from .checks import ArticleCheck


def validate_rules(rules: dict, domains: list[str]) -> None:
    """验证固定字段和 CSS 语法，禁止表达式、脚本和任意请求参数。"""
    import soupsieve

    if not isinstance(rules, dict) or set(rules) != {"start", "links", "next", "title", "body", "section"}:
        raise ValueError("规则必须声明 start、links、next、title、body、section")
    if any(not isinstance(v, str) or len(v) > 512 for v in rules.values()):
        raise ValueError("规则字段需为不超过 512 字符的字符串")
    start = urlsplit(rules["start"])
    if start.scheme != "https" or start.netloc not in domains or start.fragment:
        raise ValueError("起始页必须位于清单允许的 HTTPS 域名")
    if not rules["section"].strip():
        raise ValueError("必须声明栏目")
    for key in ("links", "next", "title", "body"):
        if key == "next" and not rules[key]:
            continue
        try:
            soupsieve.compile(rules[key])
        except Exception as exc:
            raise ValueError(f"选择器无效 {key}") from exc


def collect_articles(ctx, rules: dict, platform: str, *, expected: dict | None = None):
    """按链接采集文章，遇到缺少下一页、重复页或页数上限时结束。

    Args:
        ctx: 单一站点的受控请求上下文。
        rules: 已通过静态校验的选择器规则。
        platform: 清单中的站点名称。
        expected: 可选离线对照，按顺序声明列表页并按地址声明文章。
    """
    if ctx.mode != "default" or not set(ctx.sections) <= {"__default__", rules["section"]}:
        raise ValueError("当前规则不支持该模式或栏目")
    if ctx.start_time or ctx.end_time:
        raise ValueError("该规则未定义时间字段，不能按时间过滤")
    check = ArticleCheck(ctx, expected) if expected is not None else None
    if check:
        samples = ctx._samples
    url = rules["start"]
    pages, seen = set(), set()
    for _ in range(ctx.page_limit):
        if url in pages:
            break
        pages.add(url)
        if check:
            if url not in check.targets:
                check.issues.append(("意外列表页", url if ctx.allows(url) else "非授权域名"))
                break
            if not isinstance(samples.get(url), str):
                check.issues.append(("缺少列表样本", url))
                break
            check.visited.append(url)
        base, listing = ctx.html(url)
        for link in listing.select(rules["links"]):
            ctx.raise_if_cancelled()
            if check and not link.get("href"):
                check.issues.append(("文章链接缺少地址", url))
                continue
            if not link.get("href"):
                raise ValueError("列表选择器必须指向带链接的元素")
            detail = urldefrag(urljoin(base, link["href"])).url
            if check:
                if detail in seen:
                    check.duplicates[detail] += 1
                    continue
                if not ctx.allows(detail):
                    check.issues.append(("站外或无效链接", url))
                    continue
                if detail not in check.articles:
                    check.issues.append(("误采", detail))
                    continue
                if not isinstance(samples.get(detail), str):
                    check.seen.add(detail)
                    seen.add(detail)
                    check.issues.append(("缺少详情样本", detail))
                    continue
            if detail in seen or not ctx.allows(detail):
                continue
            seen.add(detail)
            final, doc = ctx.html(detail, detail=True)
            title, body = doc.select_one(rules["title"]), doc.select_one(rules["body"])
            if check:
                if not title or not title.get_text(strip=True) or not body or not body.get_text(strip=True):
                    check.seen.add(detail)
                    check.issues.append(("未匹配有效标题或正文", detail))
                    continue
                check.record(detail, title.get_text(strip=True), body.get_text("", strip=True))
            if not title or not body or not title.get_text(strip=True):
                raise ValueError("详情页未匹配标题或正文")
            source = hashlib.sha256(final.encode()).hexdigest()
            raw = str(body)
            yield {
                "entity_type": "article",
                "data_version": 1,
                "platform": platform,
                "source_id": source,
                "uuid": hashlib.sha256((source + raw).encode()).hexdigest(),
                "section": rules["section"],
                "url": final,
                "spider_name": ctx.site,
                "title": title.get_text(strip=True),
                "raw_content": raw,
                "crawled_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
        following = listing.select_one(rules["next"]) if rules["next"] else None
        if not following or not following.get("href"):
            break
        url = urldefrag(urljoin(base, following["href"])).url

    if check:
        check.finish()
