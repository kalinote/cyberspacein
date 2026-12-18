"""一次性登录挑战与仅后端可读的采集账号会话。"""

import asyncio
import base64
import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.config import settings
from app.core.exceptions import ApiException, ForbiddenException
from app.core.security import verify_password
from app.db.redis import get_redis
from app.models.action.accounts import AccountModel
from app.models.auth.user import UserModel
from app.schemas.action.accounts import AuthenticationResult, LoginChallenge, LoginStart, LoginVerify, utc
from app.service.action.account.providers import AuthStep, VerifiedSession, providers
from app.service.action.account.repository import update_account
from app.service.action.account.scheduler import AccountBatch
from app.utils import status_codes


REDIS_PREFIX = f"{settings.AUTH_REDIS_NAMESPACE}:collection"


class SessionSettings(BaseSettings):
    """独立读取密钥，不进入可导出或回滚的系统配置。"""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=True)
    ACCOUNT_SESSION_KEYS: SecretStr = SecretStr("")


@lru_cache(maxsize=1)
def keyring() -> dict[str, AESGCM]:
    """按配置顺序选择写入密钥，重启后可同时读取待轮换的旧版本。"""
    keys = {}
    try:
        for pair in SessionSettings().ACCOUNT_SESSION_KEYS.get_secret_value().split(","):
            version, raw = pair.strip().split(":", 1)
            key = base64.b64decode(raw, validate=True)
            if not version.isalnum() or len(key) != 32 or version in keys:
                raise ValueError
            keys[version] = AESGCM(key)
    except (TypeError, ValueError):
        raise ApiException(status_codes.MISSING_REQUIRED_CONFIG, "请配置有效的采集账号会话密钥") from None
    return keys


def seal(account: AccountModel, purpose: str, plaintext: str) -> str:
    """使用独立随机数和账号、平台、用途、密钥版本作为认证上下文。"""
    version, cipher = next(iter(keyring().items()))
    aad = json.dumps([account.id, account.platform_id, purpose, version]).encode()
    nonce = secrets.token_bytes(12)
    encrypted = cipher.encrypt(nonce, plaintext.encode(), aad)
    return version + ":" + base64.b64encode(nonce + encrypted).decode()


def unseal(account: AccountModel, purpose: str, ciphertext: str) -> str:
    """校验密文及绑定关系，拒绝明文和未知密钥版本。"""
    try:
        version, raw = ciphertext.split(":", 1)
        aad = json.dumps([account.id, account.platform_id, purpose, version]).encode()
        data = base64.b64decode(raw, validate=True)
        return keyring()[version].decrypt(data[:12], data[12:], aad).decode()
    except (KeyError, InvalidTag, ValueError):
        raise ApiException(status_codes.ACCOUNT_IDENTITY_CONFLICT, "会话校验失败，请核对密钥或重新认证") from None


def session_fields(account: AccountModel, verified: VerifiedSession, auth_type: str) -> dict:
    """只保存稳定身份和加密会话，恢复成功时按当前密钥重封装。"""
    now = datetime.now(timezone.utc)
    if not verified.identity_id or not verified.session or (account.identity_id and verified.identity_id != account.identity_id):
        raise ApiException(status_codes.ACCOUNT_IDENTITY_CONFLICT, "平台身份不符")
    if verified.expires_at and utc(verified.expires_at) <= now:
        raise ApiException(status_codes.ACCOUNT_LOGIN_REQUIRED, "平台会话已过期")
    return {
        "identity_id": verified.identity_id,
        "auth_session": {
            "auth_type": auth_type,
            "session_ciphertext": seal(account, "session", verified.session),
            "expired_at": verified.expires_at, "updated_at": now,
        },
        "last_checked_at": now, "session_integrity_error": False,
        "proxy_failure_count": 0, "status": "ACTIVE", "status_reason": None,
    }


async def revoke_temporary(batch: AccountBatch, raw: str) -> None:
    """绑定前取消或失败时撤销临时会话，不能被刚用完的采集配额拦截。"""
    batch.purpose = "logout"
    await batch.save({"logout_started_at": datetime.now(timezone.utc)})
    try:
        await batch.request(batch.provider.logout, raw)
    except ApiException:
        await batch.save({"logout_unconfirmed": True, "logout_started_at": None}, invalidate=True)
    else:
        await batch.save({"logout_started_at": None})


