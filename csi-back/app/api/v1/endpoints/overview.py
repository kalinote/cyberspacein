from loguru import logger
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.db.elasticsearch import get_es
from app.schemas.overview import (
    OverviewLatestIntelligenceSchema,
    OverviewPlatformStatusSchema,
    OverviewSummaryStatusSchema,
    OverviewTimeSeriesParamsSchema,
    OverviewTimeSeriesStatsSchema,
    OverviewTimeUnitEnum,
)
from app.schemas.response import ApiResponseSchema
from app.service.overview import (
    fetch_latest_intelligence,
    fetch_platform_status,
    fetch_summary_status,
    fetch_time_field_stats, overview_chats,
)

logger = logger.bind(name=__name__)

router = APIRouter(
    prefix="/overview",
    tags=["概览"],
)


def _time_series_params(
    n: int = Query(7, ge=1, description="近 n 天、近 n 周或近 n 月，默认 7"),
    unit: OverviewTimeUnitEnum = Query(
        OverviewTimeUnitEnum.day, description="统计单位：day / week / month，默认 day"
    ),
) -> OverviewTimeSeriesParamsSchema:
    return OverviewTimeSeriesParamsSchema(n=n, unit=unit)


@router.get(
    "/platform-status",
    response_model=OverviewPlatformStatusSchema,
    summary="平台数据量与分布",
)
async def get_platform_status(message_ids=Depends(overview_chats)):
    es = get_es()
    if not es:
        return ApiResponseSchema.error(code=250001, message="数据库连接失败")
    try:
        return await fetch_platform_status(es, message_ids)
    except Exception as e:
        logger.exception(f"平台数据统计失败: {e}")
        return ApiResponseSchema.error(code=250003, message=f"平台数据统计失败: {str(e)}")


@router.get(
    "/summary-status",
    response_model=OverviewSummaryStatusSchema,
    summary="数据总量、今日采集、今日新增与最新数据时间",
)
async def get_summary_status(message_ids=Depends(overview_chats)):
    es = get_es()
    if not es:
        return ApiResponseSchema.error(code=250001, message="数据库连接失败")
    try:
        return await fetch_summary_status(es, message_ids)
    except Exception as e:
        logger.exception(f"数据汇总统计失败: {e}")
        return ApiResponseSchema.error(code=250006, message=f"数据汇总统计失败: {str(e)}")


@router.get(
    "/latest-intelligence",
    response_model=OverviewLatestIntelligenceSchema | ApiResponseSchema[None],
    summary="按内容最后编辑时间获取最新情报",
)
async def get_latest_intelligence(
    message_ids=Depends(overview_chats),
    limit: int = Query(3, ge=1, le=12, description="返回记录数量，默认 3 条"),
):
    """获取具有最后编辑时间的最新情报列表。"""
    es = get_es()
    if not es:
        return ApiResponseSchema.error(code=250001, message="数据库连接失败")
    try:
        return await fetch_latest_intelligence(es, limit, message_ids)
    except Exception as e:
        logger.exception(f"最新情报查询失败: {e}")
        return ApiResponseSchema.error(code=250007, message="最新情报查询失败，请稍后重试")


@router.get(
    "/crawl-status",
    response_model=OverviewTimeSeriesStatsSchema,
    summary="按采集时间统计（crawled_at）",
)
async def get_crawl_status(
    params: Annotated[OverviewTimeSeriesParamsSchema, Depends(_time_series_params)],
    message_ids=Depends(overview_chats),
):
    es = get_es()
    if not es:
        return ApiResponseSchema.error(code=250001, message="数据库连接失败")
    try:
        return await fetch_time_field_stats(es, "crawled_at", params.unit, params.n, message_ids=message_ids)
    except Exception as e:
        logger.exception(f"采集数据统计失败: {e}")
        return ApiResponseSchema.error(code=250004, message=f"采集数据统计失败: {str(e)}")


@router.get(
    "/new-data-status",
    response_model=OverviewTimeSeriesStatsSchema,
    summary="数据更新统计",
)
async def get_new_data_status(
    params: Annotated[OverviewTimeSeriesParamsSchema, Depends(_time_series_params)],
    message_ids=Depends(overview_chats),
):
    es = get_es()
    if not es:
        return ApiResponseSchema.error(code=250001, message="数据库连接失败")
    try:
        return await fetch_time_field_stats(es, "last_edit_at", params.unit, params.n, message_ids=message_ids)
    except Exception as e:
        logger.exception(f"数据更新统计失败: {e}")
        return ApiResponseSchema.error(code=250005, message=f"数据更新统计失败: {str(e)}")
