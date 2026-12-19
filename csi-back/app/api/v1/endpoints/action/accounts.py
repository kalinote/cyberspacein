"""采集账号配置、授权和平台认证接口。"""

from datetime import datetime, timezone
from uuid import uuid4

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel

from app.core.exceptions import ApiException, BadRequestException
from app.dependencies.auth import get_current_user
from app.models.action.accounts import AccountModel, CredentialsModel, EnvironmentModel, RateLimitModel
from app.models.alert.instance import AlertInstanceModel
from app.models.auth.user import UserModel
from app.models.platform.platform import PlatformModel
from app.schemas.action.accounts import (
    AccountCreateRequest, AccountListItemResponse, AccountResponse, AccountUpdateRequest,
    AuthenticationResult, GrantUpdate, LoginChallenge, LoginStart, LoginVerify,
)
from app.schemas.general import PageParamsSchema, PageResponseSchema
from app.schemas.response import ApiResponseSchema
from app.schemas.action.credential_set import CredentialChange, CredentialSummary
from app.service.action.account import credentials, service, session
from app.service.action.account.alerts import SOURCE
from app.service.action.account.providers import providers
from app.service.action.account.repository import load_account, update_account
from app.service.action.account.scheduler import READ_REQUESTS, AccountBatch, verify_available
from app.service.auth.service import has_backend_permissions
from app.utils import status_codes
from app.utils.id_lib import generate_id

router = APIRouter(prefix="/accounts", tags=["账号管理"])


class RecoveryRequest(BaseModel):
    revision: int
    verified: bool


class ReleaseRequest(BaseModel):
    revision: int
    connection_closed: bool


@router.post("", response_model=ApiResponseSchema[AccountResponse], summary="创建账号")
async def create_account(data: AccountCreateRequest, current_user: UserModel = Depends(get_current_user)):
    """创建空闲账号，客户端提交的运行字段不能生效。"""
    await service.validate_platform(data.platform_id)
    fields = service.configuration(data)
    account = AccountModel(
        id=generate_id(uuid4().hex), platform_id=data.platform_id, owner_id=current_user.id,
        account_name=fields["account_name"],
        credentials=CredentialsModel(**(data.credentials.model_dump() if data.credentials else {})),
        rate_limit=RateLimitModel(**(data.rate_limit.model_dump() if data.rate_limit else {})),
        environment=EnvironmentModel(**(data.environment.model_dump() if data.environment else {})),
    )
    await account.insert()
    try:
        await service.validate_platform(data.platform_id)
    except ApiException:
        await account.delete()
        raise
    return ApiResponseSchema.success(data=await service.account_response(account, current_user))


@router.get("/providers", summary="查询支持交互登录的平台")
async def account_providers():
    """仅返回已接入的平台标识和允许的操作。"""
    return ApiResponseSchema.success(data=[
        {"platform_id": key, "operations": provider.operations, "site": provider.site}
        for key, provider in providers.items()
    ])


@router.get("/list", response_model=PageResponseSchema[AccountListItemResponse], summary="获取账号列表")
async def get_account_list(
    params: PageParamsSchema = Depends(),
    platform_id: str | None = Query(default=None, description="按平台ID筛选"),
    current_user: UserModel = Depends(get_current_user),
):
    """按页聚合活动告警，不将权限不足伪装成零条。"""
    filters = {"is_deleted": False}
    if platform_id:
        filters["platform_id"] = platform_id
    query = AccountModel.find(filters)
    total = await query.count()
    items = await query.skip((params.page - 1) * params.page_size).limit(params.page_size).to_list()
    counts = None
    if items and await has_backend_permissions(current_user, [
        "operation:alert:instance:read", "operation:action:account-detail:read",
    ]):
        rows = AlertInstanceModel.get_motor_collection().aggregate([
            {"$match": {"source_key": SOURCE, "resource_id": {"$in": [i.id for i in items]},
                        "status": {"$in": ["firing", "acknowledged"]}}},
            {"$group": {"_id": "$resource_id", "total": {"$sum": 1}}},
        ])
        counts = {row["_id"]: row["total"] async for row in rows}
    results = [
        AccountListItemResponse.from_doc(
            doc, supported=doc.platform_id in providers,
            holder=doc.owner_id == current_user.id or (current_user.is_system and not doc.owner_id),
            alerts=counts.get(doc.id, 0) if counts is not None else None,
        ) for doc in items
    ]
    return PageResponseSchema.create(results, total, params.page, params.page_size)


