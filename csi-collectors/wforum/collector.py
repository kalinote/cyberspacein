"""世界论坛网新闻栏目与关键词搜索。"""

import hashlib
import re
from datetime import datetime
from urllib.parse import urlencode, urljoin, urldefrag

from bs4.dammit import EntitySubstitution
from bs4.formatter import HTMLFormatter


class ArticleFormatter(HTMLFormatter):
    """沿用旧版正文的属性顺序和空标签写法，保持去重键稳定。"""

    def attributes(self, tag):
        """按页面顺序保留属性。"""
        return tag.attrs.items()


FORMAT = ArticleFormatter(entity_substitution=EntitySubstitution.substitute_xml, void_element_close_prefix="")
BASE = "https://www.wforum.com/news/"
SECTIONS = {"即时新闻": "breaking", "热点新闻": "headline", "中国军情": "china"}


def collect(ctx):
    """按栏目或 GBK 搜索地址遍历列表，优先使用详情页时间。

    Args:
        ctx: 站点参数、受限请求与取消检查。

    Yields:
        保留旧版来源标识和正文摘要的文章。
    """
    search = ctx.mode == "keyword"
    sections = dict.fromkeys("即时新闻" if s == "__default__" else s for s in ctx.sections)
    targets = ctx.keywords if search else [s for s in sections if s in SECTIONS]
    if not targets:
        raise ValueError("未找到支持的栏目或关键词")
    seen = set()
    for target in targets:
        if search:
            query = urlencode({"sname": target, "stype": "1"}, encoding="gbk", errors="ignore")
            page = BASE + "headline/search.php?" + query
        else:
            page = BASE + SECTIONS[target] + "/"
        for _ in range(ctx.page_limit):
            if page in seen or not ctx.allows(page):
                break
            seen.add(page)
            base, listing = ctx.html(page, encoding="auto-cn")
            for link in listing.select('table[width="630"] tr > td:first-of-type > a[class="style10"][href]'):
                ctx.raise_if_cancelled()
                url = urldefrag(urljoin(base, link["href"])).url
                if not link["href"] or url in seen or not ctx.allows(url):
                    continue
                seen.add(url)
                url, doc = ctx.html(url, encoding="auto-cn", detail=True)
                body = doc.select_one("div#cont")
                if not body:
                    raise ValueError("文章缺少正文")
                raw = body.decode(formatter=FORMAT)
                cover = body.select_one("img[src]")
                title = doc.select_one("div.main div.zuo span.STYLE55")
                meta = doc.select_one(
                    "div.main div.zuo table:first-of-type tr:nth-of-type(2) > td:first-of-type > span.STYLE4"
                )
                text = " ".join(meta.get_text().split()) if meta else ""
                match = re.search(r"\d{4}-\d\d-\d\d\s+\d\d:\d\d:\d\d", text)
                time_cell = link.parent.find_next_sibling("td")
                published = (
                    match.group()
                    if match
                    else (" ".join(time_cell.get_text().split()) if time_cell else None)
                )
                author = text[match.end() :].split("|", 1)[0].strip() if match else ""
                source = url.rstrip("/").split("/")[-1].split(".")[0]
                yield {
                    "uuid": hashlib.md5(
                        f"article{source}{published}{raw}".encode(), usedforsecurity=False
                    ).hexdigest(),
                    "source_id": source,
                    "data_version": 1,
                    "entity_type": "article",
                    "url": url,
                    "tags": [],
                    "platform": "世界论坛网",
                    "section": "关键词搜索" if search else target,
                    "spider_name": ctx.site,
                    "crawled_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "publish_at": published,
                    "last_edit_at": published,
                    "author_id": author,
                    "author_name": author,
                    "nsfw": False,
                    "aigc": False,
                    "title": title.get_text() if title else None,
                    "raw_content": raw,
                    "cover_image": cover["src"] if cover else None,
                    "likes": -1,
                }
            following = next(
                (
                    a
                    for a in listing.select('table[width="630"] a[href*="dynamic_page="]')
                    if "下页" in a.get_text()
                ),
                None,
            )
            if not following:
                break
            page = urldefrag(urljoin(base, following["href"])).url
