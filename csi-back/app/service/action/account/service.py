"""采集账号管理和授权。"""

import re
from datetime import datetime, timedelta, timezone

from app.core.exceptions import ApiException, BadRequestException, ForbiddenException
from app.models.action.accounts import AccountModel, CredentialsModel, EnvironmentModel, RateLimitModel
from app.models.action.action import ActionInstanceModel
from app.models.action.blueprint import ActionBlueprintModel
from app.models.alert.instance import AlertInstanceModel
from app.models.auth.user import UserModel
from app.models.platform.platform import PlatformModel
from app.schemas.action.accounts import AccountCreateRequest, AccountResponse, AccountUpdateRequest, GrantUpdate, utc
from app.service.action.account.alerts import SOURCE
from app.service.action.account.credentials import collector_credentials
from app.service.action.account.providers import providers, validate_extra_fields
from app.service.action.account.repository import load_account, update_account
from app.service.action.account.scheduler import RELEASE_FIELDS
from app.service.auth.service import has_backend_permissions
from app.utils import status_codes

REPORT_ONLY = "report_status"
USE_CREDENTIALS = "use_credentials"


async def feedback_site(account: AccountModel) -> str | None:
    """直接访问站点的旧平台按爬虫名称精确绑定，不能借此绕过交互认证。"""
    if account.platform_id in providers or account.identity_id or (
        account.auth_session and account.auth_session.session_ciphertext
    ):
        return None
    platform = await PlatformModel.find_one({"_id": account.platform_id, "is_deleted": {"$ne": True}})
    if platform and re.fullmatch(r"[A-Za-z0-9_-]{1,90}", platform.spider_name or ""):
        return platform.spider_name
    return None


async def validate_platform(platform_id: str) -> None:
    """保留删除平台与新增、换绑账号之间的引用检查。"""
    if not await PlatformModel.find_one({"_id": platform_id, "is_deleted": {"$ne": True}}):
        raise ApiException(status_codes.NOT_FOUND_PLATFORM, "平台不存在或已删除")


async def held_account(account_id: str, user: UserModel) -> AccountModel:
    """限制交互认证的操作者，旧账号仅允许系统账号首次认领。"""
    account = await load_account(account_id)
    if account.owner_id != user.id and not (account.owner_id is None and user.is_system):
        raise ForbiddenException("只有账号持有人可以执行认证操作")
    return account


async def account_response(account: AccountModel, user: UserModel) -> AccountResponse:
    """按适配能力和原有权限返回详情。"""
    provider = providers.get(account.platform_id)
    site = await feedback_site(account)
    operations = list(provider.operations) if provider else [REPORT_ONLY, USE_CREDENTIALS] if site else []
    response = AccountResponse.from_doc(
        account,
        include_secrets=await has_backend_permissions(user, ["operation:action:account-secret:read"]),
        supported=provider is not None, holder=user.id == account.owner_id or (user.is_system and not account.owner_id),
        operations=operations,
    )
    response.feedback_site = site
    response.has_grants = bool(account.grants)
    response.can_confirm_recovery = bool(
        response.can_logout and can_confirm_recovery(account)
    )
    return response


def can_confirm_recovery(account: AccountModel) -> bool:
    """仅允许复核 SDK 导致的直接采集异常，禁止借此恢复托管登录。"""
    report = account.meta.get("last_account_report") or {}
    return bool(
        report.get("invalidated") and report.get("direct") and not report.get("confirmed_at")
        and account.status in {"EXPIRED", "RISK", "CAPTCHA", "BANNED"}
        and not account.identity_id and account.platform_id not in providers
        and not (account.auth_session and account.auth_session.session_ciphertext)
        and not account.logout_unconfirmed and not account.logout_started_at
        and not account.session_integrity_error and not account.scheduler.is_busy
    )


