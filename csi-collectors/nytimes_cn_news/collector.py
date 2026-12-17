"""纽约时报中文网默认栏目采集，沿用原文章标识和去重规则。"""

import hashlib
import re
from datetime import datetime
from urllib.parse import urldefrag, urljoin

from bs4.dammit import EntitySubstitution
from bs4.formatter import HTMLFormatter

BASE = "https://cn.nytimes.com"
SECTIONS = {
    "首页": "/",
    "国际": "/world/",
    "亚太": "/asia-pacific/",
    "南亚": "/south-asia/",
    "美国": "/usa/",
    "美洲": "/americas/",
    "欧洲": "/europe/",
    "中东": "/mideast/",
    "非洲": "/africa/",
    "中国": "/china/",
    "时政": "/policy/",
    "经济": "/china-ec/",
    "社会": "/society/",
    "中外关系": "/foreign-relations/",
    "港澳台": "/hk-taiwan/",
    "商业与经济": "/business/",
    "全球经济": "/global-ec/",
    "中国经济": "/china-ec/",
    "交易录": "/dealbook/",
    "镜头": "/lens/",
    "科技": "/technology/",
    "科技公司": "/bits/",
    "科技与你": "/personal-tech/",
    "科学": "/science/",
    "健康": "/health/",
    "教育": "/education/",
    "文化": "/culture/",
    "阅读": "/books/",
    "艺术": "/art/",
    "电影与电视": "/film-tv/",
    "体育": "/sports/",
    "风尚": "/style/",
    "时尚": "/fashion/",
    "美食与美酒": "/food-wine/",
    "生活方式": "/lifestyle/",
    "旅游": "/travel/",
    "房地产": "/real-estate/",
    "观点与评论": "/opinion/",
    "专栏作者": "/op-column/",
    "观点": "/op-ed/",
    "漫画": "/cartoon/",
}
ARTICLE = re.compile(r"^/[a-z0-9-]+/(\d{8})/([^/?#]+)/?$", re.I)


class ArticleFormatter(HTMLFormatter):
    """按原顺序输出属性，避免正文摘要随属性排序变化。"""

    def attributes(self, tag):
        """保留源标签的属性顺序。"""
        return tag.attrs.items()


FORMAT = ArticleFormatter(entity_substitution=EntitySubstitution.substitute_xml, void_element_close_prefix="")


def timestamp(value):
    """与原站点保持一致，保留当地时间并补齐缺失的时分秒。"""
    match = re.match(r"(\d{4}-\d\d-\d\d)(?:[T\s](\d\d:\d\d)(:\d\d)?)?", value)
    if match:
        return match[1] + " " + (match[2] or "00:00") + (match[3] or ":00")
    return None


def meta(doc, name):
    """按网页原有优先级读取元数据。"""
    for key in ("name", "id", "property"):
        tag = doc.find("meta", attrs={key: name, "content": True})
        if tag and tag["content"].strip():
            return tag["content"].strip()
    return ""


def collect(ctx):
    """按栏目处理分页和详情，同一链接只请求一次。

    Args:
        ctx: 站点的输入、取消检查和受限页面请求接口。

    Yields:
        兼容原下游校验器的文章字典。
    """
    sections = [s for s in ctx.sections if s != "__default__"]
    if "__default__" in ctx.sections and "中国" not in sections:
        sections.append("中国")
    if not any(s in SECTIONS for s in sections):
        raise ValueError("未找到支持的栏目")
    seen = set()
    for section in sections:
        if section not in SECTIONS:
            continue
        page = BASE + SECTIONS[section]
        for _ in range(ctx.page_limit):
            if page in seen or not ctx.allows(page):
                break
            seen.add(page)
            base, listing = ctx.html(page)
            for link in listing.select("h3.sectionLeadHeader > a[href], h3.regularSummaryHeadline > a[href]"):
                ctx.raise_if_cancelled()
                href = link["href"]
                if not ARTICLE.fullmatch(re.split(r"[?#]", href, maxsplit=1)[0]):
                    continue
                url = urldefrag(urljoin(base, href)).url
                if url in seen or not ctx.allows(url):
                    continue
                seen.add(url)
                url, doc = ctx.html(url, detail=True)
                if "/dual/" in url or "javascript:" in url.lower():
                    continue
                source = meta(doc, "uuid")
                if not source:
                    match = re.search(r"/(\d{8})/([^/?#]+)", url)
                    if not match:
                        continue
                    source = "_".join(match.groups())
                article = doc.select_one("article.article-content")
                if not article:
                    continue
                heading = article.select_one("div.article-header h1")
                title = heading.get_text(strip=True) if heading else ""
                if not title:
                    title = re.sub(r"\s*[-–—]\s*纽约时报中文网\s*$", "", meta(doc, "headline")) or meta(
                        doc, "og:title"
                    )
                body = (
                    article.select("section.article-body div.article-paragraph")
                    or article.select("section.article-body")[:1]
                )
                raw = "".join(tag.decode(formatter=FORMAT) for tag in body).strip()
                if not title or not raw:
                    continue
                published = timestamp(meta(doc, "article:published_time") or meta(doc, "date"))
                edited = timestamp(meta(doc, "article:modified_time")) or published
                byline = article.select_one("div.byline address")
                author = meta(doc, "byline") or (byline.get_text(strip=True) if byline else "")
                image = article.select_one("figure.article-span-photo img[src]")
                cover = meta(doc, "og:image") or (image["src"].strip() if image else "")
                yield {
                    "uuid": hashlib.md5(
                        f"article{source}{edited}{raw}".encode(), usedforsecurity=False
                    ).hexdigest(),
                    "source_id": source,
                    "data_version": 1,
                    "entity_type": "article",
                    "url": url,
                    "tags": [],
                    "platform": "纽约时报中文网",
                    "section": section,
                    "spider_name": ctx.site,
                    "crawled_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "publish_at": published,
                    "last_edit_at": edited,
                    "author_id": author,
                    "author_name": author,
                    "nsfw": False,
                    "aigc": False,
                    "title": title,
                    "raw_content": raw,
                    "likes": -1,
                    **({"cover_image": cover} if cover else {}),
                }
            following = listing.select_one("div.pagination li.next > a[href]")
            if not following or not following["href"].strip():
                break
            page = urldefrag(urljoin(base, following["href"])).url
