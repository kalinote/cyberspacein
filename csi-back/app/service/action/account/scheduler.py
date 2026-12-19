"""采集账号短租约、请求预算和平台错误处理。"""

import asyncio
from datetime import datetime, timedelta, timezone
from secrets import token_hex

from app.core.exceptions import ApiException
from app.models.action.accounts import AccountModel
from app.schemas.action.accounts import next_available, utc
from app.service.action.account.credentials import ProviderCredentials, resolve
from app.service.action.account.providers import ProviderFailure, get_provider
from app.service.action.account.repository import load_account, update_account
from app.utils import status_codes

LEASE_SECONDS = 90
REQUEST_TIMEOUT = 25
# 当前批次需要先向平台核验会话，再读取一次目标；实际用量仍按每次请求记账。
READ_REQUESTS = 2
WINDOWS = {"minutely": 60, "hourly": 3600, "daily": 86400}


def verify_available(account: AccountModel, now: datetime, *, purpose: str, requests: int = 1) -> None:
    """核对启停、会话和强制等待；停用后仍允许持有人注销。"""
    if purpose == "logout":
        return
    if not account.enabled or account.logout_unconfirmed or account.logout_started_at:
        raise ApiException(status_codes.ACCOUNT_DISABLED, "账号已停用或有待核验的注销")
    if purpose == "collect" and (
        account.status != "ACTIVE" or account.session_integrity_error
        or not account.identity_id or not account.last_checked_at or not account.auth_session
        or not account.auth_session.session_ciphertext
        or (account.auth_session.expired_at and utc(account.auth_session.expired_at) <= now)
        or (account.challenge_expires_at and utc(account.challenge_expires_at) > now)
    ):
        raise ApiException(status_codes.ACCOUNT_LOGIN_REQUIRED, "账号需要重新核验登录状态")
    if not requests:
        return
    limit = account.rate_limit
    if limit.strategy in WINDOWS and 0 < limit.max_requests < requests:
        raise ApiException(status_codes.MISSING_REQUIRED_CONFIG, f"核验会话并读取目标需要每周期至少 {requests} 次请求额度")
    until = next_available(account, now, requests=requests)
    if until:
        raise ApiException(status_codes.ACCOUNT_RATE_LIMITED, "账号正在冷却", {"retry_at": until.isoformat()})


def reserve_request(account: AccountModel, now: datetime) -> dict:
    """计算本次请求的配额更新，不在修改配置时重置用量。"""
    limit = account.rate_limit
    seconds = WINDOWS.get(limit.strategy)
    if not seconds or limit.max_requests <= 0:
        return {}
    reset = utc(limit.reset_at)
    if not reset or reset <= now:
        return {"rate_limit.current_usage": 1, "rate_limit.reset_at": now + timedelta(seconds=seconds)}
    if limit.current_usage >= limit.max_requests:
        raise ApiException(status_codes.ACCOUNT_RATE_LIMITED, "账号请求额度已用完", {"retry_at": reset.isoformat()})
    return {"rate_limit.current_usage": limit.current_usage + 1}


def failure_changes(account: AccountModel, failure: ProviderFailure, target: str | None, now: datetime) -> dict:
    """统一计算后端适配器和采集器反馈产生的账号变更。

    Args:
        account: 当前账号快照。
        failure: 经校验的标准异常和平台等待时长。
        target: 由服务端从冻结配置解析的授权目标。
        now: 服务端收到反馈的时间。
    """
    if failure.reason == "limited":
        limit = account.rate_limit
        blocked = now + timedelta(seconds=min(max(1, failure.seconds), 315360000))
        local = now + timedelta(seconds=limit.cooldown_seconds)
        return {
            "rate_limit.blocked_until": max(utc(limit.blocked_until) or now, blocked),
            "rate_limit.cooldown_until": max(utc(limit.cooldown_until) or now, local),
        }
    if failure.reason == "proxy":
        return {"proxy_failure_count": account.proxy_failure_count + 1}
    if failure.reason == "denied" and target in account.verified_targets:
        return {"lost_targets": sorted(set(account.lost_targets) | {target})}
    if failure.reason in {"expired", "risk", "captcha", "banned"}:
        status, reason = {
            "expired": ("EXPIRED", "平台登录失效"), "risk": ("RISK", "平台风控"),
            "captcha": ("CAPTCHA", "需要完成平台验证"), "banned": ("BANNED", "账号已被平台封禁"),
        }[failure.reason]
        return {"status": status, "status_reason": reason}
    return {}


