"""公开贴文与已授权的关键词搜索，媒体只输出归档清单。"""

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from html import unescape
from urllib.parse import urlencode, urlsplit

search_query_id = "ph2fARFabkwfxqmSKQ1OPw"
search_features = {
    "rweb_video_screen_enabled": False,
    "rweb_cashtags_enabled": True,
    "profile_label_improvements_pcf_label_in_post_enabled": True,
    "responsive_web_profile_redirect_enabled": True,
    "rweb_tipjar_consumption_enabled": False,
    "verified_phone_label_enabled": False,
    "creator_subscriptions_tweet_preview_api_enabled": True,
    "responsive_web_graphql_timeline_navigation_enabled": True,
    "premium_content_api_read_enabled": False,
    "communities_web_enable_tweet_community_results_fetch": True,
    "c9s_tweet_anatomy_moderator_badge_enabled": True,
    "responsive_web_grok_analyze_button_fetch_trends_enabled": False,
    "responsive_web_grok_analyze_post_followups_enabled": True,
    "rweb_cashtags_composer_attachment_enabled": True,
    "responsive_web_jetfuel_frame": True,
    "rweb_sports_post_context_enabled": True,
    "responsive_web_grok_share_attachment_enabled": True,
    "responsive_web_grok_annotations_enabled": True,
    "articles_preview_enabled": True,
    "responsive_web_edit_tweet_api_enabled": True,
    "rweb_conversational_replies_downvote_enabled": False,
    "graphql_is_translatable_rweb_tweet_is_translatable_enabled": True,
    "view_counts_everywhere_api_enabled": True,
    "longform_notetweets_consumption_enabled": True,
    "responsive_web_twitter_article_tweet_consumption_enabled": True,
    "content_disclosure_indicator_enabled": True,
    "content_disclosure_ai_generated_indicator_enabled": True,
    "responsive_web_grok_show_grok_translated_post": True,
    "responsive_web_grok_analysis_button_from_backend": True,
    "post_ctas_fetch_enabled": False,
    "freedom_of_speech_not_reach_fetch_enabled": True,
    "standardized_nudges_misinfo": True,
    "tweet_with_visibility_results_prefer_gql_limited_actions_policy_enabled": True,
    "longform_notetweets_rich_text_read_enabled": True,
    "longform_notetweets_inline_media_enabled": False,
    "responsive_web_nested_quote_preview_enabled": True,
    "responsive_web_grok_image_annotation_enabled": True,
    "responsive_web_grok_imagine_annotation_enabled": True,
    "responsive_web_grok_community_note_auto_translation_is_enabled": True,
    "responsive_web_enhance_cards_enabled": False,
}