async def issue_step(batch: AccountBatch, user: UserModel, result: AuthStep | VerifiedSession) -> AuthenticationResult:
    """保存平台下一步或待确认身份，响应仅携带不透明的短时挑战。"""
    account = batch.account
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode()).hexdigest()
    now = datetime.now(timezone.utc)
    expires = now + timedelta(minutes=5)
    if isinstance(result, VerifiedSession):
        if not result.identity_id or not result.session or (account.identity_id and account.identity_id != result.identity_id):
            await batch.save({"session_integrity_error": True}, invalidate=True)
            if result.session:
                await revoke_temporary(batch, result.session)
            raise ApiException(status_codes.ACCOUNT_IDENTITY_CONFLICT, "登录身份与已绑定账号不符")
        state = {
            "step": "confirm", "identity_id": result.identity_id, "session": result.session,
            "expires_at": result.expires_at.isoformat() if result.expires_at else None,
        }
        response = AuthenticationResult(step="confirm", identity_hint="••••" + result.identity_id[-4:])
    else:
        state = {"step": result.step, "state": result.state}
        response = AuthenticationResult(
            step=result.step, delivery=result.delivery,
            resend_at=now + timedelta(seconds=max(60, result.retry_seconds)),
        )
    purpose = f"challenge:{user.id}:{account.auth_version}:{digest}"
    encrypted = seal(account, purpose, json.dumps(state))
    try:
        await get_redis().set(f"{REDIS_PREFIX}:{purpose}", encrypted, ex=300)
        await batch.save({"challenge_hash": digest, "challenge_expires_at": expires})
    except Exception:
        if isinstance(result, VerifiedSession):
            await revoke_temporary(batch, result.session)
        raise ApiException(status_codes.OPERATION_FAILED, "登录挑战未能保存，请重试") from None
    response.challenge_id = token
    response.expires_at = expires
    return response


async def start_login(account: AccountModel, user: UserModel, data: LoginStart) -> AuthenticationResult:
    """复核持有人身份并限制重复发码，启动新的短时登录流程。"""
    session = account.auth_session
    if (session and session.session_ciphertext and account.status not in {"EXPIRED", "INVALID_PWD"}
            and not account.session_integrity_error
            and (not session.expired_at or utc(session.expired_at) > datetime.now(timezone.utc))):
        raise ApiException(status_codes.CONFLICT_STATE, "已有登录会话，请先检查或注销")
    keyring()
    redis = get_redis()
    throttle = f"{REDIS_PREFIX}:proof:{user.id}"
    count = await redis.incr(throttle)
    if count == 1:
        await redis.expire(throttle, 300)
    if count > 5 or not await asyncio.to_thread(verify_password, data.current_password.get_secret_value(), user.password_hash):
        raise ForbiddenException("身份复核失败或尝试次数过多")
    await redis.delete(throttle)
    async with AccountBatch(account, user.id, "login") as batch:
        if not await redis.set(f"{REDIS_PREFIX}:resend:{account.id}", "1", ex=60, nx=True):
            raise ApiException(status_codes.ACCOUNT_RATE_LIMITED, "请稍后再发起验证")
        await batch.save({"challenge_hash": None, "challenge_expires_at": None})
        result = await batch.request(batch.provider.start, data.identifier.get_secret_value())
        if isinstance(result, AuthStep) and result.retry_seconds > 60:
            await redis.expire(f"{REDIS_PREFIX}:resend:{account.id}", result.retry_seconds)
        return await issue_step(batch, user, result)


def challenge_key(account: AccountModel, user: UserModel, data: LoginChallenge) -> str:
    """核对本次步骤的摘要、有效期和操作者，拒绝旧步骤重放。"""
    digest = hashlib.sha256(data.challenge_id.encode()).hexdigest()
    expired = ApiException(status_codes.ACCOUNT_CHALLENGE_EXPIRED, "验证步骤已失效，请重新登录")
    if (not account.challenge_hash or not secrets.compare_digest(account.challenge_hash, digest)
            or not account.challenge_expires_at or utc(account.challenge_expires_at) <= datetime.now(timezone.utc)):
        raise expired
    return f"challenge:{user.id}:{account.auth_version}:{digest}"


async def cancel_login(account: AccountModel, user: UserModel, data: LoginChallenge) -> None:
    """取消当前挑战，已在平台验证但尚未绑定的临时会话也要注销。"""
    purpose = challenge_key(account, user, data)
    async with AccountBatch(account, user.id, "logout") as batch:
        encrypted = await get_redis().getdel(f"{REDIS_PREFIX}:{purpose}")
        if not encrypted:
            raise ApiException(status_codes.ACCOUNT_CHALLENGE_EXPIRED, "验证步骤已失效")
        state = json.loads(unseal(account, purpose, encrypted))
        await batch.save({"challenge_hash": None, "challenge_expires_at": None})
        if state["step"] == "confirm":
            await revoke_temporary(batch, state["session"])


