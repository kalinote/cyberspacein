"""环球网频道与新闻正文采集。"""

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urljoin

from bs4 import BeautifulSoup

CST = timezone(timedelta(hours=8))
SECTIONS = {
    "国际": "world",
    "国内": "china",
    "军事": "mil",
    "台海": "taiwan",
    "评论": "opinion",
    "财经": "finance",
    "科技": "tech",
    "汽车": "auto",
    "产业": "capital",
    "文旅": "go",
    "健康": "health",
    "能源": "energy",
    "房产": "house",
    "城市": "city",
    "长三角": "yrd",
}

ATTRIBUTE = re.compile(
    r"""(?<=\s)(src|data-src|data-original|data-lazy|srcset|poster)\s*=\s*(["'])(.*?)\2""", re.I | re.S
)


def timestamp(value):
    """按北京时间转换毫秒时间戳，保持跨环境的去重标识一致。"""
    try:
        ms = int(re.sub(r"\D", "", str(value)))
        if ms > 0:
            return datetime.fromtimestamp(ms / 1000, CST).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OverflowError, OSError):
        return None
    return None


def collect(ctx):
    """遍历频道叶节点，先计算原始去重键，再嵌入文章图片和视频封面。

    Args:
        ctx: 采集参数和受限站点请求上下文。

    Yields:
        与旧版文章下游兼容的记录。
    """
    sections = dict.fromkeys("国内" if name == "__default__" else name for name in ctx.sections)
    if not any(name in SECTIONS for name in sections):
        raise ValueError("未找到支持的栏目")
    seen = set()
    for section in sections:
        if section not in SECTIONS:
            continue
        host = SECTIONS[section] + ".huanqiu.com"
        base = "https://" + host + "/api/"
        _, config = ctx.get(base + "channel_pc", auxiliary=True)
        stack = [json.loads(config)]
        nodes = {}
        while stack:
            node = stack.pop()
            if not isinstance(node, dict):
                continue
            children = node.get("children")
            if isinstance(children, dict) and children:
                stack.extend(reversed(children.values()))
            elif isinstance(node.get("node"), str) and node["node"].startswith("/"):
                nodes[node["node"]] = None
        if not nodes:
            raise ValueError("频道缺少节点")
        query = ",".join(quote('"' + n + '"', safe="/") for n in nodes)
        for page in range(ctx.page_limit):
            _, listing = ctx.get(f"{base}list?node={query}&offset={page * 24}&limit=24")
            items = json.loads(listing).get("list")
            if not isinstance(items, list):
                raise ValueError("频道列表格式异常")
            for item in items:
                ctx.raise_if_cancelled()
                if not isinstance(item, dict) or (item.get("addltype") or "").strip().lower() not in (
                    "",
                    "normal",
                    "article",
                    "news",
                ):
                    continue
                aid = (item.get("aid") or "").strip()
                url = (
                    "https://"
                    + ((item.get("host") or "").strip() or host)
                    + "/article/"
                    + quote(aid, safe="")
                )
                if not aid or url in seen or not ctx.allows(url):
                    continue
                seen.add(url)
                url, text = ctx.get(url, detail=True)
                doc = BeautifulSoup(text, "html.parser")
                fields = {
                    key: tag.get_text(strip=True)
                    for tag in doc.select("textarea[class]")
                    for key in tag["class"]
                }
                source = fields.get("article-aid") or aid
                match = re.search(
                    r"""<textarea[^>]*class=["'][^"']*article-content[^"']*["'][^>]*>(.*?)</textarea>""",
                    text,
                    re.I | re.S,
                )
                if not match or not match[1].strip():
                    raise ValueError("文章缺少正文")
                raw = match[1].strip()
                published = timestamp(fields.get("article-time") or item.get("xtime") or item.get("ctime"))
                edited = timestamp(fields.get("article-ext-xtime")) or published
                author = (
                    fields.get("article-author")
                    or fields.get("article-editor-name")
                    or re.sub(r"<[^>]+>", "", fields.get("article-source-name", ""))
                )
                author = re.sub(r"^(?:作者|责编)[:：]\s*", "", author.strip())
                author = ",".join(filter(None, re.split(r"[\s，,]+", author))) or "未知"
                uuid = hashlib.md5(
                    f"article{source}{edited}{raw}".encode(), usedforsecurity=False
                ).hexdigest()
                # 仅替换原字符串中对应的地址，避免重新序列化正文标签。
                cache = {}
                parts = []
                start = 0
                budget = 8 * 1024 * 1024
                for tag in re.finditer(r"<(img|video)\b[^>]*>", raw, re.I):
                    for attr in ATTRIBUTE.finditer(raw, tag.start(), tag.end()):
                        if (attr[1].lower() == "poster") != (tag[1].lower() == "video"):
                            continue
                        token = re.match(r"\S+?(?=\s|,|$)", attr[3]) if attr[1].lower() == "srcset" else None
                        address = token[0] if token else attr[3]
                        if not address or address.lower().startswith("data:"):
                            continue
                        absolute = urljoin(url, address)
                        if not ctx.allows(absolute):
                            continue
                        if absolute not in cache:
                            if len(cache) >= 64 or budget <= 0:
                                continue
                            try:
                                uri = ctx.image_data_uri(absolute, url)
                                cache[absolute] = uri if len(uri) <= budget else None
                            except OSError:
                                cache[absolute] = None
                        uri = cache[absolute]
                        if uri and len(uri) <= budget:
                            budget -= len(uri)
                            parts.extend([raw[start : attr.start(3)], uri])
                            start = attr.start(3) + len(address)
                parts.append(raw[start:])
                yield {
                    "uuid": uuid,
                    "source_id": source,
                    "data_version": 1,
                    "entity_type": "article",
                    "url": url,
                    "tags": [],
                    "platform": "环球网",
                    "section": section,
                    "spider_name": ctx.site,
                    "crawled_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "publish_at": published,
                    "last_edit_at": edited,
                    "author_id": author,
                    "author_name": author,
                    "nsfw": False,
                    "aigc": False,
                    "title": fields.get("article-title") or (item.get("title") or "").strip(),
                    "raw_content": "".join(parts),
                    "likes": -1,
                }
            if len(items) < 24:
                break
