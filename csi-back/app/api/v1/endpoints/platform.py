from datetime import datetime
from loguru import logger
import re
from fastapi import APIRouter, Depends, Query, Response
from app.dependencies.auth import get_current_user
from app.models.auth.user import UserModel
from app.schemas.action.credential_set import CredentialChange, CredentialSummary
from app.service.action.account import credentials
from app.service.files.recovery import after_save, before_save
from typing import Annotated, List, Optional

from app.core.safe_mode import BLOCKED_MESSAGE, platform_filter, safe_mode
from app.db.elasticsearch import get_es
from app.schemas.overview import (
    OverviewTimeSeriesParamsSchema,
    OverviewTimeSeriesStatsSchema,
    OverviewTimeUnitEnum,
)
from app.schemas.platform import PlatformBaseInfoSchema, PlatformCreateRequestSchema, PlatformFilterItemSchema
from app.schemas.general import PageParamsSchema, PageResponseSchema
from app.schemas.response import ApiResponseSchema
from app.models.platform.platform import PlatformModel
from app.models.action.accounts import AccountModel
from app.utils.id_lib import generate_id
from app.utils.async_fetch import async_download_file
from app.utils.file_security import validate_image_file, get_file_extension_from_mime, calculate_file_hash
from app.utils.cos import upload_bytes_with_public_url, file_exists
from app.service.overview import fetch_time_field_stats, message_counts, overview_chats

logger = logger.bind(name=__name__)

router = APIRouter(
    prefix="/platform",
    tags=["平台管理"],
)


def _time_series_params(
    n: int = Query(7, ge=1, description="近 n 天、近 n 周或近 n 月，默认 7"),
    unit: OverviewTimeUnitEnum = Query(
        OverviewTimeUnitEnum.day, description="统计单位：day / week / month，默认 day"
    ),
) -> OverviewTimeSeriesParamsSchema:
    return OverviewTimeSeriesParamsSchema(n=n, unit=unit)

@router.post("", response_model=ApiResponseSchema[PlatformBaseInfoSchema], summary="创建平台")
async def create_platform(data: PlatformCreateRequestSchema):
    platform_id = generate_id(data.name + data.url)
    
    existing_platform = await PlatformModel.find_one({"_id": platform_id})
    if existing_platform:
        return ApiResponseSchema.error(code=240901, message=f"平台已存在，名称: {data.name} 或 URL: {data.url}")
    
    existing_by_name = await PlatformModel.find_one({"name": data.name})
    if existing_by_name:
        return ApiResponseSchema.error(code=240902, message=f"平台名称已存在: {data.name}")
    
    existing_by_url = await PlatformModel.find_one({"url": data.url})
    if existing_by_url:
        return ApiResponseSchema.error(code=240903, message=f"平台URL已存在: {data.url}")
    
    processed_logo = ""
    file_job = None
    if (data.logo or "").strip():
        try:
            logger.info("开始下载平台标志图")
            headers = {
                "accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
                "accept-language": "zh-CN,zh;q=0.9,en;q=0.8",
                "priority": "u=2, i",
                "sec-ch-ua": "\"Google Chrome\";v=\"143\", \"Chromium\";v=\"143\", \"Not A(Brand\";v=\"24\"",
                "sec-ch-ua-mobile": "?0",
                "sec-ch-ua-platform": "\"Windows\"",
                "sec-fetch-dest": "image",
                "sec-fetch-mode": "no-cors",
                "sec-fetch-site": "same-origin",
                "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
            }
            headers["referer"] = data.url
            
            logo_data = await async_download_file(data.logo, headers=headers)
            
            is_valid, message, mime_type = validate_image_file(logo_data, data.logo)
            if is_valid and mime_type:
                # logger.info(f"Logo安全检查通过: {message}")
                
                file_hash = calculate_file_hash(logo_data, algorithm='sha256')
                file_ext = get_file_extension_from_mime(mime_type)
                object_key = f"logo/{file_hash}{file_ext}"
                
                file_job = await before_save("platform", platform_id, object_key)
                if await file_exists(object_key):
                    logger.info(f"Logo文件已存在于COS中，直接使用: {object_key}")
                    processed_logo = object_key
                else:
                    cos_url = await upload_bytes_with_public_url(
                        logo_data,
                        object_key,
                        content_type=mime_type
                    )
                    processed_logo = cos_url
                    logger.info("平台标志图上传成功")
            else:
                logger.warning(f"Logo安全检查失败: {message}，将使用空logo")
        except Exception as e:
            logger.error("平台标志图处理失败，使用空标志图，类别={}", type(e).__name__)
    
    platform_model = PlatformModel(
        id=platform_id,
        name=data.name,
        description=data.description,
        type=data.type,
        net_type=data.net_type,
        status=data.status,
        url=data.url,
        logo=processed_logo,
        tags=data.tags,
        category=data.category,
        sub_category=data.sub_category,
        confidence=data.confidence,
        spider_name=data.spider_name,
        sections=data.sections
    )
    
    await platform_model.insert()
    if processed_logo:
        await after_save(file_job)
    logger.info(f"成功创建平台: {platform_id} - {data.name}")
    
    return ApiResponseSchema.success(data=PlatformBaseInfoSchema.from_doc(platform_model))

@router.get("/{platform_id}/credentials", response_model=ApiResponseSchema[CredentialSummary], summary="检查平台应用凭据")
async def platform_credentials(platform_id: str, response: Response):
    """检查密钥和凭据可读性，不返回字段值。"""
    response.headers["Cache-Control"] = "no-store"
    return ApiResponseSchema.success(data=credentials.summary(await credentials.platform_for_management(platform_id)))


