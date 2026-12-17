"""澎湃新闻要闻及关键词搜索。"""

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

API = "https://api.thepaper.cn/"
CST = timezone(timedelta(hours=8))
logger = logging.getLogger(__name__)


def timestamp(value):
    """按北京时间转换毫秒时间戳，保持跨环境的去重标识一致。"""
    if value:
        return datetime.fromtimestamp(int(value) / 1000, CST).strftime("%Y-%m-%d %H:%M:%S")
    return value


def collect(ctx):
    """用分页参数和上一页游标请求新闻列表，按文章编号去重。

    Args:
        ctx: 站点参数、受限请求与取消检查。

    Yields:
        从页面内嵌 JSON 提取的文章。
    """
    search = ctx.mode == "keyword"
    if not search and not {"要闻", "__default__"}.intersection(ctx.sections):
        raise ValueError("未找到支持的栏目")
    seen = set()
    blocked = produced = invalid = False
    for keyword in ctx.keywords if search else [None]:
        cursor = ""
        for page in range(1, ctx.page_limit + 1):
            if search:
                path = "search/web/news"
                params = {"word": keyword, "orderType": 1, "pageNum": page, "pageSize": 100, "searchType": 1}
            else:
                path = "contentapi/nodeCont/getByChannelId"
                params = {
                    "channelId": "",
                    "excludeContIds": [],
                    "listRecommendIds": [],
                    "pageNum": page,
                    "pageSize": 50,
                    "startTime": cursor,
                }
            data = ctx.post_json(API + path, params).get("data")
            if not isinstance(data, dict) or not isinstance(data.get("list"), list):
                raise ValueError("新闻列表响应格式异常")
            for entry in data["list"]:
                ctx.raise_if_cancelled()
                if not isinstance(entry, dict):
                    invalid = True
                    logger.warning("跳过格式异常的澎湃新闻列表项")
                    continue
                if str(entry.get("contType")) == "8" or entry.get("trackArticleType") == "直播":
                    continue
                key = str(entry.get("contId") or "")
                if not key or key in seen:
                    continue
                seen.add(key)
                try:
                    url, doc = ctx.html(
                        "https://www.thepaper.cn/newsDetail_forward_" + quote(key, safe=""), detail=True
                    )
                except ValueError as exc:
                    # 固定站内详情可能重定向到外站。仅跳过 SDK 已拒绝的链接，预算等错误继续上报。
                    if str(exc) != "请求目标或次数不符合站点约束":
                        raise
                    blocked = True
                    continue
                script = doc.select_one("script#__NEXT_DATA__")
                try:
                    props = json.loads(script.string if script else "")["props"]["pageProps"]
                    payload = props["detailData"]
                    # 搜索结果可能缺少类型，详情中的直播也不作为文章处理。
                    if "liveDetail" in payload and "contentDetail" not in payload:
                        continue
                    detail = payload["contentDetail"]
                    source = str(props.get("contId") or "")
                    raw = detail["content"]
                    if not source or not isinstance(raw, str) or not raw.strip():
                        raise ValueError("文章标识或正文缺失")
                    edited = timestamp(detail.get("updateTime"))
                    published = timestamp(detail.get("publishTime"))
                    tags = detail.get("tagList")
                except (KeyError, TypeError, ValueError, OverflowError, OSError) as exc:
                    invalid = True
                    logger.warning("跳过异常文章详情，编号=%s，原因=%s", key, type(exc).__name__)
                    continue
                produced = True
                yield {
                    "uuid": hashlib.md5(
                        f"article{source}{edited}{raw}".encode(), usedforsecurity=False
                    ).hexdigest(),
                    "source_id": source,
                    "data_version": 1,
                    "entity_type": "article",
                    "url": url,
                    "tags": [tag.get("tag") for tag in tags if isinstance(tag, dict)] if isinstance(tags, list) else [],
                    "platform": "澎湃新闻",
                    "section": "关键词搜索" if search else "要闻",
                    "spider_name": ctx.site,
                    "crawled_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "publish_at": published,
                    "last_edit_at": edited,
                    "author_name": str(detail.get("author") or "")
                    .replace("/", ",")
                    .replace(" ", ",")
                    .replace("、", ","),
                    "nsfw": False,
                    "aigc": False,
                    "title": detail.get("name"),
                    "raw_content": raw,
                    "cover_image": detail.get("pic"),
                    "likes": -1,
                }
            # 原搜索入口在显式指定页数时按页数继续，默认栏目始终要求下一页游标。
            if search:
                if not ctx.page_specified and not data.get("hasNext"):
                    break
            elif not data.get("hasNext") or data.get("startTime") is None:
                break
            else:
                cursor = str(data["startTime"])
    if invalid and not produced:
        raise ValueError("详情页未匹配标题或正文，未获得有效文章")
    if blocked and not produced:
        raise ValueError("请求目标或次数不符合站点约束")
