from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from app.schemas.general import PageParamsSchema, PageResponseSchema

if TYPE_CHECKING:
    from app.models.search_template import SearchTemplateModel
from app.schemas.constants import SearchModeEnum


SNAPSHOT_PATTERN = r"^(start|[A-Za-z0-9_-]{32})$"


class EntitySearchRequestSchema(PageParamsSchema):
    """
    实体搜索请求参数
    """
    keywords: str | None = Field(default=None, description="关键词搜索，可搜索title(模糊匹配)、clean_content(模糊匹配)、keywords(精确匹配)、author_name(精确匹配)")
    search_mode: SearchModeEnum = Field(default=SearchModeEnum.KEYWORD, description="搜索模式：keyword关键词、vector向量、hybrid融合")
    platform: str | None = Field(default=None, description="平台过滤，精确匹配")
    entity_type: list[str] | None = Field(default=None, description="实体类型过滤，支持 article、forum、post、message，传列表按或条件匹配")
    snapshot: str | None = Field(None, pattern=SNAPSHOT_PATTERN)
    message_records: list[Literal["conversation", "message"]] | None = Field(None, description="会话资料或消息")
    conversation_id: str | None = Field(None, pattern=r"^-[1-9][0-9]{0,18}$")
    conversation_visibility: Literal["public", "private"] | None = Field(None, description="仅筛选已核实会话的公开范围")
    message_type: str | None = Field(None, max_length=40)
    sender_id: str | None = Field(None, max_length=32)
    author: str | None = Field(default=None, description="作者名过滤，精确匹配")
    aigc: bool | None = Field(default=None, description="AIGC内容过滤")
    nsfw: bool | None = Field(default=None, description="NSFW内容过滤")
    is_highlighted: bool | None = Field(default=None, description="重点目标过滤")
    start_at: datetime | None = Field(default=None, description="编辑时间起始（含）；贴文缺失编辑时间时依次使用发布时间、采集时间")
    end_at: datetime | None = Field(default=None, description="编辑时间截止（含）；贴文缺失编辑时间时依次使用发布时间、采集时间")
    sort_by: str | None = Field(default=None, description="排序字段：crawled_at、last_edit_at、time、publish_at、priority、relevance")
    sort_order: str | None = Field(default="desc", description="排序方向，可选值：asc、desc，默认为desc")


class EntityKeywordSearchParams(PageParamsSchema):
    """Agent 实体关键词搜索参数（多关键词，仅 keyword 模式）。"""

    keywords: list[str] = Field(default_factory=list, description="关键词列表")
    keyword_match_mode: Literal["and", "or"] = Field(
        default="and",
        description="多关键词匹配：and 须全部命中，or 命中任意一个",
    )
    platform: str | None = Field(default=None, description="平台过滤，精确匹配")
    entity_type: list[str] | None = Field(default=None, description="实体类型过滤")
    author: str | None = Field(default=None, description="作者名过滤，精确匹配")
    aigc: bool | None = Field(default=None, description="AIGC内容过滤")
    nsfw: bool | None = Field(default=None, description="NSFW内容过滤")
    is_highlighted: bool | None = Field(default=None, description="重点目标过滤")
    start_at: datetime | None = Field(default=None, description="last_edit_at 起始时间（含）")
    end_at: datetime | None = Field(default=None, description="last_edit_at 截止时间（含）")
    sort_by: str | None = Field(default=None, description="排序字段")
    sort_order: str | None = Field(default="desc", description="排序方向 asc/desc")


class EntitySearchToolHitSchema(BaseModel):
    """Agent 搜索工具精简命中项（不含正文全文）。"""

    uuid: str = Field(description="实体 UUID")
    entity_type: str = Field(description="实体类型")
    title: str = Field(description="完整标题（无高亮标签）")
    snippets: list[str] = Field(default_factory=list, description="正文高亮片段列表")
    keywords_hits: int = Field(default=0, description="高亮命中次数")


class SearchResultSchema(BaseModel):
    """
    搜索结果
    """
    uuid: str = Field(description="UUID")
    entity_type: str = Field(description="实体类型")
    source_id: str = Field(description="来源ID")
    data_version: int = Field(description="数据版本")
    platform: str = Field(description="平台")
    platform_id: str | None = Field(default=None, description="平台ID")
    section: str = Field(description="板块")
    update_at: datetime = Field(description="更新时间")
    author_uuid: str | None = Field(default=None, description="作者UUID")
    author_name: str = Field(description="作者名称")
    record_type: str | None = None
    content_version: str | None = None
    conversation_id: str | None = None
    message_type: str | None = None
    sender_type: str | None = None
    member_count: int | None = None
    nsfw: bool | None = Field(description="是否为NSFW内容")
    aigc: bool | None = Field(description="是否为AI生成内容")
    keywords: list[str] = Field(description="关键词")
    title: str = Field(description="标题")
    clean_content: str | None = Field(default=None, description="正文内容")
    confidence: float = Field(default=1, description="置信度")
    is_highlighted: bool | None = Field(default=None, description="是否为重点目标")
    keywords_hits: int = Field(default=0, description="关键词命中次数")


class EntitySearchPage(PageResponseSchema[SearchResultSchema]):
    """旧请求仍只返回原分页字段，消息搜索可显式申请短期阅读快照。"""

    snapshot: str | None = Field(None, exclude_if=lambda value: value is None)


class SearchTemplateSchema(BaseModel):
    id: str = Field(description="模板ID")
    title: str = Field(description="模板标题")
    description: str = Field(description="模板描述")
    search_query: str = Field(description="检索关键词/查询")
    rules: dict[str, Any] = Field(default_factory=dict, description="检索规则")
    created_at: datetime = Field(description="创建时间")
    updated_at: datetime = Field(description="更新时间")

    @classmethod
    def from_doc(cls, doc: "SearchTemplateModel") -> "SearchTemplateSchema":
        return cls(
            id=doc.id,
            title=doc.title,
            description=doc.description,
            search_query=doc.search_query,
            rules=doc.rules,
            created_at=doc.created_at,
            updated_at=doc.updated_at,
        )


class SearchTemplateCreateRequestSchema(BaseModel):
    title: str = Field(description="模板标题", min_length=1)
    description: str = Field(description="模板描述")
    search_query: str = Field(description="检索关键词/查询", min_length=1)
    rules: dict[str, Any] = Field(default_factory=dict, description="检索规则")


class SearchTemplateUpdateRequestSchema(BaseModel):
    title: str | None = Field(default=None, description="模板标题", min_length=1)
    description: str | None = Field(default=None, description="模板描述")
    search_query: str | None = Field(default=None, description="检索关键词/查询", min_length=1)
    rules: dict[str, Any] | None = Field(default=None, description="检索规则")