class AccountBatch:
    """同一账号在一个有界批次内复用适配器，取消、超时和失败时统一释放。"""

    def __init__(self, account: AccountModel, worker: str, purpose: str):
        self.account = account
        self.worker = worker
        self.purpose = purpose
        self.version = account.auth_version
        self.token = token_hex(24)
        self.provider = get_provider(account.platform_id)(account.environment.proxy)
        self.credentials = ProviderCredentials()

    async def check_credentials(self, current: AccountModel, *, bind: bool = False) -> None:
        """仅向声明了字段的适配器交付本批凭据，检测在途轮换和撤销。"""
        adapter = type(self.provider)
        if not getattr(adapter, "application_fields", ()) and not getattr(adapter, "account_fields", ()):
            return
        bundle = await resolve(current, adapter)
        if bind:
            try:
                self.provider.bind_credentials(application=bundle.application.copy(), account=bundle.account.copy())
            except Exception:
                raise ApiException(status_codes.MISSING_REQUIRED_CONFIG, "适配器无法使用当前凭据，请核对字段") from None
            self.credentials = bundle
        elif bundle.versions != self.credentials.versions:
            raise ApiException(status_codes.CONFLICT_STATE, "凭据已更新，请重新发起操作")

    async def __aenter__(self):
        """利用账号版本比较和占用条件排除并发领取。"""
        now = datetime.now(timezone.utc)
        # 登录挑战可能只剩本地确认，真正访问平台时 request 会重新检查配额。
        requests = {"collect": READ_REQUESTS, "verify": 0}.get(self.purpose, 1)
        verify_available(self.account, now, purpose=self.purpose, requests=requests)
        scheduler = self.account.scheduler
        if scheduler.is_busy:
            raise ApiException(status_codes.ACCOUNT_BUSY, "账号正在使用或等待安全释放", {"retry_seconds": 2})
        # 注销时先作废本地会话，即使平台凭据不可用也能进入远端待核验流程。
        if self.purpose != "logout":
            await self.check_credentials(self.account, bind=True)
        fields = {
            "scheduler.is_busy": True, "scheduler.locked_at": now,
            "scheduler.current_worker_id": self.worker, "scheduler.lease_token": self.token,
            "scheduler.lease_expires_at": now + timedelta(seconds=LEASE_SECONDS),
        }
        if self.purpose == "collect":
            fields.update({
                "scheduler.last_used_at": now,
                "scheduler.usage_count_total": scheduler.usage_count_total + 1,
            })
        try:
            self.account = await update_account(
                self.account, fields, guard={"scheduler.is_busy": {"$ne": True}}, now=now,
            )
        except ApiException as exc:
            if exc.code == status_codes.CONFLICT_STATE and (await load_account(self.account.id)).scheduler.is_busy:
                raise ApiException(status_codes.ACCOUNT_BUSY, "账号正在使用，请稍后重试", {"retry_seconds": 2}) from None
            raise
        return self

    async def save(self, changes: dict, *, invalidate: bool = False) -> AccountModel:
        """写入前重查授权代次、在途租约及时间，旧执行者不能提交结果。"""
        now = datetime.now(timezone.utc)
        current = await load_account(self.account.id)
        if current.auth_version != self.version:
            raise ApiException(status_codes.CONFLICT_STATE, "账号授权已变化")
        self.account = await update_account(
            current, changes, invalidate=invalidate, now=now,
            guard={"scheduler.lease_token": self.token, "scheduler.lease_expires_at": {"$gt": now}},
        )
        self.version = self.account.auth_version
        return self.account

    async def request(self, method, *args, target: str | None = None):
        """在平台请求前检查授权和预算，控制调用时长并转换平台错误。

        Args:
            method: 由后端选择的适配器方法。
            args: 已核验的业务参数。
            target: 用于精确区分目标权限拒绝与账号异常的稳定目标。
        """
        now = datetime.now(timezone.utc)
        current = await load_account(self.account.id)
        if current.auth_version != self.version:
            raise ApiException(status_codes.CONFLICT_STATE, "账号授权已撤销")
        verify_available(current, now, purpose=self.purpose)
        await self.check_credentials(current, bind=self.purpose == "logout" and not self.credentials.versions)
        changes = {"scheduler.lease_expires_at": now + timedelta(seconds=LEASE_SECONDS)}
        if self.purpose != "logout":
            changes.update(reserve_request(current, now))
        self.account = await update_account(
            current, changes, now=now,
            guard={"scheduler.lease_token": self.token, "scheduler.lease_expires_at": {"$gt": now}},
        )
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                result = await method(*args)
        except ProviderFailure as exc:
            await self.record_failure(exc, target)
            raise ApiException(status_codes.ACCOUNT_AUTH_FAILED, "平台操作未成功，请检查账号状态") from None
        except Exception:
            raise ApiException(status_codes.OPERATION_FAILED, "平台暂时不可用，请稍后重试") from None
        if self.credentials.versions and self.purpose != "logout":
            await self.check_credentials(await load_account(current.id))
        return result

    async def record_failure(self, failure: ProviderFailure, target: str | None) -> None:
        """按已确认的错误类型更新账号，单目标拒绝不影响其他目标。"""
        if failure.reason == "expired" and not self.account.identity_id:
            return
        now = datetime.now(timezone.utc)
        changes = failure_changes(self.account, failure, target, now)
        if not changes:
            return
        updated = await self.save(changes, invalidate="status" in changes)
        if failure.reason == "limited":
            retry = next_available(updated, now)
            raise ApiException(status_codes.ACCOUNT_RATE_LIMITED, "平台要求等待", {"retry_at": retry.isoformat()})

    async def __aexit__(self, exc_type, exc, traceback):
        """关闭连接后仅按本次令牌释放，关闭未确认时保留占用并等待处置。"""
        try:
            async with asyncio.timeout(5):
                await self.provider.close()
        except Exception:
            if exc is None:
                raise ApiException(status_codes.ACCOUNT_BUSY, "平台连接关闭未确认，请检查账号占用") from None
            return
        # 关闭期间可能已停用或撤权，释放只比对本批令牌，不覆盖新授权。
        for _ in range(3):
            current = await load_account(self.account.id)
            if current.scheduler.lease_token != self.token:
                return
            try:
                fields = dict(RELEASE_FIELDS)
                if current.logout_started_at:
                    fields.update(logout_started_at=None, logout_unconfirmed=True)
                await update_account(current, fields, guard={"scheduler.lease_token": self.token})
                return
            except ApiException as error:
                if error.code != status_codes.CONFLICT_STATE:
                    raise
        raise ApiException(status_codes.ACCOUNT_BUSY, "账号占用释放冲突，请核实连接状态")


RELEASE_FIELDS = {
    "scheduler.is_busy": False, "scheduler.lease_token": None, "scheduler.locked_at": None,
    "scheduler.lease_expires_at": None, "scheduler.current_worker_id": None,
}
