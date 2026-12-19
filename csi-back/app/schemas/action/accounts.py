from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from app.schemas.constants import AccountStatusEnum, RateLimitStrategyEnum

if TYPE_CHECKING:
    from app.models.action.accounts import AccountModel


def utc(value: datetime | str | None) -> datetime | None:
    """兼容旧账号的 ISO 时间字符串和 MongoDB 日期，无时区按 UTC 解释。"""
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value is None or value.tzinfo:
        return value
    return value.replace(tzinfo=timezone.utc)


class AccountGrant(BaseModel):
    """精确匹配一个执行用户、目标和操作，禁止隐式通配。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    user_id: str = Field(min_length=1, max_length=128, pattern=r"^[\w.-]+$")
    target: str = Field(min_length=1, max_length=256, pattern=r"^[^\s*]+$")
    operation: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_.-]*$")


class AccountBinding(BaseModel):
    """采集节点仅冻结账号、授权目标和操作标识。"""

    account_id: str = Field(min_length=1, max_length=128, pattern=r"^[\w.-]+$")
    account_target: str = Field(min_length=1, max_length=256, pattern=r"^[^\s*]+$")
    account_operation: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_.-]*$")


class GrantUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    auth_version: int = Field(ge=0)
    grants: list[AccountGrant] = Field(max_length=500)

    @model_validator(mode="after")
    def check_unique_grants(self):
        """拒绝重复的授权范围。"""
        keys = {(item.user_id, item.target, item.operation) for item in self.grants}
        if len(keys) != len(self.grants):
            raise ValueError("授权范围重复")
        return self


class LoginStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    identifier: SecretStr = Field(min_length=1, max_length=256)
    current_password: SecretStr = Field(min_length=1, max_length=1024)


class LoginChallenge(BaseModel):
    model_config = ConfigDict(extra="forbid")
    challenge_id: str = Field(pattern=r"^[A-Za-z0-9_-]{32,80}$")


class LoginVerify(LoginChallenge):
    value: SecretStr = Field(min_length=1, max_length=1024)


class AuthenticationResult(BaseModel):
    step: Literal["code", "password", "confirm", "ready", "logged_out", "unconfirmed", "cancelled"]
    challenge_id: str | None = None
    expires_at: datetime | None = None
    resend_at: datetime | None = None
    delivery: Literal["app", "sms", "email", "other"] | None = None
    identity_hint: str | None = None
    local_blocked: bool | None = None
    remote_revoked: bool | None = None


class CredentialsSchema(BaseModel):
    username: str | None = Field(default=None, description="用户名")
    password: str | None = Field(default=None, repr=False)
    phone: str | None = Field(default=None, description="手机号")
    email: str | None = Field(default=None, description="邮箱")
    two_fa_secret: str | None = Field(default=None, repr=False)
    extra_fields: dict[str, Any] = Field(default_factory=dict, repr=False)


class CredentialsUpdateSchema(CredentialsSchema):
    extra_fields: dict[str, Any] | None = Field(default=None, repr=False)


class SchedulerSchema(BaseModel):
    is_busy: bool = False
    locked_at: datetime | None = None
    last_used_at: datetime | None = None
    usage_count_total: int = 0
    current_worker_id: str | None = None
    lease_expires_at: datetime | None = None


class RateLimitConfig(BaseModel):
    """仅允许客户端提交策略，兼容旧表单中的只读字段。"""

    strategy: RateLimitStrategyEnum = RateLimitStrategyEnum.NONE
    max_requests: int = Field(default=0, ge=0, le=2_147_483_647)
    cooldown_seconds: int = Field(default=0, ge=0, le=604800)


class RateLimitSchema(BaseModel):
    strategy: RateLimitStrategyEnum = RateLimitStrategyEnum.NONE
    max_requests: int = 0
    current_usage: int = 0
    reset_at: datetime | None = None
    cooldown_seconds: int = 0
    blocked_until: datetime | None = None
    cooldown_until: datetime | None = None


class EnvironmentSchema(BaseModel):
    proxy: str | None = Field(default=None, description="代理ID")
    ua: str | None = Field(default=None, description="固定 User-Agent")
    fingerprint: dict[str, Any] = Field(default_factory=dict, description="浏览器指纹等信息")


class AccountCreateRequest(BaseModel):
    platform_id: str = Field(min_length=1, max_length=128)
    account_name: str = Field(min_length=1, max_length=128)
    credentials: CredentialsSchema | None = None
    rate_limit: RateLimitConfig | None = None
    environment: EnvironmentSchema | None = None


class AccountUpdateRequest(BaseModel):
    platform_id: str | None = Field(default=None, min_length=1, max_length=128)
    account_name: str | None = Field(default=None, min_length=1, max_length=128)
    credentials: CredentialsUpdateSchema | None = None
    rate_limit: RateLimitConfig | None = None
    environment: EnvironmentSchema | None = None


def next_available(account: "AccountModel", now: datetime, *, requests: int = 1) -> datetime | None:
    """按本地配额及平台限制计算实际最早重试时间。"""
    limit = account.rate_limit
    until = max((utc(item) for item in (limit.blocked_until, limit.cooldown_until) if item), default=None)
    if limit.strategy != RateLimitStrategyEnum.NONE and limit.max_requests > 0 and limit.current_usage + requests > limit.max_requests:
        reset = utc(limit.reset_at)
        if reset and (not until or reset > until):
            until = reset
    return until if until and until > now else None


class AccountListItemResponse(BaseModel):
    id: str
    platform_id: str
    account_name: str
    status: AccountStatusEnum
    status_reason: str | None = None
    created_at: datetime
    updated_at: datetime
    enabled: bool
    login_state: Literal["unsupported", "unbound", "pending", "ready", "check_required", "reauth_required", "logout_unconfirmed"]
    is_busy: bool
    last_checked_at: datetime | None
    retry_at: datetime | None
    active_alerts: int | None = None
    can_authenticate: bool = False
    can_logout: bool = False
    has_session: bool = False
    identity_bound: bool = False

    @classmethod
    def from_doc(cls, doc: "AccountModel", *, supported: bool = False, holder: bool = False, alerts: int | None = None):
        """按服务端状态计算展示信息，不序列化认证和调度令牌。"""
        now = datetime.now(timezone.utc)
        expires = utc(doc.auth_session.expired_at) if doc.auth_session else None
        state = "unsupported"
        if doc.logout_unconfirmed or doc.logout_started_at:
            state = "logout_unconfirmed"
        elif supported:
            if doc.challenge_expires_at and utc(doc.challenge_expires_at) > now:
                state = "pending"
            elif doc.session_integrity_error or doc.status in {AccountStatusEnum.EXPIRED, AccountStatusEnum.INVALID_PWD} or (expires and expires <= now):
                state = "reauth_required"
            elif doc.auth_session and doc.auth_session.session_ciphertext:
                state = "ready" if doc.last_checked_at else "check_required"
            else:
                state = "unbound"
        return cls(
            id=doc.id, platform_id=doc.platform_id, account_name=doc.account_name,
            status=doc.status, status_reason=doc.status_reason, created_at=doc.created_at,
            updated_at=doc.updated_at, enabled=doc.enabled, login_state=state,
            is_busy=doc.scheduler.is_busy, last_checked_at=utc(doc.last_checked_at),
            retry_at=next_available(doc, now), active_alerts=alerts,
            can_authenticate=holder and supported, can_logout=holder, identity_bound=bool(doc.identity_id),
            has_session=bool(doc.auth_session and doc.auth_session.session_ciphertext),
        )


class AccountResponse(AccountListItemResponse):
    is_deleted: bool
    credentials: CredentialsSchema | None = None
    scheduler: SchedulerSchema
    rate_limit: RateLimitSchema
    environment: EnvironmentSchema
    auth_version: int
    revision: int
    operations: list[str] = Field(default_factory=list)
    feedback_site: str | None = None
    has_grants: bool = False
    can_confirm_recovery: bool = False
    is_holder: bool = False

    @classmethod
    def from_doc(cls, doc: "AccountModel", include_secrets: bool = False, *, supported: bool = False, holder: bool = False, operations: list[str] | None = None):
        """仅按旧平台的显式读取权限返回原有凭据字段。"""
        summary = AccountListItemResponse.from_doc(doc, supported=supported, holder=holder)
        raw_credentials = doc.credentials.model_dump()
        if not include_secrets:
            raw_credentials.update(password=None, two_fa_secret=None, extra_fields={})
        return cls(
            **summary.model_dump(), is_deleted=doc.is_deleted, is_holder=holder,
            credentials=None if supported or doc.identity_id else CredentialsSchema.model_validate(raw_credentials),
            scheduler=SchedulerSchema.model_validate({
                **doc.scheduler.model_dump(), "lease_expires_at": utc(doc.scheduler.lease_expires_at),
            }),
            rate_limit=RateLimitSchema.model_validate(doc.rate_limit.model_dump()),
            environment=EnvironmentSchema.model_validate(doc.environment.model_dump()),
            auth_version=doc.auth_version, revision=doc.revision, operations=operations or [],
        )
