"""论坛列表、关键词和主题内回复。"""

import hashlib
import re
import time
from datetime import datetime
from urllib.parse import parse_qs, urldefrag, urljoin, urlsplit

from bs4.dammit import EntitySubstitution
from bs4.formatter import HTMLFormatter


class ForumFormatter(HTMLFormatter):
    """沿用旧正文 HTML 属性顺序和空标签形式。"""

    def attributes(self, tag):
        """按原始顺序返回属性。"""
        return tag.attrs.items()


FORMAT = ForumFormatter(entity_substitution=EntitySubstitution.substitute_xml, void_element_close_prefix="")

HOME = "https://www.javbus.com/forum/"
SECTION = "老司机福利讨论区"
FLAGS = {
    "011.small": "新人贴",
    "hot": "火热",
    "recommend": "推荐",
    "pollsmall": "投票",
    "folder_lock": "关闭的主题",
    "digest": "精华帖",
}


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


def text(node, selector):
    """获取首个匹配元素的文字。"""
    tag = node.select_one(selector)
    return tag.get_text() if tag else ""


def param(url, key):
    """从相对或绝对链接取论坛编号。"""
    values = parse_qs(urlsplit(url).query).get(key)
    return values[0].strip() if values else None


def pages(ctx, url, seen, first=None, *, detail=False):
    """对列表及回复分别限制页数，表单返回页无需再次请求。"""
    for _ in range(ctx.page_limit):
        if not ctx.allows(url) or url in seen:
            break
        seen.add(url)
        if first is not None:
            doc, first = first, None
        else:
            url, doc = ctx.html(url, detail=detail)
        yield url, doc
        nxt = doc.select_one("a.nxt[href]")
        if not nxt:
            break
        url = urldefrag(urljoin(url, nxt["href"])).url


def collect(ctx):
    """从版块或搜索结果进入主题，跨页保留主帖编号。

    Args:
        ctx: 请求上下文及站点参数。
    Yields:
        主帖、普通回复及其点评。
    """
    search = ctx.mode == "keyword"
    if search:
        action = HOME + "search.php?mod=forum"
        _, doc = ctx.html(action, auxiliary=True)
        token = doc.select_one('input[name="formhash"]')
        if not token or not token.get("value"):
            raise ValueError("缺少论坛搜索表单标识")
    elif SECTION not in ctx.sections and "__default__" not in ctx.sections:
        raise ValueError("未找到支持的版块")
    seen = set()
    next_search = 0
    for keyword in ctx.keywords if search else [None]:
        if search and not ctx.offline:
            while (remaining := next_search - time.monotonic()) > 0:
                ctx.raise_if_cancelled()
                time.sleep(min(remaining, 0.2))
            next_search = time.monotonic() + 90
        start, first = (
            ctx.post_form(action, {"srchtxt": keyword, "searchsubmit": "yes", "formhash": token["value"]})
            if search
            else (HOME + "forum.php?mod=forumdisplay&fid=2", None)
        )
        for base, listing in pages(ctx, start, set(), first):
            for row in listing.select("li.pbw" if search else 'tbody[id^="normalthread_"]'):
                ctx.raise_if_cancelled()
                link = row.select_one("h3 a[href]" if search else "a.s[href]")
                if not link:
                    continue
                flags = []
                if not search:
                    for icon in row.select('img[align="absmiddle"][src]'):
                        filename = icon["src"].split("/")[-1]
                        flag = next(
                            (v for k, v in FLAGS.items() if k in filename), f"未知标签[{filename.strip()}]"
                        )
                        if flag not in flags:
                            flags.append(flag)
                target = urldefrag(urljoin(base, link["href"])).url
                topic = param(target, "tid")
                title = category = ""
                parent = None
                for url, doc in pages(ctx, target, seen, detail=True):
                    topic = param(url, "tid") or topic
                    if not topic:
                        raise ValueError("论坛主题缺少编号")
                    for box in doc.select("div.nthread_postbox"):
                        ctx.raise_if_cancelled()
                        main = "nthread_firstpostbox" in box["class"]
                        source = box.get("id", topic).split("post_")[-1].strip()
                        if main:
                            parent = source
                            title = text(doc, ".nthread_info h1 span").strip()
                            category = text(doc, ".nthread_info h1 a font") or None
                        body = box.select_one("div.t_fsz" if main else "td.t_f")
                        if not body:
                            continue
                        raw = body.decode(formatter=FORMAT)
                        edited = date(text(box, "i.pstatus" if main else ':scope > em[id^="authorposton"]'))
                        author = (
                            doc.select_one(".viewthread_authorinfo .authi a")
                            if main
                            else box.select_one(".authi a")
                        )
                        floor = text(box, "strong a em") or text(box, "strong a").strip()
                        item = dict(
                            entity_type="forum",
                            data_version=1,
                            topic_id=topic,
                            url=url,
                            platform="Javbus",
                            spider_name=ctx.site,
                            section="关键词搜索" if search else SECTION,
                            crawled_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            nsfw=True,
                            aigc=False,
                            likes=-1,
                            dislikes=-1,
                            collections=-1,
                            comments=-1,
                            views=-1,
                            category_tag=category,
                            title=title,
                            source_id=source,
                            publish_at=(text(doc, "span.mr10") or None) if main else edited,
                            last_edit_at=edited,
                            parent_id=topic if main else parent or topic,
                            floor=1
                            if main
                            else (
                                2
                                if floor == "樓主"
                                else int(floor)
                                if floor.isdecimal() and int(floor)
                                else -1
                            ),
                            thread_type="thread" if main else "comment",
                            raw_content=raw,
                            status_flags=flags if main else [],
                            uuid=hashlib.md5(
                                f"forum{source}{edited}{raw}".encode(), usedforsecurity=False
                            ).hexdigest(),
                        )
                        if author or not main:
                            item.update(
                                author_id=param(author.get("href", ""), "uid") if author else None,
                                author_name=author.get_text() if author else "",
                            )
                        if main:
                            for key, selector in (
                                ("likes", "#recommendv_add"),
                                ("collections", "#favoritenumber"),
                                ("comments", ".authi.mb5 span.y:not(.mr10)"),
                                ("views", ".authi.mb5 span.mr10.y"),
                            ):
                                number = re.search(r"\d+", text(doc, selector))
                                if number:
                                    item[key] = int(number[0]) or -1
                        yield item
                        for group in box.select('div[id^="comment_"]'):
                            cid = group["id"].split("comment_")[-1].strip()
                            for index, node in enumerate(group.select(":scope > div"), 1):
                                detail = node.select_one(":scope > div.psti")
                                links = node.select("div > a")
                                if not detail or not links:
                                    continue
                                content = next((str(c) for c in detail.children if isinstance(c, str)), "")
                                uid = param(links[0].get("href", ""), "uid")
                                name = links[-1].get_text().strip()
                                if not (content and uid and name):
                                    continue
                                published = date(text(detail, "span"))
                                yield dict(
                                    item,
                                    uuid=hashlib.md5(
                                        f"forum{cid}{edited}{content}".encode(), usedforsecurity=False
                                    ).hexdigest(),
                                    source_id=cid,
                                    author_id=uid,
                                    author_name=name,
                                    raw_content=content,
                                    status_flags=[],
                                    floor=index,
                                    publish_at=published,
                                    last_edit_at=published,
                                    thread_type="featured",
                                    parent_id=source,
                                    likes=-1,
                                    collections=-1,
                                    comments=-1,
                                    views=-1,
                                )