def configuration(data: AccountCreateRequest | AccountUpdateRequest, account: AccountModel | None = None) -> dict:
    """生成配置白名单，禁止旧表单覆盖活跃的计数器或租约。

    Args:
        data: 新增或编辑表单。
        account: 编辑时使用本次读取的版本判断绑定和环境变化。
    """
    fields = {}
    platform = data.platform_id or (account.platform_id if account else None)
    if data.account_name is not None:
        name = data.account_name.strip()
        if not name:
            raise BadRequestException("账号别名不能为空")
        fields["account_name"] = name
    if data.platform_id is not None:
        fields["platform_id"] = platform
    if account and platform != account.platform_id:
        if account.credential_set.ciphertext:
            raise ApiException(status_codes.CONFLICT_STATE, "请先清空账号专属凭据再换平台")
        if (account.identity_id or account.auth_session or account.grants or account.scheduler.is_busy
                or account.logout_unconfirmed or account.logout_started_at
                or (account.challenge_expires_at and utc(account.challenge_expires_at) > datetime.now(timezone.utc))):
            raise ApiException(status_codes.CONFLICT_STATE, "账号已绑定、已授权或正在使用，不能换平台")
        if platform in providers:
            fields["credentials"] = CredentialsModel().model_dump()

    try:
        if data.credentials:
            validate_extra_fields(data.credentials.extra_fields)
        if data.environment:
            validate_extra_fields(data.environment.fingerprint)
    except (ValueError, RecursionError):
        raise BadRequestException("扩展字段不能保存账号会话、密钥或验证码") from None

    if data.credentials:
        credentials = data.credentials.model_dump(exclude_unset=True)
        if (platform in providers or (account and account.identity_id)) and any(credentials.values()):
            raise BadRequestException("该平台请使用登录入口，禁止在通用表单提交认证材料")
        if platform not in providers:
            for key, value in credentials.items():
                if key in {"password", "two_fa_secret", "extra_fields"} and not value:
                    continue
                fields[f"credentials.{key}"] = value

    if data.rate_limit:
        config = data.rate_limit.model_dump(exclude_unset=True)
        limit = account.rate_limit if account else RateLimitModel()
        if ({"strategy", "max_requests"} & config.keys()
                and config.get("strategy", limit.strategy) != "none"
                and config.get("max_requests", limit.max_requests) <= 0):
            raise BadRequestException("启用限流时最大请求数必须大于零")
        fields.update({f"rate_limit.{key}": value for key, value in config.items()})

    if data.environment:
        env = account.environment if account else EnvironmentModel()
        for key, value in data.environment.model_dump(exclude_unset=True).items():
            if value == getattr(env, key):
                continue
            if account and account.scheduler.is_busy:
                raise ApiException(status_codes.ACCOUNT_BUSY, "账号使用中，不能调整运行环境")
            if platform in providers and key != "proxy":
                raise BadRequestException("交互认证平台只允许指定受管代理")
            if key == "proxy" and value and not re.fullmatch(r"[\w.-]{1,128}", value):
                raise BadRequestException("只能使用受管代理 ID")
            fields[f"environment.{key}"] = value
    return fields


async def save_configuration(account: AccountModel, data: AccountUpdateRequest) -> AccountModel:
    """仅更新显式提交的配置，环境变化后要求重新检查。"""
    changes = configuration(data, account)
    changed_platform = data.platform_id is not None and data.platform_id != account.platform_id
    if changed_platform:
        await validate_platform(data.platform_id)
    environment_changed = any(key.startswith("environment.") for key in changes)
    if environment_changed and account.identity_id:
        changes["last_checked_at"] = None
    credentials_changed = any(
        key.startswith("credentials.") and value != getattr(account.credentials, key.split(".", 1)[1])
        for key, value in changes.items()
    )
    invalidate = environment_changed or changed_platform or (credentials_changed and bool(account.grants))
    updated = await update_account(account, changes, invalidate=invalidate)
    if changed_platform:
        try:
            await validate_platform(updated.platform_id)
        except ApiException:
            await update_account(updated, {"platform_id": account.platform_id}, invalidate=True)
            raise
    return updated


async def granted_scopes(account: AccountModel, user: UserModel) -> list[dict]:
    """根据当前身份、状态和后端授权返回允许执行的精确范围。"""
    if not await has_backend_permissions(user, ["operation:action:account-use:execute"]):
        raise ForbiddenException("没有采集账号使用权限")
    return [
        {"target": item.target, "operation": item.operation}
        for item in account.grants if item.user_id == user.id
    ]


