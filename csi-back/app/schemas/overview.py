from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, model_validator


class OverviewTimeUnitEnum(str, Enum):
    day = "day"
    week = "week"
    month = "month"


class OverviewPlatformCountSchema(BaseModel):
    group_count: int = 0
    channel_count: int = 0
    platform: str = Field(description="平台标识")
    doc_count: int = Field(description="文档数量")


class OverviewPlatformStatusSchema(BaseModel):
    by_platform: list[OverviewPlatformCountSchema] = Field(description="按平台汇总的文档量")
    total_doc_count: int = Field(description="全部平台文档合计")


class OverviewSummaryStatusSchema(BaseModel):
    message_count: int = 0
    group_count: int = 0
    channel_count: int = 0
    total_doc_count: int = Field(description="数据总量")
    today_crawl_count: int = Field(description="今日采集量（crawled_at 落在当日的文档数）")
    today_new_count: int = Field(description="今日新增量（内容时间落在当日的文档数）")
    latest_last_edit_at: Optional[datetime] = Field(
        default=None,
        description="全部数据中内容时间的最大值；无数据时为 null",
    )


class OverviewLatestIntelligenceItemSchema(BaseModel):
    conversation_id: str | None = None
    uuid: str = Field(description="情报记录 UUID")
    entity_type: str = Field(description="实体类型")
    title: str = Field(description="标题")
    clean_content: str = Field(description="正文摘要，最多 200 字符")
    platform: str = Field(description="来源平台")
    section: str = Field(description="所属板块")
    last_edit_at: datetime = Field(description="内容时间，贴文缺少编辑时间时依次使用发布时间、采集时间")
    is_highlighted: bool = Field(description="是否为重点目标")


class OverviewLatestIntelligenceSchema(BaseModel):
    items: list[OverviewLatestIntelligenceItemSchema] = Field(description="按内容时间倒序排列的情报记录")


class OverviewTimeBucketSchema(BaseModel):
    period_start: datetime = Field(description="该统计区间起始时刻（含时区）")
    doc_count: int = Field(description="该区间内文档数")


class OverviewTimeSeriesStatsSchema(BaseModel):
    unit: OverviewTimeUnitEnum = Field(description="统计粒度：天/周/月")
    n: int = Field(description="近 n 天/周/月中的 n")
    start_at: datetime = Field(description="统计窗口起始")
    end_at: datetime = Field(description="统计窗口结束")
    total: int = Field(description="窗口内文档总数")
    average_daily: int = Field(description="日均数量（总条数 / 窗口内日历日数，四舍五入取整）")
    change_rate_percent: Optional[float] = Field(
        default=None,
        description="变化率（%），保留两位小数；(最后区间 - 第一区间) / 第一区间 × 100；首区间为 0 时无意义则为 null",
    )
    buckets: list[OverviewTimeBucketSchema] = Field(description="按粒度划分的时间序列")


class OverviewTimeSeriesParamsSchema(BaseModel):
    n: int = Field(ge=1, description="近 n 天、近 n 周或近 n 月")
    unit: OverviewTimeUnitEnum = Field(description="统计单位")

    @model_validator(mode="after")
    def validate_n_upper_bound(self) -> "OverviewTimeSeriesParamsSchema":
        caps = {
            OverviewTimeUnitEnum.day: 366,
            OverviewTimeUnitEnum.week: 52,
            OverviewTimeUnitEnum.month: 36,
        }
        cap = caps[self.unit]
        if self.n > cap:
            raise ValueError(f"当 unit={self.unit.value} 时，n 不能超过 {cap}")
        return self
