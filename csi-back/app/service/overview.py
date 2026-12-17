from loguru import logger
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from elasticsearch import AsyncElasticsearch

from app.schemas.constants import ALL_INDEX
from app.core.safe_mode import SAFE_FILTER, safe_mode, visible_query
from app.utils.search import CONTENT_TIME
from app.schemas.overview import (
    OverviewLatestIntelligenceItemSchema,
    OverviewLatestIntelligenceSchema,
    OverviewPlatformCountSchema,
    OverviewPlatformStatusSchema,
    OverviewSummaryStatusSchema,
    OverviewTimeBucketSchema,
    OverviewTimeSeriesStatsSchema,
    OverviewTimeUnitEnum,
)
from app.utils.date_time import parse_datetime

logger = logger.bind(name=__name__)

TZ_SH = timezone(timedelta(hours=8))


def _get_es_total(result: dict) -> int:
    total = result["hits"]["total"]
    return total["value"] if isinstance(total, dict) else total


def _start_of_month(d: date) -> date:
    return date(d.year, d.month, 1)


def _subtract_months_from_first_of_month(d: date, months: int) -> date:
    anchor = _start_of_month(d)
    y, m = anchor.year, anchor.month
    m -= months
    while m <= 0:
        m += 12
        y -= 1
    return date(y, m, 1)


def compute_time_window(
    unit: OverviewTimeUnitEnum, n: int, now: Optional[datetime] = None
) -> tuple[datetime, datetime]:
    if now is None:
        now = datetime.now(TZ_SH)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=TZ_SH)
    else:
        now = now.astimezone(TZ_SH)
    now = now.replace(microsecond=0)
    today = now.date()

    if unit == OverviewTimeUnitEnum.day:
        start_d = today - timedelta(days=n - 1)
    elif unit == OverviewTimeUnitEnum.week:
        start_d = today - timedelta(days=n * 7 - 1)
    else:
        start_d = _subtract_months_from_first_of_month(today, n)

    start_local = datetime.combine(start_d, datetime.min.time(), tzinfo=TZ_SH)
    return start_local, now


def _calendar_interval(unit: OverviewTimeUnitEnum) -> str:
    if unit == OverviewTimeUnitEnum.day:
        return "1d"
    if unit == OverviewTimeUnitEnum.week:
        return "1w"
    return "1M"


def _bucket_period_start(bucket: dict) -> datetime:
    if bucket.get("key_as_string"):
        dt = parse_datetime(bucket["key_as_string"])
        if dt:
            if dt.tzinfo is None:
                return dt.replace(tzinfo=TZ_SH)
            return dt.astimezone(TZ_SH)
    key_ms = bucket.get("key")
    if key_ms is not None:
        return datetime.fromtimestamp(key_ms / 1000.0, tz=TZ_SH)
    raise ValueError("无法解析直方图桶时间")


def _change_rate_percent(first_count: int, last_count: int, bucket_count: int) -> Optional[float]:
    if bucket_count < 2:
        if first_count == 0:
            return None
        return 0.0
    if first_count == 0:
        return None
    return (last_count - first_count) / first_count * 100.0


async def fetch_platform_status(es: AsyncElasticsearch) -> OverviewPlatformStatusSchema:
    count_filter = {"query": SAFE_FILTER} if safe_mode.get() else {}
    count_result = await es.count(index=ALL_INDEX, ignore_unavailable=True, **count_filter)
    total_doc_count = int(count_result.get("count", 0))

    body = {
        "size": 0,
        "query": visible_query({"match_all": {}}),
        "aggs": {
            "by_platform": {
                "terms": {"field": "platform.keyword", "size": 500, "order": {"_count": "desc"}}
            }
        },
    }
    result = await es.search(index=ALL_INDEX, ignore_unavailable=True, body=body)
    by_platform: list[OverviewPlatformCountSchema] = []
    for b in result.get("aggregations", {}).get("by_platform", {}).get("buckets", []):
        key = b.get("key")
        platform = key if isinstance(key, str) else (str(key) if key is not None else "")
        by_platform.append(OverviewPlatformCountSchema(platform=platform, doc_count=int(b.get("doc_count", 0))))

    return OverviewPlatformStatusSchema(by_platform=by_platform, total_doc_count=total_doc_count)


def _today_range_bounds(now: Optional[datetime] = None) -> tuple[datetime, datetime]:
    if now is None:
        now = datetime.now(TZ_SH)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=TZ_SH)
    else:
        now = now.astimezone(TZ_SH)
    now = now.replace(microsecond=0)
    today_start = datetime.combine(now.date(), datetime.min.time(), tzinfo=TZ_SH)
    return today_start, now


def _max_agg_to_datetime(agg: dict) -> Optional[datetime]:
    if not agg:
        return None
    s = agg.get("value_as_string")
    if s:
        dt = parse_datetime(s)
        if dt:
            if dt.tzinfo is None:
                return dt.replace(tzinfo=TZ_SH)
            return dt.astimezone(TZ_SH)
    v = agg.get("value")
    if v is None:
        return None
    try:
        return datetime.fromtimestamp(float(v) / 1000.0, tz=TZ_SH)
    except (TypeError, ValueError, OSError):
        return None


