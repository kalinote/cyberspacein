"""后端内部的采集平台适配器契约。"""

from dataclasses import dataclass, field
from datetime import datetime
from math import isfinite
from typing import Any, Literal, Protocol

from app.core.exceptions import ApiException
from app.schemas.constants import AccountAuthTypeEnum
from app.utils import status_codes


@dataclass(frozen=True)
class AuthStep:
    """认证中间状态只由后端持有，state 须能序列化为 JSON。"""

    step: Literal["code", "password"]
    state: dict[str, Any] = field(repr=False)
    delivery: Literal["app", "sms", "email", "other"] = "other"
    retry_seconds: int = 60


@dataclass(frozen=True)
class VerifiedSession:
    """平台核验后的身份与会话，禁止直接用于 API 响应。"""

    identity_id: str
    session: str = field(repr=False)
    expires_at: datetime | None = None


class ProviderFailure(Exception):
    """只允许传递标准原因码和等待时间，不透传平台原文。"""

    def __init__(self, reason: Literal["expired", "risk", "captcha", "banned", "proxy", "limited", "denied", "invalid", "unavailable"], *, seconds: int = 0):
        super().__init__(reason)
        self.reason = reason
        self.seconds = max(0, seconds)


def validate_extra_fields(value: Any) -> None:
    """递归检查普通扩展字段和环境指纹，拒绝认证字段和非 JSON 值。

    Args:
        value: 待保存的非敏感配置。
    """
    if isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str):
                raise ValueError
            normalized = key.casefold().replace("-", "").replace("_", "")
            if normalized in {
                "authorization", "headers", "cookies", "cookie", "accesstoken", "refreshtoken",
                "credentials", "password", "session", "authsession", "leasetoken", "sessionciphertext",
                "apihash", "apikey", "secret", "challengeid", "proxy", "token", "twofasecret",
                "authkey", "verificationcode", "sessionstring", "loginchallenge", "otp", "appsecret",
            }:
                raise ValueError
            validate_extra_fields(child)
    elif isinstance(value, list):
        for child in value:
            validate_extra_fields(child)
    elif isinstance(value, float):
        if not isfinite(value):
            raise ValueError
    elif value is not None and not isinstance(value, (str, int, bool)):
        raise ValueError


class AccountProvider(Protocol):
    """一个实例服务一个短批次，所有方法只由后端调用。"""

    auth_type: AccountAuthTypeEnum
    operations: tuple[str, ...]
    site: str

    def __init__(self, proxy_id: str | None): ...
    async def start(self, identifier: str) -> AuthStep | VerifiedSession: ...
    async def verify(self, state: dict[str, Any], value: str) -> AuthStep | VerifiedSession: ...
    async def restore(self, session: str) -> VerifiedSession: ...
    async def logout(self, session: str) -> None: ...
    async def close(self) -> None: ...


class CredentialProvider(AccountProvider, Protocol):
    """仅声明需要的字段。绑定方法只接收当前批次的解密值，不执行网络请求。"""

    application_fields: tuple[str, ...]
    account_fields: tuple[str, ...]

    def bind_credentials(self, *, application: dict[str, str], account: dict[str, str]) -> None: ...


# 键为服务端确认的平台 ID，禁止按用户输入动态导入或注册适配器。
providers: dict[str, type[AccountProvider]] = {}


def get_provider(platform_id: str) -> type[AccountProvider]:
    """只允许使用后端已经集成的平台。"""
    provider = providers.get(platform_id)
    if provider is None:
        raise ApiException(status_codes.ACCOUNT_PROVIDER_UNAVAILABLE, "该平台尚未接入交互认证")
    return provider