@router.get("/available", summary="按执行权限查询可选账号及已授权范围")
async def available_accounts(site: str, current_user: UserModel = Depends(get_current_user)):
    """只向行动配置页提供当前用户可用的账号和目标。"""
    platforms = [key for key, provider in providers.items() if provider.site == site]
    direct = await PlatformModel.find({"spider_name": site, "is_deleted": {"$ne": True}}).to_list()
    platforms.extend(item.id for item in direct if item.id not in providers)
    if not platforms:
        return ApiResponseSchema.success(data=[])
    accounts = AccountModel.find({
        "is_deleted": False, "enabled": {"$ne": False}, "platform_id": {"$in": platforms},
        "grants.user_id": current_user.id, "scheduler.is_busy": {"$ne": True},
    })
    results = []
    async for doc in accounts:
        provider = providers.get(doc.platform_id)
        try:
            if provider:
                verify_available(doc, datetime.now(timezone.utc), purpose="collect", requests=READ_REQUESTS)
                await credentials.resolve(doc, provider)
            else:
                if await service.feedback_site(doc) != site or doc.status != "ACTIVE":
                    continue
                verify_available(doc, datetime.now(timezone.utc), purpose="feedback")
        except ApiException:
            continue
        allowed = set(provider.operations) if provider else {service.REPORT_ONLY}
        if not provider and any(g.user_id == current_user.id and g.operation == service.USE_CREDENTIALS for g in doc.grants):
            try:
                await credentials.collector_credentials(doc, site)
            except ApiException:
                pass
            else:
                allowed.add(service.USE_CREDENTIALS)
        scopes = [{"target": g.target, "operation": g.operation} for g in doc.grants
                  if g.user_id == current_user.id and g.operation in allowed and (provider or g.target == site)]
        if scopes:
            results.append({"id": doc.id, "account_name": doc.account_name, "scopes": scopes})
    return ApiResponseSchema.success(data=results)


@router.get("/detail/{account_id}", response_model=ApiResponseSchema[AccountResponse], summary="获取账号详情")
async def get_account_detail(account_id: str, response: Response, current_user: UserModel = Depends(get_current_user)):
    """读取账号信息，不返回原始会话。"""
    response.headers["Cache-Control"] = "no-store"
    return ApiResponseSchema.success(data=await service.account_response(await load_account(account_id), current_user))


@router.get("/{account_id}/credentials", response_model=ApiResponseSchema[CredentialSummary], summary="检查账号专属凭据")
async def account_credentials(account_id: str, response: Response, current_user: UserModel = Depends(get_current_user)):
    """仅持有人可检查专属凭据状态。"""
    response.headers["Cache-Control"] = "no-store"
    owner = await service.held_account(account_id, current_user)
    return ApiResponseSchema.success(data=credentials.summary(owner, await service.feedback_site(owner)))


@router.patch("/{account_id}/credentials", response_model=ApiResponseSchema[CredentialSummary], summary="管理账号专属凭据")
async def update_account_credentials(
    account_id: str, data: CredentialChange, response: Response, current_user: UserModel = Depends(get_current_user),
):
    """独立管理账号私有字段，不能修改已核验身份或平台登录会话。"""
    response.headers["Cache-Control"] = "no-store"
    owner = await service.held_account(account_id, current_user)
    return ApiResponseSchema.success(data=await credentials.change(
        owner, data, current_user.id, site=await service.feedback_site(owner),
    ))


@router.patch("/{account_id}", response_model=ApiResponseSchema[AccountResponse], summary="更新账号")
async def update_configuration(
    account_id: str, data: AccountUpdateRequest, current_user: UserModel = Depends(get_current_user),
):
    """按字段修改配置，保留运行状态。"""
    doc = await service.save_configuration(await load_account(account_id), data)
    return ApiResponseSchema.success(data=await service.account_response(doc, current_user))


@router.get("/{account_id}/impact", summary="查询采集账号的引用数量")
async def get_impact(account_id: str):
    """在停用、注销或删除前检查受影响的任务。"""
    await load_account(account_id)
    return ApiResponseSchema.success(data=await service.account_impact(account_id))


@router.delete("/{account_id}", response_model=ApiResponseSchema[None], summary="删除账号(软删除)")
async def delete_account(account_id: str):
    """检查引用与远端会话后删除。"""
    await service.delete_account(await load_account(account_id))
    return ApiResponseSchema.success()


@router.post("/{account_id}/enable", summary="启用采集账号")
async def enable_account(account_id: str):
    """启用后仍保留授权、会话和配额检查。"""
    account = await load_account(account_id)
    if account.logout_unconfirmed or account.logout_started_at:
        raise ApiException(status_codes.ACCOUNT_DISABLED, "请先核验远端注销结果")
    if not account.enabled:
        await update_account(account, {"enabled": True}, invalidate=True)
    return ApiResponseSchema.success()


@router.post("/{account_id}/disable", summary="停用采集账号")
async def disable_account(account_id: str):
    """使进行中的登录挑战和旧授权版本失效。"""
    account = await load_account(account_id)
    if account.enabled:
        await update_account(account, {"enabled": False}, invalidate=True)
    return ApiResponseSchema.success()