async def change_grants(account: AccountModel, data: GrantUpdate) -> AccountModel:
    """核对授权对象与允许的操作，单独更新授权版本。"""
    if data.auth_version != account.auth_version:
        raise ApiException(status_codes.CONFLICT_STATE, "授权已经变化，请刷新")
    if data.grants:
        provider = providers.get(account.platform_id)
        if provider:
            if not account.identity_id or any(item.operation not in provider.operations for item in data.grants):
                raise BadRequestException("请先完成账号绑定并选择平台支持的操作")
        else:
            site = await feedback_site(account)
            if not site or any(item.operation not in {REPORT_ONLY, USE_CREDENTIALS} or item.target != site for item in data.grants):
                raise BadRequestException("仅可授权所属站点使用凭据或反馈状态")
            if any(item.operation == USE_CREDENTIALS and item not in account.grants for item in data.grants):
                await collector_credentials(account, site)
        subjects = {item.user_id for item in data.grants}
        count = await UserModel.find({"_id": {"$in": list(subjects)}, "enabled": True, "is_deleted": False}).count()
        if count != len(subjects):
            raise BadRequestException("授权用户不存在或已停用")
    if data.grants == account.grants:
        return account
    targets = {item.target for item in data.grants}
    return await update_account(account, {
        "grants": [item.model_dump() for item in data.grants],
        "verified_targets": [target for target in account.verified_targets if target in targets],
        "lost_targets": [target for target in account.lost_targets if target in targets],
    }, invalidate=True)


async def account_impact(account_id: str) -> dict[str, int]:
    """只返回引用数量，不披露其他用户的行动或蓝图内容。"""
    active = await ActionInstanceModel.find({
        "is_deleted": False, "status": {"$in": ["unready", "ready", "running", "paused"]},
        "execution_plan_snapshot.nodes.instance_config.account_id": account_id,
    }).count()
    blueprints = await ActionBlueprintModel.find({
        "is_deleted": False, "graph.nodes.data.instance_config.account_id": account_id,
    }).count()
    return {"active_actions": active, "blueprints": blueprints}


async def delete_account(account: AccountModel) -> None:
    """检查引用及注销状态后再软删除，禁止删除时静默弃置远端登录。"""
    if (account.scheduler.is_busy or account.logout_unconfirmed or account.logout_started_at
            or (account.challenge_expires_at and utc(account.challenge_expires_at) > datetime.now(timezone.utc))):
        raise ApiException(status_codes.CONFLICT_STATE, "请先处理账号占用或注销结果")
    if account.auth_session and account.auth_session.session_ciphertext:
        raise ApiException(status_codes.CONFLICT_STATE, "请先注销平台会话")
    if (await account_impact(account.id))["active_actions"]:
        raise ApiException(status_codes.CONFLICT_STATE, "仍有未结束的行动使用此账号，请先停止相关行动")
    if account.alert_pending or await AlertInstanceModel.find_one({
        "source_key": SOURCE, "resource_id": account.id, "status": {"$in": ["firing", "acknowledged"]},
    }):
        raise ApiException(status_codes.CONFLICT_STATE, "请先处理未完成的账号告警")
    await update_account(account, {
        "enabled": False, "is_deleted": True, "grants": [], "auth_session": None,
        "credentials": CredentialsModel().model_dump(), "credential_set": {},
    }, invalidate=True)


async def release_stale(account: AccountModel, expected_revision: int) -> AccountModel:
    """仅在人工确认退出且超过最长调用窗口后，按原占用版本回收。"""
    scheduler = account.scheduler
    deadline = utc(scheduler.lease_expires_at)
    if (account.revision != expected_revision or not scheduler.is_busy or not deadline
            or deadline + timedelta(seconds=60) > datetime.now(timezone.utc)):
        raise ApiException(status_codes.CONFLICT_STATE, "占用状态已变化或尚未达到安全回收时间")
    fields = dict(RELEASE_FIELDS)
    if account.logout_started_at:
        fields.update(logout_unconfirmed=True, logout_started_at=None)
    return await update_account(
        account, fields, invalidate=True, guard={"scheduler.lease_token": scheduler.lease_token},
    )
