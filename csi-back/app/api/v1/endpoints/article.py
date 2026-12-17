from loguru import logger
from app.service.safe_content import SafeContentEdit, read_safe_content, save_safe_content
from fastapi import Request, APIRouter
from elasticsearch.exceptions import NotFoundError

from app.core.safe_mode import BLOCKED_MESSAGE, content_blocked
from app.db.elasticsearch import get_es
from app.schemas.article import ArticleSchema
from app.schemas.response import ApiResponseSchema
from app.models.platform.platform import PlatformModel
from app.utils.date_time import parse_datetime
from app.utils.entity_entities import parse_entities

logger = logger.bind(name=__name__)


router = APIRouter(
    prefix="/article",
    tags=["article"],
)

@router.put("/{uuid}/safe-content", response_model=ApiResponseSchema[dict], summary="保存安全内容修订")
async def update_safe_content(uuid: str, data: SafeContentEdit, request: Request):
    """在当前内容类型下保存安全内容。"""
    return await save_safe_content("article", uuid, data, request)


@router.get("/detail/{uuid}", response_model=ApiResponseSchema[ArticleSchema], summary="获取文章详情")
async def get_article_detail(uuid: str):
    es = get_es()
    if not es:
        return ApiResponseSchema.error(code=250001, message="Elasticsearch连接未初始化")
    
    try:
        result = await es.get(index="article", id=uuid)
        source_data = result.get("_source", {})
        if content_blocked(source_data):
            return ApiResponseSchema.error(code=240451, message=BLOCKED_MESSAGE)
        
        platform = source_data.get("platform")
        platform_uuid = None
        if platform:
            try:
                platform_obj = await PlatformModel.find_one({"name": platform})
                if platform_obj:
                    platform_uuid = platform_obj.id
            except Exception as e:
                logger.warning(f"查询平台UUID失败: {e}, platform_name: {platform}")
        
        article_data = ArticleSchema(
            uuid=source_data.get("uuid", uuid),
            source_id=source_data.get("source_id"),
            data_version=source_data.get("data_version"),
            entity_type=source_data.get("entity_type"),
            url=source_data.get("url"),
            tags=source_data.get("tags"),
            platform=source_data.get("platform"),
            platform_uuid=platform_uuid,
            section=source_data.get("section"),
            spider_name=source_data.get("spider_name"),
            update_at=parse_datetime(source_data.get("update_at")),
            crawled_at=parse_datetime(source_data.get("crawled_at")),
            publish_at=parse_datetime(source_data.get("publish_at")),
            last_edit_at=parse_datetime(source_data.get("last_edit_at")),
            language=source_data.get("language"),
            author_id=source_data.get("author_id"),
            author_name=source_data.get("author_name"),
            nsfw=source_data.get("nsfw"),
            aigc=source_data.get("aigc"),
            translate_content=source_data.get("translate_content"),
            keywords=source_data.get("keywords"),
            emotion=source_data.get("emotion"),
            political_bias=source_data.get("political_bias"),
            confidence=source_data.get("confidence"),
            subjective_rating=source_data.get("subjective_rating"),
            title=source_data.get("title"),
            clean_content=source_data.get("clean_content"),
            raw_content=source_data.get("raw_content"),
            **await read_safe_content("article", uuid, source_data),
            cover_image=source_data.get("cover_image"),
            likes=source_data.get("likes"),
            is_highlighted=source_data.get("is_highlighted", False),
            highlighted_at=parse_datetime(source_data.get("highlighted_at")),
            highlight_reason=source_data.get("highlight_reason"),
            entities=parse_entities(source_data.get("entities")),
            snapshot=source_data.get("snapshot"),
            screenshot=source_data.get("screenshot"),
        )
        
        return ApiResponseSchema.success(data=article_data)
    
    except NotFoundError:
        return ApiResponseSchema.error(code=240415, message=f"文章不存在，UUID: {uuid}")
    except Exception as e:
        return ApiResponseSchema.error(code=250002, message=f"查询文章详情失败: {str(e)}")
