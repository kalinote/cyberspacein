"""3DMGAME 公开论坛主题、回复和楼中楼。"""

import hashlib
import re
from datetime import datetime
from urllib.parse import urldefrag, urljoin

from bs4.dammit import EntitySubstitution
from bs4.formatter import HTMLFormatter


class ForumFormatter(HTMLFormatter):
    """沿用旧正文 HTML 属性顺序和空标签形式。"""

    def attributes(self, tag):
        """按原始顺序返回属性。"""
        return tag.attrs.items()


FORMAT = ForumFormatter(entity_substitution=EntitySubstitution.substitute_xml, void_element_close_prefix="")
SECTIONS = {
    "PC新游发布与体验区": "game0day",
    "PC独立游戏资源区": "forum-771-1.html",
    "PC游戏综合资源区": "forum-192-1.html",
    "游戏杂谈区": "forum-406-1.html",
    "游戏软硬件交流区": "forum-220-1.html",
}
FLOORS = {"舒服的沙发": 2, "硬硬的板凳": 3, "冰凉的地板": 4}


def text(node, selector):
    """与原版列表和标题的空白归一规则保持一致。"""
    value = node.select_one(selector)
    return " ".join(value.get_text().split()) if value else ""


def date(value):
    """按原格式提取日期和时间，缺失时保留空值。"""
    for pattern, fmt in (
        (r"\d{4}-\d{1,2}-\d{1,2}\s+\d{1,2}:\d{1,2}:\d{1,2}", "%Y-%m-%d %H:%M:%S"),
        (r"\d{4}-\d{1,2}-\d{1,2}\s+\d{1,2}:\d{1,2}", "%Y-%m-%d %H:%M"),
        (r"\d{4}-\d{1,2}-\d{1,2}", "%Y-%m-%d"),
        (r"\d{1,2}:\d{1,2}:\d{1,2}", "%H:%M:%S"),
    ):
        match = re.search(pattern, value)
        if match:
            try:
                return datetime.strptime(match[0], fmt).strftime("%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
    return None


def pages(ctx, url, seen, *, detail=False):
    """按列表或主题各自的页数限制翻页，拦截循环和站外地址。"""
    for _ in range(ctx.page_limit):
        if url in seen or not ctx.allows(url):
            break
        seen.add(url)
        base, doc = ctx.html(url, encoding="auto-cn", detail=detail)
        yield base, doc
        link = doc.select_one("div.pg a.nxt[href]")
        if not link:
            break
        url = urldefrag(urljoin(base, link["href"])).url


def collect(ctx):
    """采集主题及其可见楼层，跨页保留主帖来源编号。

    Args:
        ctx: 站点配置和受限请求上下文。

    Yields:
        forum 类型记录，主帖指向自身，楼中楼指向对应回复。
    """
    sections = [s for s in ctx.sections if s in SECTIONS]
    if "__default__" in ctx.sections:
        sections.extend(["游戏杂谈区", "PC新游发布与体验区"])
    if not sections:
        raise ValueError("未找到支持的版块")
    seen = set()
    for section in dict.fromkeys(sections):
        for base, listing in pages(ctx, "https://bbs.3dmgame.com/" + SECTIONS[section], seen):
            for row in listing.select(
                '#threadlist tbody[id^="normalthread_"], #threadlist tbody[id^="stickthread_"]'
            ):
                ctx.raise_if_cancelled()
                link = row.select_one('th.common a[href*="thread-"], th.new a[href*="thread-"]')
                if not link:
                    continue
                match = re.search(r"thread-(\d+)-", link["href"])
                if not match:
                    continue
                topic = match[1]
                flags = ["top"] if row["id"].startswith("stickthread_") else []
                if row.select_one('th img[src*="digest"]'):
                    flags.append("digest")
                comments, views = [
                    int(v) if v.isdecimal() else -1 for v in (text(row, "td.num a"), text(row, "td.num em"))
                ]
                first = None
                start = urldefrag(urljoin(base, link["href"])).url
                for url, doc in pages(ctx, start, seen, detail=True):
                    title = text(doc, "#thread_subject")
                    category = text(doc, "#thread_types a.xw1")
                    if not category:
                        links = doc.select('#pt a[href*="typeid="]')
                        category = " ".join(links[-1].get_text().split()) if links else ""
                    for post in doc.select('#postlist > div[id^="post_"]'):
                        ctx.raise_if_cancelled()
                        pid = post["id"].removeprefix("post_")
                        if first is None:
                            first = pid
                        nodes = [post]
                        if pid != first:
                            nodes.extend(post.select("div.psth li, div.cm li"))
                        index = 0
                        for node in nodes:
                            if any("此帖仅作者可见" in tag.get_text() for tag in node.select("div.locked")):
                                continue
                            if node is post:
                                body = node.select_one("td.t_f")
                                if not body:
                                    continue
                                source, parent = pid, first
                                kind = "thread" if pid == first else "comment"
                                raw = body.decode(formatter=FORMAT)
                                level = text(node, "td.plc > div.pi > strong")
                                number = level.replace("#", "").strip()
                                floor = (
                                    1
                                    if pid == first
                                    else FLOORS.get(level, int(number) if number.isdecimal() else -1)
                                )
                                published = date(text(node, 'div.authi em[id^="authorposton"]'))
                                edited = (
                                    next(
                                        (
                                            date(e.get_text())
                                            for e in node.select("div.pi em.xg1")
                                            if "最后编辑" in e.get_text()
                                        ),
                                        None,
                                    )
                                    or published
                                )
                                author = node.select_one("div.authi a")
                                profile = node.select_one('div.authi a[href*="space-uid-"]')
                            else:
                                index += 1
                                parent, floor, kind = pid, index, "featured"
                                cid = node.get("id", "")
                                source = cid.split("comment_")[-1] if "comment_" in cid else f"{pid}_{index}"
                                raw = node.get_text()
                                published = edited = date(text(node, "span.xg1"))
                                author = profile = node.select_one('a[href*="space-uid-"]')
                            uid = re.search(r"space-uid-(\d+)", profile["href"]) if profile else None
                            yield {
                                "uuid": hashlib.md5(
                                    f"forum{topic}{source}{edited}{raw}".encode(), usedforsecurity=False
                                ).hexdigest(),
                                "source_id": source,
                                "data_version": 1,
                                "entity_type": "forum",
                                "url": url,
                                "tags": [],
                                "platform": "3DMGAME论坛",
                                "section": section,
                                "spider_name": ctx.site,
                                "crawled_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                "publish_at": published,
                                "last_edit_at": edited,
                                "author_id": uid[1] if uid else "",
                                "author_name": author.get_text() if author else "",
                                "nsfw": False,
                                "aigc": False,
                                "topic_id": topic,
                                "parent_id": parent,
                                "floor": floor,
                                "thread_type": kind,
                                "category_tag": category,
                                "title": title,
                                "raw_content": raw,
                                "status_flags": flags,
                                "comments": comments if kind == "thread" else -1,
                                "views": views if kind == "thread" else -1,
                                "likes": -1,
                                "dislikes": -1,
                                "collections": -1,
                            }