def safe_int(value):
    """兼容旧统计值和视频码率。"""
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def build_post(ctx, data, raw_data, section):
    """将嵌入数据或搜索结果统一转换为贴文。

    Args:
        ctx: 采集参数。
        data: 已统一字段名的贴文数据。
        raw_data: 原始接口中的完整贴文对象。
        section: 默认采集或关键词搜索来源。

    Returns:
        dict | None: 时间范围内的完整贴文，否则返回 None。

    Raises:
        ValueError: 贴文标识、正文或发布时间无效。
    """
    source_id = data.get("id_str")
    text = data.get("text")
    if not isinstance(source_id, str) or not re.fullmatch(r"[1-9][0-9]{0,39}", source_id):
        raise ValueError("推文 ID 缺失或格式异常")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("推文接口未返回正文")
    try:
        try:
            published = datetime.fromisoformat(data["created_at"].replace("Z", "+00:00"))
        except ValueError:
            published = datetime.strptime(data["created_at"], "%a %b %d %H:%M:%S %z %Y")
        if published.tzinfo is None:
            published = published.replace(tzinfo=timezone.utc)
    except (KeyError, AttributeError, TypeError, ValueError) as exc:
        raise ValueError("推文发布时间缺失或格式异常") from exc
    timestamp = published.timestamp()
    if ctx.start_time is not None and timestamp < ctx.start_time:
        return
    if ctx.end_time is not None and timestamp > ctx.end_time:
        return

    user = data.get("user") or {}
    entities = data.get("entities") or {}
    parent_id = data.get("in_reply_to_status_id_str")
    post_type = "reply" if parent_id else "original"
    if not parent_id and data.get("quoted_tweet"):
        post_type = "repost"
        parent_id = data["quoted_tweet"].get("id_str")

    raw_content = json.dumps(raw_data, ensure_ascii=False, sort_keys=True)
    last_edit_at = None
    item = {}
    item["uuid"] = hashlib.md5(
        f"post{source_id}{last_edit_at}{raw_content}".encode(), usedforsecurity=False
    ).hexdigest()
    item["source_id"] = source_id
    item["data_version"] = 1
    item["entity_type"] = "post"
    screen_name = user.get("screen_name") or "i/web"
    item["url"] = f"https://x.com/{screen_name}/status/{source_id}"
    item["platform"] = "Twitter"
    item["section"] = section
    item["spider_name"] = ctx.site
    item["crawled_at"] = datetime.now(timezone.utc).isoformat()
    item["publish_at"] = published.astimezone(timezone.utc).isoformat()
    item["last_edit_at"] = last_edit_at
    item["author_id"] = user.get("id_str")
    item["author_name"] = user.get("name")
    item["raw_content"] = raw_content
    item["clean_content"] = unescape(text)
    item["post_type"] = post_type
    if parent_id:
        item["parent_id"] = str(parent_id)
    item["tags"] = [tag["text"] for tag in entities.get("hashtags", []) if tag.get("text")]
    item["mentions"] = [
        mention["id_str"] for mention in entities.get("user_mentions", []) if mention.get("id_str")
    ]
    item["nsfw"] = bool(data.get("possibly_sensitive", False))
    item["aigc"] = False
    item["metrics"] = {}
    for field, source_field in (
        ("likes", "favorite_count"),
        ("comments", "conversation_count"),
        ("shares", "retweet_count"),
    ):
        count = safe_int(data.get(source_field))
        item["metrics"][field] = count if count is not None else -1

    # 媒体清单交给媒体处理器归档，正文与原始数据仍按原值保存。
    media_entries = (
        (data.get("extended_entities") or {}).get("media")
        or entities.get("media")
        or data.get("mediaDetails")
        or []
    )
    if not media_entries and isinstance(data.get("photos"), list):
        media_entries = [
            {**photo, "type": "photo", "media_url_https": photo.get("url")}
            for photo in data["photos"]
            if isinstance(photo, dict)
        ]
    item["media_resources"] = []
    for media in media_entries:
        if not isinstance(media, dict):
            continue
        media_type = media.get("type")
        media_id = media.get("id_str") or media.get("media_key")
        image_url = media.get("media_url_https") or media.get("media_url")
        metadata = {"media_id": str(media_id)} if media_id else {}
        dimensions = media.get("original_info") or {}
        metadata.update({key: dimensions[key] for key in ("width", "height") if key in dimensions})
        if media_type in {"video", "animated_gif"}:
            variants = (media.get("video_info") or data.get("video") or {}).get("variants") or []
            videos = [
                variant
                for variant in variants
                if isinstance(variant, dict)
                and (variant.get("content_type") or variant.get("type")) == "video/mp4"
                and (variant.get("url") or variant.get("src"))
            ]
            if videos:
                video = max(videos, key=lambda variant: safe_int(variant.get("bitrate")) or 0)
                video_url = video.get("url") or video.get("src")
                if (
                    isinstance(video_url, str)
                    and urlsplit(video_url).scheme in {"http", "https"}
                    and urlsplit(video_url).hostname
                ):
                    item["media_resources"].append(
                        {**metadata, "source_url": video_url, "type": "video", "role": "content"}
                    )
        if (
            isinstance(image_url, str)
            and urlsplit(image_url).scheme in {"http", "https"}
            and urlsplit(image_url).hostname
        ):
            item["media_resources"].append(
                {
                    **metadata,
                    "source_url": image_url,
                    "type": "image",
                    "role": "poster" if media_type in {"video", "animated_gif"} else "content",
                }
            )
    item["files_urls"] = list(dict.fromkeys(media["source_url"] for media in item["media_resources"]))
    return item