async def verify_login(account: AccountModel, user: UserModel, data: LoginVerify) -> AuthenticationResult:
    """按账号、操作者和版本一次性消费挑战，确认后才持久化绑定。"""
    purpose = challenge_key(account, user, data)
    async with AccountBatch(account, user.id, "verify") as batch:
        encrypted = await get_redis().getdel(f"{REDIS_PREFIX}:{purpose}")
        if not encrypted:
            raise ApiException(status_codes.ACCOUNT_CHALLENGE_EXPIRED, "验证步骤已失效，请重新登录")
        await batch.save({"challenge_hash": None, "challenge_expires_at": None})
        state = json.loads(unseal(account, purpose, encrypted))
        if state["step"] != "confirm":
            result = await batch.request(batch.provider.verify, state["state"], data.value.get_secret_value())
            return await issue_step(batch, user, result)
        if data.value.get_secret_value() != "confirm":
            await revoke_temporary(batch, state["session"])
            return AuthenticationResult(step="cancelled")
        verified = VerifiedSession(
            state["identity_id"], state["session"],
            datetime.fromisoformat(state["expires_at"]) if state["expires_at"] else None,
        )
        try:
            changes = session_fields(account, verified, batch.provider.auth_type)
            changes["owner_id"] = account.owner_id or user.id
            await batch.save(changes, invalidate=True)
        except ApiException:
            await revoke_temporary(batch, verified.session)
            raise
        return AuthenticationResult(step="ready")


async def restore_session(batch: AccountBatch) -> VerifiedSession:
    """恢复并核验本批次身份，校验失败时阻断后续操作。"""
    account = batch.account
    if not account.auth_session or not account.auth_session.session_ciphertext:
        raise ApiException(status_codes.ACCOUNT_LOGIN_REQUIRED, "请先完成登录")
    try:
        raw = unseal(account, "session", account.auth_session.session_ciphertext)
        verified = await batch.request(batch.provider.restore, raw)
        if not account.identity_id or verified.identity_id != account.identity_id:
            raise ApiException(status_codes.ACCOUNT_IDENTITY_CONFLICT, "平台身份不符")
        await batch.save(session_fields(account, verified, batch.provider.auth_type))
        return verified
    except ApiException as exc:
        if exc.code == status_codes.ACCOUNT_IDENTITY_CONFLICT:
            await batch.save({"session_integrity_error": True}, invalidate=True)
        raise


async def logout(account: AccountModel, user: UserModel) -> AuthenticationResult:
    """先作废本地授权，再注销远端；结果未知时保留无密钥的人工核验状态。"""
    if account.scheduler.is_busy:
        if account.enabled:
            await update_account(account, {"enabled": False}, invalidate=True)
        raise ApiException(status_codes.ACCOUNT_BUSY, "已经停用，请等待在途连接结束后再注销")
    if account.logout_unconfirmed:
        return AuthenticationResult(step="unconfirmed", local_blocked=True)
    if account.platform_id not in providers:
        if not account.auth_session or not account.auth_session.session_ciphertext:
            raise ApiException(status_codes.ACCOUNT_PROVIDER_UNAVAILABLE, "该账号没有可注销的平台会话")
        await update_account(account, {
            "auth_session": None, "logout_unconfirmed": True, "logout_started_at": None,
        }, invalidate=True)
        return AuthenticationResult(step="unconfirmed", local_blocked=True)
    async with AccountBatch(account, user.id, "logout") as batch:
        session = account.auth_session
        pending = bool(session and session.session_ciphertext)
        await batch.save({"auth_session": None, "logout_started_at": datetime.now(timezone.utc) if pending else None}, invalidate=True)
        if pending:
            try:
                raw = unseal(account, "session", session.session_ciphertext)
                await batch.request(batch.provider.logout, raw)
            except ApiException:
                await batch.save({"logout_unconfirmed": True, "logout_started_at": None})
                return AuthenticationResult(step="unconfirmed", local_blocked=True)
            await batch.save({"logout_started_at": None})
        return AuthenticationResult(step="logged_out", local_blocked=True, remote_revoked=True if pending else None)