@router.patch("/{platform_id}/credentials", response_model=ApiResponseSchema[CredentialSummary], summary="管理平台应用凭据")
async def update_platform_credentials(
    platform_id: str, data: CredentialChange, response: Response, current_user: UserModel = Depends(get_current_user),
):
    """按版本管理平台共享凭据，不接收客户端指定的操作人。"""
    response.headers["Cache-Control"] = "no-store"
    owner = await credentials.platform_for_management(platform_id)
    return ApiResponseSchema.success(data=await credentials.change(owner, data, current_user.id))


@router.delete("/{platform_id}", response_model=ApiResponseSchema[None], summary="软删除平台")
async def delete_platform(platform_id: str):
    """隐藏未绑定采集账号的平台，保留历史资料关联。"""
    if await AccountModel.find_one({"platform_id": platform_id, "is_deleted": {"$ne": True}}):
        return ApiResponseSchema.error(code=240423, message="平台仍有关联采集账号，请先移除账号")
    result = await PlatformModel.get_motor_collection().update_one(
        {"_id": platform_id, "is_deleted": {"$ne": True}, "credential_set.ciphertext": None},
        {"$set": {"is_deleted": True, "updated_at": datetime.now()}},
    )
    if not result.matched_count:
        if await PlatformModel.find_one({"_id": platform_id, "is_deleted": {"$ne": True}, "credential_set.ciphertext": {"$ne": None}}):
            return ApiResponseSchema.error(code=240423, message="请先清空平台应用凭据")
        return ApiResponseSchema.error(code=240407, message="平台不存在或已删除")
    if await AccountModel.find_one({"platform_id": platform_id, "is_deleted": {"$ne": True}}):
        await PlatformModel.get_motor_collection().update_one(
            {"_id": platform_id}, {"$set": {"is_deleted": False}}
        )
        return ApiResponseSchema.error(code=240423, message="平台刚刚绑定了采集账号，已取消删除")
    return ApiResponseSchema.success(message="平台已删除")


@router.get("/list", response_model=PageResponseSchema[PlatformBaseInfoSchema], summary="获取平台列表")
async def get_platform_list(
    params: PageParamsSchema = Depends(),
    type: Optional[str] = Query(None, description="平台类型筛选"),
    status: Optional[str] = Query(None, description="平台状态筛选"),
    category: Optional[str] = Query(None, description="平台分类筛选"),
    search: Optional[str] = Query(None, description="搜索关键词，用于模糊搜索平台名称和描述")
):
    skip = (params.page - 1) * params.page_size
    
    query_filters = {"is_deleted": {"$ne": True}, **platform_filter()}
    if type:
        query_filters["type"] = type
    if status:
        query_filters["status"] = status
    if category:
        query_filters["category"] = category
    
    if search:
        search_pattern = re.compile(re.escape(search), re.IGNORECASE)
        query_filters["$or"] = [
            {"name": {"$regex": search_pattern}},
            {"description": {"$regex": search_pattern}}
        ]
    
    query = PlatformModel.find(query_filters)
    
    total = await query.count()
    platforms = await query.skip(skip).limit(params.page_size).to_list()
    
    results = [PlatformBaseInfoSchema.from_doc(p) for p in platforms]
    return PageResponseSchema.create(results, total, params.page, params.page_size)

@router.get("/detail/{platform_id}", response_model=ApiResponseSchema[PlatformBaseInfoSchema], summary="获取平台详情")
async def get_platform_detail(platform_id: str, message_ids=Depends(overview_chats)):
    platform = await PlatformModel.find_one({"_id": platform_id})
    if not platform:
        return ApiResponseSchema.error(code=240407, message=f"平台不存在，ID: {platform_id}")
    if safe_mode.get() and any(tag.strip().upper() == "NSFW" for tag in platform.tags):
        return ApiResponseSchema.error(code=240451, message=BLOCKED_MESSAGE)
    
    data = PlatformBaseInfoSchema.from_doc(platform)
    if platform.type == "message" and platform.name == "Telegram":
        data.message_stats = await message_counts(get_es(), message_ids)
    return ApiResponseSchema.success(data=data)


@router.get(
    "/{platform_id}/new-data-status",
    response_model=OverviewTimeSeriesStatsSchema,
    summary="数据更新统计",
)
async def get_platform_new_data_status(
    platform_id: str,
    params: Annotated[OverviewTimeSeriesParamsSchema, Depends(_time_series_params)],
    message_ids=Depends(overview_chats),
):
    platform = await PlatformModel.find_one({"_id": platform_id})
    if not platform:
        return ApiResponseSchema.error(code=240407, message=f"平台不存在，ID: {platform_id}")
    es = get_es()
    if not es:
        return ApiResponseSchema.error(code=250001, message="数据库连接失败")
    try:
        return await fetch_time_field_stats(
            es,
            "last_edit_at",
            params.unit,
            params.n,
            platform_keyword=platform.name, message_ids=message_ids,
        )
    except Exception as e:
        logger.exception(f"数据更新统计失败: {e}")
        return ApiResponseSchema.error(code=250005, message=f"数据更新统计失败: {str(e)}")


@router.get("/filter/platforms", response_model=ApiResponseSchema[List[PlatformFilterItemSchema]], summary="平台过滤器列表")
async def get_platform_filter_list():
    platforms = await PlatformModel.find({"is_deleted": {"$ne": True}, **platform_filter()}).to_list()
    results = [PlatformFilterItemSchema.from_doc(p) for p in platforms]
    return ApiResponseSchema.success(data=results)


@router.get("/filter/sub_category", response_model=ApiResponseSchema[List[str]], summary="子分类过滤器列表")
async def get_platform_sub_category_filter():
    values = await PlatformModel.distinct("sub_category", filter={"is_deleted": {"$ne": True}, **platform_filter()})
    result = sorted({v for v in values if v})
    return ApiResponseSchema.success(data=result)