@router.post("/{account_id}/release", summary="核验连接退出后回收超时占用")
async def release_account(account_id: str, data: ReleaseRequest):
    """只允许回收已核验退出的旧占用。"""
    if not data.connection_closed:
        raise BadRequestException("请先确认原连接已退出")
    await service.release_stale(await load_account(account_id), data.revision)
    return ApiResponseSchema.success()


@router.get("/{account_id}/grants", summary="查看采集授权")
async def get_grants(account_id: str):
    """授权人员可查看该账号的完整目标范围。"""
    account = await load_account(account_id)
    return ApiResponseSchema.success(data=GrantUpdate(auth_version=account.auth_version, grants=account.grants))


@router.put("/{account_id}/grants", summary="更新采集授权")
async def set_grants(account_id: str, data: GrantUpdate):
    """按授权版本替换明确授权的范围。"""
    await service.change_grants(await load_account(account_id), data)
    return ApiResponseSchema.success()


@router.post("/{account_id}/auth/start", response_model=ApiResponseSchema[AuthenticationResult], summary="发起平台认证")
async def start_auth(account_id: str, data: LoginStart, response: Response, current_user: UserModel = Depends(get_current_user)):
    """复核持有人身份后发起认证。"""
    response.headers["Cache-Control"] = "no-store"
    account = await service.held_account(account_id, current_user)
    return ApiResponseSchema.success(data=await session.start_login(account, current_user, data))


@router.post("/{account_id}/auth/verify", response_model=ApiResponseSchema[AuthenticationResult], summary="验证登录步骤")
async def verify_auth(account_id: str, data: LoginVerify, response: Response, current_user: UserModel = Depends(get_current_user)):
    """按平台要求继续验证，只返回下一步。"""
    response.headers["Cache-Control"] = "no-store"
    account = await service.held_account(account_id, current_user)
    return ApiResponseSchema.success(data=await session.verify_login(account, current_user, data))


@router.post("/{account_id}/auth/cancel", summary="取消平台认证")
async def cancel_auth(
    account_id: str, data: LoginChallenge, response: Response, current_user: UserModel = Depends(get_current_user),
):
    """只撤销此次登录，迟到的取消请求不能影响新的挑战。"""
    response.headers["Cache-Control"] = "no-store"
    account = await service.held_account(account_id, current_user)
    await session.cancel_login(account, current_user, data)
    return ApiResponseSchema.success()


@router.post("/{account_id}/auth/check", summary="检查登录状态")
async def check_auth(account_id: str, current_user: UserModel = Depends(get_current_user)):
    """在独占连接中核验稳定身份。"""
    account = await service.held_account(account_id, current_user)
    if account.scheduler.is_busy:
        return ApiResponseSchema.success(data={"is_busy": True, "last_checked_at": account.last_checked_at})
    async with AccountBatch(account, current_user.id, "check") as batch:
        await session.restore_session(batch)
        return ApiResponseSchema.success(data={"is_busy": False, "last_checked_at": batch.account.last_checked_at})


@router.post("/{account_id}/auth/logout", summary="注销平台会话")
async def logout(account_id: str, current_user: UserModel = Depends(get_current_user)):
    """注销期间先阻断本地访问。"""
    account = await service.held_account(account_id, current_user)
    return ApiResponseSchema.success(data=await session.logout(account, current_user))


@router.post("/{account_id}/auth/confirm-recovery", summary="持有人核实直接采集账号已恢复")
async def confirm_recovery(account_id: str, data: RecoveryRequest, current_user: UserModel = Depends(get_current_user)):
    """持有人在平台完成核验后解除对应反馈造成的阻断，不清除其他登录异常或冷却。"""
    account = await service.held_account(account_id, current_user)
    if not data.verified or account.revision != data.revision or not service.can_confirm_recovery(account):
        raise ApiException(status_codes.CONFLICT_STATE, "当前状态不支持人工恢复或已变化")
    await update_account(account, {
        "status": "ACTIVE", "status_reason": None,
        "meta.last_account_report.confirmed_by": current_user.id,
        "meta.last_account_report.confirmed_at": datetime.now(timezone.utc),
    }, invalidate=True)
    return ApiResponseSchema.success()


@router.post("/{account_id}/auth/confirm-logout", summary="人工确认远端注销")
async def confirm_logout(account_id: str, current_user: UserModel = Depends(get_current_user)):
    """处理远端结果未知的注销，保留人工确认依据。"""
    account = await service.held_account(account_id, current_user)
    if not account.logout_unconfirmed or account.scheduler.is_busy:
        raise ApiException(status_codes.CONFLICT_STATE, "账号没有可核验的注销记录")
    await update_account(account, {
        "logout_unconfirmed": False, "meta.logout_confirmed_by": current_user.id,
        "meta.logout_confirmed_at": datetime.now(timezone.utc),
    }, invalidate=True)
    return ApiResponseSchema.success()