async def fetch_summary_status(es: AsyncElasticsearch) -> OverviewSummaryStatusSchema:
    today_start, now = _today_range_bounds()
    gte = today_start.isoformat()
    lte = now.isoformat()

    body = {
        "size": 0,
        "track_total_hits": True,
        "runtime_mappings": CONTENT_TIME,
        "aggs": {
            "today_crawled": {
                "filter": {"range": {"crawled_at": {"gte": gte, "lte": lte}}},
            },
            "today_new": {
                "filter": {"range": {"content_time": {"gte": gte, "lte": lte}}},
            },
            "latest_last_edit": {"max": {"field": "content_time"}},
        },
    }
    if safe_mode.get():
        body["query"] = SAFE_FILTER
    result = await es.search(index=ALL_INDEX, ignore_unavailable=True, body=body)
    total = _get_es_total(result)
    aggs = result.get("aggregations") or {}
    today_crawl = int(aggs.get("today_crawled", {}).get("doc_count", 0))
    today_new = int(aggs.get("today_new", {}).get("doc_count", 0))
    latest = _max_agg_to_datetime(aggs.get("latest_last_edit") or {})

    return OverviewSummaryStatusSchema(
        total_doc_count=total,
        today_crawl_count=today_crawl,
        today_new_count=today_new,
        latest_last_edit_at=latest,
    )


async def fetch_latest_intelligence(
    es: AsyncElasticsearch, limit: int
) -> OverviewLatestIntelligenceSchema:
    """查询按内容时间倒序排列的最新情报。

    Args:
        es: Elasticsearch 异步客户端。
        limit: 返回记录数量。

    Returns:
        仅包含可解析内容时间的情报记录及裁剪后的正文摘要。
    """
    body = {
        "size": limit,
        "track_total_hits": False,
        "runtime_mappings": CONTENT_TIME,
        "query": visible_query({"exists": {"field": "content_time"}}),
        "sort": [
            {"content_time": {"order": "desc", "unmapped_type": "date"}},
        ],
        "_source": [
            "uuid", "entity_type", "title", "clean_content", "platform",
            "section", "last_edit_at", "publish_at", "crawled_at", "is_highlighted",
        ],
    }
    result = await es.search(index=ALL_INDEX, ignore_unavailable=True, body=body)
    items: list[OverviewLatestIntelligenceItemSchema] = []
    for hit in result.get("hits", {}).get("hits", []):
        source = hit.get("_source") or {}
        entity_type = str(hit.get("_index") or "")
        if entity_type not in ALL_INDEX:
            entity_type = str(source.get("entity_type") or "").lower()
        if entity_type not in ALL_INDEX:
            continue
        timestamp = source.get("last_edit_at")
        title = source.get("title") or ""
        if entity_type == "post":
            timestamp = timestamp or source.get("publish_at") or source.get("crawled_at")
            title = title or " ".join((source.get("clean_content") or "").split())[:80] or "贴文"
        last_edit_at = parse_datetime(timestamp)
        if last_edit_at is None:
            continue
        if last_edit_at.tzinfo is None:
            last_edit_at = last_edit_at.replace(tzinfo=TZ_SH)
        last_edit_at = last_edit_at.astimezone(TZ_SH)
        items.append(OverviewLatestIntelligenceItemSchema(
            uuid=str(source.get("uuid") or hit.get("_id") or ""),
            entity_type=entity_type,
            title=str(title),
            clean_content=str(source.get("clean_content") or "")[:200],
            platform=str(source.get("platform") or ""),
            section=str(source.get("section") or ""),
            last_edit_at=last_edit_at,
            is_highlighted=source.get("is_highlighted") or False,
        ))
    return OverviewLatestIntelligenceSchema(items=items)


async def fetch_time_field_stats(
    es: AsyncElasticsearch,
    field: str,
    unit: OverviewTimeUnitEnum,
    n: int,
    platform_keyword: Optional[str] = None,
) -> OverviewTimeSeriesStatsSchema:
    start_local, end_local = compute_time_window(unit, n)
    day_span = (end_local.date() - start_local.date()).days + 1
    if day_span < 1:
        day_span = 1

    start_iso = start_local.isoformat()
    end_iso = end_local.isoformat()

    if field == "last_edit_at":
        field = "content_time"
    filter_clauses: list[dict] = [
        {"range": {field: {"gte": start_iso, "lte": end_iso}}},
    ]
    if platform_keyword:
        filter_clauses.append({"term": {"platform.keyword": platform_keyword}})
    if safe_mode.get():
        filter_clauses.append(SAFE_FILTER)

    body = {
        "query": {
            "bool": {
                "filter": filter_clauses,
            }
        },
        "size": 0,
        "track_total_hits": True,
        "aggs": {
            "timeline": {
                "date_histogram": {
                    "field": field,
                    "calendar_interval": _calendar_interval(unit),
                    "time_zone": "+08:00",
                    "min_doc_count": 0,
                    "extended_bounds": {"min": start_iso, "max": end_iso},
                }
            }
        },
    }

    if field == "content_time":
        body["runtime_mappings"] = CONTENT_TIME
    result = await es.search(index=ALL_INDEX, ignore_unavailable=True, body=body)
    total = _get_es_total(result)
    buckets_raw = result.get("aggregations", {}).get("timeline", {}).get("buckets", [])

    buckets: list[OverviewTimeBucketSchema] = []
    for b in buckets_raw:
        try:
            ps = _bucket_period_start(b)
        except ValueError:
            logger.warning("跳过无法解析的直方图桶: {}", b)
            continue
        buckets.append(OverviewTimeBucketSchema(period_start=ps, doc_count=int(b.get("doc_count", 0))))

    counts = [x.doc_count for x in buckets]
    first_c = counts[0] if counts else 0
    last_c = counts[-1] if counts else 0
    change_rate = _change_rate_percent(first_c, last_c, len(buckets))

    average_daily = float(total) / float(day_span) if day_span else float(total)
    average_daily_int = int(round(average_daily))
    change_rate_rounded = round(change_rate, 2) if change_rate is not None else None

    return OverviewTimeSeriesStatsSchema(
        unit=unit,
        n=n,
        start_at=start_local,
        end_at=end_local,
        total=total,
        average_daily=average_daily_int,
        change_rate_percent=change_rate_rounded,
        buckets=buckets,
    )
