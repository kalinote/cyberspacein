"""暗网下公开文章栏目及关键词采集。"""

import hashlib
import re
from datetime import datetime
from urllib.parse import quote, urldefrag, urljoin

from bs4.dammit import EntitySubstitution
from bs4.formatter import HTMLFormatter


class ArticleFormatter(HTMLFormatter):
    """沿用旧版正文的属性顺序和空标签写法，保持去重键稳定。"""

    def attributes(self, tag):
        """按页面顺序保留属性。"""
        return tag.attrs.items()


FORMAT = ArticleFormatter(entity_substitution=EntitySubstitution.substitute_xml, void_element_close_prefix="")
BASE = "https://www.anwangxia.com"


def collect(ctx):
    """逐页读取报道列表，按旧站点的发布时间和正文生成文章标识。

    Args:
        ctx: 提供站点参数、受限请求和取消检查的采集上下文。

    Yields:
        通过文章协议交给下游的记录。
    """
    if ctx.mode == "default" and not {"__default__", "独家报道"}.intersection(ctx.sections):
        raise ValueError("未找到支持的栏目")
    seen = set()
    for keyword in ctx.keywords if ctx.mode == "keyword" else [None]:
        for page in range(1, ctx.page_limit + 1):
            if keyword:
                path = "/" if page == 1 else f"/page/{page}"
                listing = f"{BASE}{path}?s={quote(keyword, safe='')}"
            else:
                listing = f"{BASE}/category/exclusive/page/{page}"
            base, doc = ctx.html(listing)
            for link in doc.select("h2 > a[href]"):
                ctx.raise_if_cancelled()
                href = link["href"].strip()
                if not href or href.startswith("#"):
                    continue
                url = urldefrag(urljoin(base, href)).url
                if url in seen or not ctx.allows(url):
                    continue
                seen.add(url)
                url, detail = ctx.html(url, detail=True)
                article = detail.select_one("article[id]")
                if not article or not article["id"]:
                    continue
                source = article["id"].replace("post-", "").strip()
                body = detail.select_one('div[class*="entry-content"]')
                if not source or not body:
                    raise ValueError("文章标识或正文缺失")
                raw = body.decode(formatter=FORMAT)
                date = detail.select_one('time[class*="published"][datetime]')
                published = None
                if date:
                    for pattern, fmt in (
                        (r"\d{4}-\d{1,2}-\d{1,2}\s+\d{1,2}:\d{1,2}:\d{1,2}", "%Y-%m-%d %H:%M:%S"),
                        (r"\d{4}-\d{1,2}-\d{1,2}\s+\d{1,2}:\d{1,2}", "%Y-%m-%d %H:%M"),
                        (r"\d{4}-\d{1,2}-\d{1,2}", "%Y-%m-%d"),
                        (r"\d{1,2}:\d{1,2}:\d{1,2}", "%H:%M:%S"),
                    ):
                        match = re.search(pattern, date["datetime"])
                        if match:
                            try:
                                published = datetime.strptime(match.group(), fmt).strftime(
                                    "%Y-%m-%d %H:%M:%S"
                                )
                                break
                            except ValueError:
                                continue
                author = detail.select_one('a[class*="nickname"]')
                author_url = author.get("href") if author else None
                title = detail.select_one('h1[class="entry-title"]')
                author_text = author.find(string=True, recursive=False) if author else None
                title_text = title.find(string=True, recursive=False) if title else None
                cover = detail.select_one("figure > a > img[src]")
                likes = detail.select_one('span[class="entry-action-num"]')
                try:
                    count = int(likes.get_text().replace("(", "").replace(")", "")) if likes else -1
                except ValueError:
                    count = -1
                yield {
                    "uuid": hashlib.md5(
                        f"article{source}{published}{raw}".encode(), usedforsecurity=False
                    ).hexdigest(),
                    "source_id": source,
                    "data_version": 1,
                    "entity_type": "article",
                    "url": url,
                    "tags": [
                        str(text)
                        for tag in detail.select('div[class="entry-tag"] > a')
                        for text in tag.find_all(string=True, recursive=False)
                    ],
                    "platform": "暗网下",
                    "section": "关键词搜索" if keyword else "独家报道",
                    "spider_name": ctx.site,
                    "crawled_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "publish_at": published,
                    "last_edit_at": published,
                    "author_id": author_url.strip("/").split("/")[-1].strip() if author_url else None,
                    "author_name": str(author_text) if author_text else None,
                    "nsfw": False,
                    "aigc": False,
                    "title": str(title_text) if title_text else None,
                    "raw_content": raw,
                    "cover_image": cover["src"] if cover else None,
                    "likes": count or -1,
                }
            if not doc.select_one('a[class="next"]'):
                break
