"""通用应用和账号凭据的管理、状态检查与按需交付。"""

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone

from pymongo import ReturnDocument

from app.core.exceptions import ApiException, BadRequestException
from app.core.safe_mode import platform_filter
from app.models.action.accounts import AccountModel
from app.models.platform.platform import PlatformModel
from app.schemas.action.accounts import utc
from app.schemas.action.credential_set import CredentialChange, CredentialSummary
from app.service.action.account.crypto import keyring, seal, unseal
from app.service.action.account.providers import providers
from app.service.action.account.repository import update_account
from app.utils import status_codes

Owner = PlatformModel | AccountModel
MAX_BYTES = 128 * 1024
PURPOSE = {PlatformModel: "platform-credentials:v1", AccountModel: "account-credentials:v1"}


async def platform_for_management(platform_id: str) -> PlatformModel:
    """与平台详情共用可见范围，拒绝已删除的平台。"""
    platform = await PlatformModel.find_one({"_id": platform_id, "is_deleted": {"$ne": True}, **platform_filter()})
    if not platform:
        raise ApiException(status_codes.NOT_FOUND_PLATFORM, "平台不可用")
    return platform


def read_fields(owner: Owner) -> dict[str, str]:
    """仅在后端解封一组字段，格式或密钥错误时整体拒绝。"""
    if not owner.credential_set.ciphertext:
        return {}
    try:
        data = json.loads(unseal(owner, PURPOSE[type(owner)], owner.credential_set.ciphertext))
        if not isinstance(data, dict) or not data or not all(isinstance(v, str) and v for v in data.values()):
            raise ValueError
        return data
    except (ApiException, ValueError, TypeError):
        raise ApiException(status_codes.MISSING_REQUIRED_CONFIG, "无法解密凭据，请核对原密钥和所属资源") from None


def summary(owner: Owner, site: str | None = None) -> CredentialSummary:
    """只返回解密校验结果及字段名，不生成可还原的掩码或值片段。"""
    record = owner.credential_set
    expires = utc(record.expires_at)
    platform = isinstance(owner, PlatformModel)
    adapter = providers.get(owner.id if platform else owner.platform_id)
    names = []
    try:
        ready = bool(keyring())
    except ApiException:
        ready = False
    state = "empty"
    if record.ciphertext:
        try:
            names = sorted(read_fields(owner))
            state = "configured"
            if not record.enabled:
                state = "disabled"
            elif expires and expires <= datetime.now(timezone.utc):
                state = "expired"
        except ApiException:
            state = "unreadable"
    return CredentialSummary(
        revision=record.revision, status=state, field_names=names, enabled=record.enabled,
        key_ready=ready, expires_at=expires, updated_at=utc(record.updated_at), updated_by=record.updated_by,
        adapter_registered=adapter is not None, collector_site=owner.spider_name if platform else site,
        required_fields=list(getattr(adapter, "application_fields" if platform else "account_fields", ())),
    )


