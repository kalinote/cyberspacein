"""Bearblog 发现栏目，保留旧站点的文章字段和业务标识。"""

import hashlib
import re
from datetime import datetime
from urllib.parse import urldefrag, urljoin, urlsplit


def collect(ctx):
    """逐页扫描发现栏目，按链接去重后逐篇产出文章。

    Args:
        ctx: 当前站点的采集参数、请求能力和取消检查。
    """
    if not set(ctx.sections) <= {"__default__", "发现"}:
        raise ValueError("不支持的栏目")
    seen = set()
    for page in range(ctx.page_limit):
        base, listing = ctx.html(f"https://bearblog.dev/discover/?page={page}")
        for link in listing.select("ul.discover-posts > li > div > a[href]"):
            ctx.raise_if_cancelled()
            url = urldefrag(urljoin(base, link["href"])).url
            if url in seen or not ctx.allows(url):
                continue
            seen.add(url)
            url, doc = ctx.html(url, detail=True)
            main = doc.find("main")
            if main is None:
                raise ValueError("文章缺少正文")
            date = doc.select_one("time[datetime]")
            published = None
            if date:
                match = re.search(
                    r"\d{4}-\d{1,2}-\d{1,2}(?:\s+\d{1,2}:\d{1,2}(?::\d{1,2})?)?", date["datetime"]
                )
                if match:
                    text = match.group()
                    fmt = ("%Y-%m-%d", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S")[text.count(":")]
                    published = datetime.strptime(text, fmt)
            if published and (
                (ctx.start_time and published.timestamp() < ctx.start_time)
                or (ctx.end_time and published.timestamp() > ctx.end_time)
            ):
                continue
            timestamp = published.strftime("%Y-%m-%d %H:%M:%S") if published else None
            source_id = url.strip("/").split("/")[-1]
            raw = str(main)
            author = doc.select_one("a.title > h1")
            title = main.find("h1", recursive=False)
            likes = doc.select_one("small.upvote-count")
            try:
                count = int(likes.get_text()) if likes else -1
            except ValueError:
                count = -1
            yield {
                "uuid": hashlib.md5(
                    f"article{source_id}{timestamp}{raw}".encode(), usedforsecurity=False
                ).hexdigest(),
                "source_id": source_id,
                "data_version": 1,
                "entity_type": "article",
                "url": url,
                "platform": "Bearblog",
                "section": "发现",
                "spider_name": ctx.site,
                "crawled_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "publish_at": timestamp,
                "last_edit_at": timestamp,
                "author_id": urlsplit(url).hostname.split(".")[0],
                "author_name": author.get_text(strip=True) or None if author else None,
                "nsfw": False,
                "aigc": False,
                "title": title.get_text(strip=True) or None if title else None,
                "raw_content": raw,
                "likes": count or -1,
            }
        if not any("Next" in a.get_text() for a in listing.find_all("a")):
            break