def collect(ctx):
    """按链接或搜索游标读取贴文，逐条转换并去重。

    Args:
        ctx: 隔离的请求和授权配置。
    Yields:
        时间范围内正文完整的贴文。
    """
    if ctx.start_time is not None and ctx.end_time is not None and ctx.start_time > ctx.end_time:
        raise ValueError("采集开始时间不能晚于结束时间")
    if ctx.mode == "default":
        tweet_urls = ctx.params.get("tweet_urls")
        tweet_ids = ctx.params.get("tweet_ids")
        targets_seen = []
        for value in (tweet_urls, tweet_ids):
            if value is None:
                continue
            targets = value.split(",") if isinstance(value, str) else value
            if not isinstance(targets, (list, tuple)):
                targets = [targets]
            for target in targets:
                target = str(target).strip()
                if not target:
                    continue
                source_id = target
                if not re.fullmatch(r"[1-9][0-9]{0,39}", source_id):
                    parsed = urlsplit(target)
                    match = re.fullmatch(
                        r"/(?:[A-Za-z0-9_]+|i/web)/status/([1-9][0-9]{0,39})"
                        r"(?:/(?:photo|video)/[0-9]+)?/?",
                        parsed.path,
                    )
                    if (
                        parsed.scheme not in {"http", "https"}
                        or parsed.hostname
                        not in {
                            "x.com",
                            "www.x.com",
                            "mobile.x.com",
                            "twitter.com",
                            "www.twitter.com",
                            "mobile.twitter.com",
                        }
                        or not match
                    ):
                        raise ValueError("采集目标必须为有效的 X/Twitter 推文链接或数字 ID")
                    source_id = match.group(1)
                if source_id not in targets_seen:
                    targets_seen.append(source_id)
        if not targets_seen:
            raise ValueError("请通过 tweet_urls 或 tweet_ids 指定要采集的推文")
        for requested_id in targets_seen:
            _, text = ctx.get(
                f"https://cdn.syndication.twimg.com/tweet-result?id={requested_id}&lang=en&token=1", detail=True
            )
            data = json.loads(text)
            if (
                not isinstance(data, dict)
                or data.get("__typename") != "Tweet"
                or data.get("id_str") != requested_id
                or data.get("note_tweet")
            ):
                raise ValueError("公开贴文不可用、编号不匹配或长文不完整")
            item = build_post(ctx, data, data, "__default__")
            if item:
                yield item
        return

    query_id = ctx.params.get("search_query_id", search_query_id)
    product = ctx.params.get("search_product", "Latest")
    features = ctx.params.get("search_features", {})
    if isinstance(features, str):
        features = json.loads(features)
    if not isinstance(features, dict) or not all(
        isinstance(k, str) and type(v) is bool for k, v in features.items()
    ):
        raise ValueError("搜索开关必须是布尔值对象")
    if (
        product not in ("Latest", "Top")
        or not isinstance(query_id, str)
        or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", query_id)
    ):
        raise ValueError("搜索参数无效")
    managed = not ctx.offline and getattr(ctx, "has_credentials", False)
    if managed:
        fields = ctx.get_credentials()
        account = {key.lower(): value for key, value in fields["account"].items()}
        application = {key.lower(): value for key, value in fields["application"].items()}
        authorization = account.get("authorization") or application.get("authorization", "")
        if not re.fullmatch(r"(?i)Bearer [\x21-\x7e]+", authorization):
            raise ValueError("请在账号或平台凭据中填写含 Bearer 前缀的 authorization")
        cookie = account.get("cookie", "")
        if "\r" in cookie or "\n" in cookie:
            raise ValueError("Cookie 应为单行文本")
        ctx.cookies = {k: account[k] for k in ("auth_token", "ct0") if k in account}
        for part in cookie.split(";"):
            name, sep, value = part.strip().partition("=")
            if sep and name in ("auth_token", "ct0"):
                if name in ctx.cookies:
                    raise ValueError("Cookie 与独立字段只能选择一种填写方式")
                ctx.cookies[name] = value
        if not all(re.fullmatch(r"[\x21-\x3a\x3c-\x7e]+", ctx.cookies.get(k, "")) for k in ("auth_token", "ct0")):
            raise ValueError("账号凭据必须包含 auth_token 和 ct0，支持 cookie 或独立字段")
        ctx.headers["authorization"] = authorization
    if not ctx.offline and not (
        ctx.headers.get("authorization") and ctx.cookies.get("auth_token") and ctx.cookies.get("ct0")
    ):
        raise ValueError("需要平台授权头和有效登录态")
    ctx.headers = {
        "origin": "https://x.com",
        "x-twitter-active-user": "yes",
        "x-twitter-auth-type": "OAuth2Session",
        "x-twitter-client-language": "en",
        **ctx.headers,
    }
    seen = set()
    initial = ctx.cookies.copy()
    for keyword in ctx.keywords:
        ctx.cookies = initial.copy()
        ctx.headers["referer"] = "https://x.com/search?" + urlencode(
            {"q": keyword, "f": "live" if product == "Latest" else "top"}
        )
        cursors = set()
        cursor = None
        query = keyword
        if ctx.start_time is not None:
            start_date = datetime.fromtimestamp(ctx.start_time, timezone.utc).date()
            query += f" since:{start_date.isoformat()}"
        if ctx.end_time is not None:
            end_date = datetime.fromtimestamp(ctx.end_time, timezone.utc).date() + timedelta(days=1)
            query += f" until:{end_date.isoformat()}"
        variables = {
            "rawQuery": query,
            "count": 20,
            "querySource": "typed_query",
            "product": product,
            "withGrokTranslatedBio": False,
            "withQuickPromoteEligibilityTweetFields": False,
        }
        for _ in range(ctx.page_limit):
            if cursor:
                variables["cursor"] = cursor
            if not ctx.offline and not ctx.cookies.get("ct0"):
                if managed:
                    ctx.report_account_status("expired")
                raise ValueError("搜索登录态已失效")
            ctx.headers["x-csrf-token"] = ctx.cookies.get("ct0", "")
            try:
                data = ctx.post_json(
                    f"https://x.com/i/api/graphql/{query_id}/SearchTimeline",
                    {"variables": variables, "features": {**search_features, **features}, "queryId": query_id},
                )
            except ValueError as exc:
                status = getattr(exc, "status_code", None)
                if managed and status in (401, 403):
                    ctx.report_account_status("expired" if status == 401 else "denied")
                elif managed and status == 429:
                    delay = exc.retry_after or ""
                    reset = exc.rate_limit_reset or ""
                    seconds = int(delay) if re.fullmatch(r"\d{1,9}", delay) else 60
                    if re.fullmatch(r"\d{1,11}", reset):
                        seconds = max(seconds, int(reset) - int(datetime.now(timezone.utc).timestamp()))
                    ctx.report_account_status("limited", retry_after=min(max(seconds, 1), 31536000))
                raise
            if data.get("errors"):
                raise ValueError("搜索接口返回错误，请核对授权、限流及接口配置")
            try:
                instructions = data["data"]["search_by_raw_query"]["search_timeline"]["timeline"][
                    "instructions"
                ]
            except (KeyError, TypeError) as exc:
                raise ValueError("twitter 搜索结果结构异常，不能当作无搜索结果") from exc
            if not isinstance(instructions, list):
                raise ValueError("twitter 搜索时间线格式异常")
            entries = []
            ended = False
            for instruction in instructions:
                if not isinstance(instruction, dict):
                    raise ValueError("twitter 搜索时间线指令格式异常")
                added = instruction.get("entries") or []
                if not isinstance(added, list):
                    raise ValueError("twitter 搜索时间线条目格式异常")
                entries.extend(added)
                if instruction.get("entry"):
                    entries.append(instruction["entry"])
                if (
                    instruction.get("type") == "TimelineTerminateTimeline"
                    and instruction.get("direction") == "Bottom"
                ):
                    ended = True
            cursor = None
            tweet_count = 0
            for entry in entries:
                if not isinstance(entry, dict):
                    raise ValueError("twitter 搜索时间线条目格式异常")
                content = entry.get("content") or {}
                if not isinstance(content, dict):
                    raise ValueError("twitter 搜索条目内容格式异常")
                if content.get("cursorType") == "Bottom":
                    cursor = content.get("value")
                if content.get("promotedMetadata"):
                    continue
                contents = [content.get("itemContent") or {}]
                modules = content.get("items") or []
                if not isinstance(modules, list):
                    raise ValueError("twitter 搜索模块格式异常")
                for module in modules:
                    if not isinstance(module, dict) or not isinstance(module.get("item"), dict):
                        raise ValueError("twitter 搜索模块条目格式异常")
                    contents.append(module["item"].get("itemContent") or {})
                for item_content in contents:
                    if not isinstance(item_content, dict):
                        raise ValueError("twitter 搜索推文条目格式异常")
                    if item_content.get("promotedMetadata"):
                        continue
                    results = item_content.get("tweet_results") or {}
                    if not isinstance(results, dict):
                        raise ValueError("twitter 搜索推文结果格式异常")
                    tweet = results.get("result")
                    if not tweet:
                        continue
                    if not isinstance(tweet, dict):
                        raise ValueError("twitter 搜索推文格式异常")
                    if tweet.get("__typename") == "TweetWithVisibilityResults":
                        tweet = tweet.get("tweet") or {}
                    if not isinstance(tweet, dict):
                        raise ValueError("twitter 搜索推文格式异常")
                    if tweet.get("__typename") in {"TweetTombstone", "TweetUnavailable"}:
                        continue
                    if not isinstance(tweet.get("legacy"), dict):
                        raise ValueError("twitter 搜索结果缺少推文正文结构")
                    tweet_count += 1
                    legacy = tweet["legacy"]
                    source_id = tweet.get("rest_id") or legacy.get("id_str")
                    if not isinstance(source_id, str):
                        raise ValueError("twitter 搜索结果缺少推文 ID")
                    if source_id in seen:
                        continue
                    note = ((tweet.get("note_tweet") or {}).get("note_tweet_results") or {}).get(
                        "result"
                    ) or {}
                    text = note.get("text") or legacy.get("full_text")
                    if (tweet.get("note_tweet") or legacy.get("truncated")) and not note.get("text"):
                        raise ValueError("twitter 搜索结果未提供长推文完整正文")
                    user = ((tweet.get("core") or {}).get("user_results") or {}).get("result") or {}
                    user_core = user.get("core") or user.get("legacy") or {}
                    repost = (legacy.get("retweeted_status_result") or {}).get("result") or {}
                    parent_id = legacy.get("in_reply_to_status_id_str")
                    quoted_id = legacy.get("quoted_status_id_str") or repost.get("rest_id")
                    normalized = {
                        **legacy,
                        "id_str": source_id,
                        "text": text,
                        "user": {
                            "id_str": user.get("rest_id") or legacy.get("user_id_str"),
                            "name": user_core.get("name"),
                            "screen_name": user_core.get("screen_name"),
                        },
                        "entities": note.get("entity_set") or legacy.get("entities") or {},
                        "conversation_count": legacy.get("reply_count"),
                        "in_reply_to_status_id_str": parent_id,
                        "quoted_tweet": {"id_str": quoted_id} if quoted_id else None,
                    }
                    item = build_post(ctx, normalized, tweet, "关键词搜索")
                    if item is not None:
                        seen.add(source_id)
                        yield item

            if ended or not tweet_count or not isinstance(cursor, str) or not cursor or cursor in cursors:
                break
            cursors.add(cursor)
    if managed:
        ctx.report_account_status("success")