async def change(owner: Owner, data: CredentialChange, operator: str, *, site: str | None = None) -> CredentialSummary:
    """在所属文档上按版本写入，移除后不保留旧密文。

    Args:
        owner: 已完成权限及持有人校验的资源。
        data: 管理人提交的增量修改或生命周期操作。
        operator: 当前用户标识。
        site: 服务端核实的账号所属直接采集站点，仅供展示。
    """
    current = owner.credential_set
    conflict = ApiException(status_codes.CONFLICT_STATE, "凭据已变化，请刷新后再操作")
    if current.revision != data.revision:
        raise conflict
    now = datetime.now(timezone.utc)
    if isinstance(owner, AccountModel) and owner.challenge_expires_at and utc(owner.challenge_expires_at) > now:
        raise BadRequestException("请先完成或取消正在进行的登录，再修改账号凭据")
    record = current.model_copy(update={"revision": current.revision + 1, "updated_by": operator, "updated_at": now})
    if data.action == "save":
        values = read_fields(owner)
        for name in data.remove:
            if name not in values:
                raise BadRequestException("待移除的字段不存在")
            del values[name]
        values.update({item.name: item.value.get_secret_value() for item in data.fields})
        if not values or len(values) > 32 or len({k.casefold() for k in values}) != len(values):
            raise BadRequestException("请保留 1 至 32 个不同名的字段，删除整组请使用清空")
        raw = json.dumps(values, ensure_ascii=False, separators=(",", ":"))
        if len(raw.encode()) > MAX_BYTES:
            raise BadRequestException("整组凭据不能超过 128 KiB")
        if "expires_at" in data.model_fields_set:
            record.expires_at = data.expires_at
        if record.expires_at and utc(record.expires_at) <= now:
            raise BadRequestException("请设置未来的过期时间或取消到期限制")
        record.ciphertext = seal(owner, PURPOSE[type(owner)], raw)
        if not current.ciphertext:
            record.enabled = True
    elif not current.ciphertext:
        raise BadRequestException("尚未配置凭据")
    elif data.action == "clear":
        record.ciphertext = record.expires_at = None
        record.enabled = False
    elif data.action == "disable":
        record.enabled = False
    else:
        read_fields(owner)
        if record.expires_at and utc(record.expires_at) <= now:
            raise BadRequestException("凭据已过期，请先更新")
        record.enabled = True

    if isinstance(owner, AccountModel):
        changes = {"credential_set": record.model_dump()}
        if owner.identity_id:
            changes["last_checked_at"] = None
        updated = await update_account(owner, changes, invalidate=True)
    else:
        row = await PlatformModel.get_motor_collection().find_one_and_update(
            {"_id": owner.id, "is_deleted": {"$ne": True}, **platform_filter(),
             "credential_set.revision": current.revision or {"$in": [None, 0]}},
            {"$set": {"credential_set": record.model_dump(), "updated_at": now}},
            return_document=ReturnDocument.AFTER,
        )
        if not row:
            raise conflict
        updated = PlatformModel.model_validate(row)
    return summary(updated, site)


@dataclass
class ProviderCredentials:
    """本次认证或采集需要的字段和版本，字段值不参与对象展示。"""

    versions: dict[str, int] = field(default_factory=dict)
    application: dict[str, str] = field(default_factory=dict, repr=False)
    account: dict[str, str] = field(default_factory=dict, repr=False)


async def resolve(account: AccountModel, adapter: type) -> ProviderCredentials:
    """仅按后端适配器静态声明选取字段，平台与个人凭据永不互相回退。

    Args:
        account: 已授权的账号。
        adapter: 后端代码注册的适配器类型，禁止由调用方指定字段。
    """
    bundle = ProviderCredentials()
    for scope in ("application", "account"):
        required = getattr(adapter, f"{scope}_fields", ())
        if not required:
            continue
        owner = account
        if scope == "application":
            owner = await PlatformModel.find_one({"_id": account.platform_id, "is_deleted": {"$ne": True}})
        record = owner.credential_set if owner else None
        if (not record or not record.enabled or not record.ciphertext
                or (record.expires_at and utc(record.expires_at) <= datetime.now(timezone.utc))):
            raise ApiException(status_codes.MISSING_REQUIRED_CONFIG, "所需凭据未配置、已停用或已过期")
        values = read_fields(owner)
        if any(name not in values for name in required):
            raise ApiException(status_codes.MISSING_REQUIRED_CONFIG, "适配器所需凭据字段不完整")
        bundle.versions[scope] = record.revision
        setattr(bundle, scope, {name: values[name] for name in required})
    return bundle


async def collector_credentials(account: AccountModel, site: str) -> ProviderCredentials:
    """按任务绑定的站点返回手动录入的两组字段，由采集器决定如何使用。

    Args:
        account: 已通过授权校验的账号，禁止调用方选择其他账号。
        site: 已注册且与当前采集制品一致的站点标识。
    """
    platform = await PlatformModel.find_one({
        "_id": account.platform_id, "spider_name": site, "is_deleted": {"$ne": True},
    })
    if not platform:
        raise BadRequestException("账号所属平台与采集站点不一致")
    bundle = ProviderCredentials()
    now = datetime.now(timezone.utc)
    for scope, owner in (("application", platform), ("account", account)):
        record = owner.credential_set
        if not record.ciphertext or not record.enabled or (record.expires_at and utc(record.expires_at) <= now):
            continue
        setattr(bundle, scope, read_fields(owner))
        bundle.versions[scope] = record.revision
    if not bundle.versions:
        raise BadRequestException("请先在平台或账号中保存并启用有效凭据")
    return bundle
