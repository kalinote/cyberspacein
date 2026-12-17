"""凤凰网栏目、动态信息流和关键词搜索。"""

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urldefrag, urljoin

from bs4.dammit import EntitySubstitution
from bs4.formatter import HTMLFormatter


class ArticleFormatter(HTMLFormatter):
    """沿用旧版正文的属性顺序和空标签写法，保持去重键稳定。"""

    def attributes(self, tag):
        """按页面顺序保留属性。"""
        return tag.attrs.items()


FORMAT = ArticleFormatter(entity_substitution=EntitySubstitution.substitute_xml, void_element_close_prefix="")
SECTIONS = {
    "资讯": "news",
    "财经": "finance",
    "科技": "tech",
    "军事": "mil",
    "体育": "sports",
    "娱乐": "ent",
    "汽车": "auto",
    "房产": "house",
    "时尚": "fashion",
    "凤凰卫视": "phtv",
}
CST = timezone(timedelta(hours=8))


def page_data(doc):
    """只读取页面内嵌 JSON 数据，不执行脚本。"""
    for script in doc.find_all("script", src=False):
        match = re.search(r"\bvar\s+allData\s*=\s*(\{)", script.string or "")
        if match:
            try:
                data, _ = json.JSONDecoder().raw_decode(script.string, match.start(1))
                return data
            except json.JSONDecodeError:
                continue
    return {}


def collect(ctx):
    """读取栏目或搜索结果，按站点游标翻页并去重详情链接。

    Args:
        ctx: 当前站点的请求接口、页数限制和取消检查。

    Yields:
        兼容原文章标识与正文格式的记录。
    """
    search = ctx.mode == "keyword"
    sections = dict.fromkeys("资讯" if section == "__default__" else section for section in ctx.sections)
    targets = ctx.keywords if search else [s for s in sections if s in SECTIONS]
    if not targets:
        raise ValueError("未找到支持的栏目或关键词")
    visited = set()
    for section in targets:
        cursor = ""
        stream_key = ""
        for page in range(1, ctx.page_limit + 1):
            if search:
                url = (
                    f"https://d.shankapi.ifeng.com/api/getSoFengData/all/{quote(section, safe='')}/{page}"
                    "/getSoFengDataCallback?callback=getSoFengDataCallback"
                )
                base, text = ctx.get(url)
                match = re.fullmatch(r"getSoFengDataCallback\((.+)\)\s*;?", text.strip(), re.S)
                if not match:
                    raise ValueError("搜索响应格式异常")
                data = json.loads(match[1]).get("data") or {}
                items = data.get("items") or []
                ended = page >= int(data.get("totalPage") or 0)
            elif page == 1:
                base, listing = ctx.html(f"https://{SECTIONS[section]}.ifeng.com/")
                links = listing.select(
                    'p[class*="index_news_list_p_"] a[href*="/c/"], '
                    'div[class*="index_list_title_box_"] h3 > a[href*="ifeng.com"], '
                    'a[href*="/c/"][href*="ifeng.com"]'
                )
                items = [{"url": a["href"]} for a in links if ".shtml" not in a["href"]]
                data = page_data(listing)
                stream_key = (data.get("newsStream") or {}).get("key")
                ended = not stream_key
            else:
                base, text = ctx.get(cursor)
                data = json.loads(text).get("data") or {}
                items = data.get("newsstream") or []
                ended = data.get("isEnd", True)

            for item in items:
                ctx.raise_if_cancelled()
                href = item.get("url")
                if not href or "/c/special/" in href or (not search and "v.ifeng.com" in href):
                    continue
                detail = urldefrag(urljoin(base, href)).url
                if detail in visited or not ctx.allows(detail):
                    continue
                visited.add(detail)
                detail, doc = ctx.html(detail, detail=True)
                match = re.search(r"/c/(?:s/)?([^/?#]+)", detail)
                source = match[1] if match else ""
                if search and not source:
                    source = str(item.get("id") or "")
                if not source or source == "special":
                    continue
                info = page_data(doc).get("docData") or {}
                heading = doc.select_one('h1[class*="index_topic_"]')
                title = (
                    (heading.find(string=True, recursive=False) if heading else None)
                    or info.get("title")
                    or (doc.title.get_text() if doc.title else None)
                    or re.sub(r"<[^>]+>", "", item.get("title") or "")
                ).strip()
                content = (info.get("contentData") or {}).get("contentList") or []
                body = doc.select_one('div[class*="index_text_"]')
                raw = (
                    body.decode(formatter=FORMAT)
                    if body
                    else "".join(
                        part["data"] for part in content if part.get("type") == "text" and part.get("data")
                    )
                )
                if not raw:
                    raise ValueError("文章缺少正文")
                date = doc.select_one('span[class*="index_date_"]')
                published = (date.get_text(strip=True) if date else None) or info.get("newsTime") or ""
                if re.fullmatch(r"\d{4}-\d\d-\d\d", published):
                    published += " 00:00:00"
                if not re.match(r"\d{4}-\d\d-\d\d\s+\d\d:\d\d:\d\d", published):
                    published = None
                byline = doc.select_one('span[class*="index_source_"] a')
                author = ((byline.get_text() if byline else None) or info.get("source") or "").strip()
                cover = doc.select_one('meta[name="og:img_video"][content]') or doc.select_one(
                    'meta[property="og:image"][content]'
                )
                image = (cover["content"] if cover else None) or next(
                    (
                        part["bigPosterUrl"]
                        for part in content
                        if part.get("type") == "video" and part.get("bigPosterUrl")
                    ),
                    None,
                )
                yield {
                    "uuid": hashlib.md5(
                        f"article{source}{published}{raw}".encode(), usedforsecurity=False
                    ).hexdigest(),
                    "source_id": source,
                    "data_version": 1,
                    "entity_type": "article",
                    "url": detail,
                    "tags": [],
                    "platform": "凤凰网",
                    "section": section,
                    "spider_name": ctx.site,
                    "crawled_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "publish_at": published,
                    "last_edit_at": published,
                    "author_id": author,
                    "author_name": author,
                    "nsfw": False,
                    "aigc": False,
                    "title": title,
                    "raw_content": raw,
                    "cover_image": image,
                    "likes": -1,
                }

            if ended or page == ctx.page_limit:
                break
            if not search:
                stream = data.get("newsstream") or []
                if not stream or not stream[-1].get("id") or not stream[-1].get("newsTime"):
                    break
                last = stream[-1]
                dt = datetime.strptime(last["newsTime"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=CST)
                cursor = (
                    "https://shankapi.ifeng.com/api/_/getColumnInfo/_/dynamicFragment/"
                    f"{quote(str(last['id']), safe='')}/{int(dt.timestamp() * 1000)}/30/{quote(stream_key, safe='')}"
                )
                if cursor in visited:
                    break
                visited.add(cursor)
