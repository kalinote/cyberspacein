"""采集账号安全边界与集成验证。显式指定 CSI_TEST_MONGO_PORT 时只使用本机临时库。"""

import asyncio
import base64
import os
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from beanie import init_beanie
from fastapi import Response
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import ValidationError

from app.api.v1.endpoints.action import accounts as api
from app.api.v1.endpoints.alert import routes as alert_routes
from app.core.exceptions import ApiException, BadRequestException, ForbiddenException
from app.core.security import create_access_token, create_component_token, decode_component_token
from app.dependencies.auth import ComponentContext
from app.models.action.accounts import AccountModel, RateLimitModel, check_identity_index
from app.models.action.action import ActionInstanceModel, ActionInstanceNodeModel
from app.models.action.blueprint import ActionBlueprintModel
from app.models.action.component_run import ComponentRunModel
from app.models.alert import (
    AlertEventModel, AlertInstanceModel, AlertObservationInboxModel, AlertRuleEvaluationStateModel,
    AlertRuleModel, AlertSignalStateModel, AlertStreamOutboxModel,
)
from app.models.auth.group import GroupModel
from app.models.auth.permission_code import PermissionCodeModel
from app.models.auth.session import LoginSessionModel
from app.models.auth.user import UserModel
from app.models.platform.platform import PlatformModel
from app.schemas.action.accounts import (
    AccountCreateRequest, AccountUpdateRequest, GrantUpdate, LoginChallenge, LoginStart, LoginVerify, next_available, utc,
)
from app.schemas.action.execution import BlueprintExecutionPlan
from app.schemas.action.sdk import SDKAccountRequest
from app.schemas.constants import COLLECTOR_COMPONENT_ID, LOCAL_BACKEND, AccountAuthTypeEnum
from app.schemas.general import PageParamsSchema
from app.schemas.action.credential_set import CredentialChange
from app.service.action.account import alerts, credentials, runtime, service, session
from app.service.action.account.providers import AuthStep, ProviderFailure, VerifiedSession, providers, validate_extra_fields
from app.service.action.account.repository import load_account, update_account
from app.service.action.account.scheduler import AccountBatch, reserve_request
from app.service.alert.engine import AlertEngine
from app.service.alert.lifecycle import AlertLifecycleService
from app.service.alert_source_bootstrap import register_builtin_alert_sources
from app.utils import status_codes

KEY = "v1:" + base64.b64encode(b"1" * 32).decode()
NEXT_KEY = "v2:" + base64.b64encode(b"2" * 32).decode()
SESSION = "test-session-private"
GRANT = {"user_id": "owner", "target": "feed-7", "operation": "list"}


class TemporaryStorage(dict):
    """只模拟挑战需要的 Redis 原子命令。"""

    async def set(self, key, value, ex, nx=False):
        """保存短期值。"""
        assert ex > 0
        if nx and key in self:
            return False
        self[key] = value
        return True

    async def incr(self, key):
        """累加失败次数。"""
        self[key] = self.get(key, 0) + 1
        return self[key]

    async def expire(self, key, seconds):
        """验证临时字段有有效期。"""
        assert key in self and seconds > 0

    async def getdel(self, key):
        """原子消耗一个挑战。"""
        return self.pop(key, None)

    async def delete(self, key):
        """移除测试记录。"""
        self.pop(key, None)


class SimulatedProvider:
    """所有请求只在进程内执行。"""

    site = "sample"
    operations = ("list",)
    auth_type = AccountAuthTypeEnum.COOKIE

    def __init__(self, proxy_id):
        self.proxy = proxy_id

    async def start(self, identifier):
        """启动二次验证。"""
        assert identifier == "test-id"
        return AuthStep("code", {"opaque": "challenge-state"}, delivery="app")

    async def verify(self, state, value):
        """模拟两步登录。"""
        if state == {"opaque": "challenge-state"} and value == "1234":
            return AuthStep("password", {"proof": True})
        if state == {"proof": True} and value == "once":
            return VerifiedSession("identity-12345678", SESSION)
        raise ProviderFailure("invalid")

    async def restore(self, session):
        """核对持久化密文解封结果。"""
        assert session == SESSION
        return VerifiedSession("identity-12345678", session)

    async def logout(self, session):
        """确认只注销本次会话。"""
        assert session == SESSION

    async def close(self):
        """测试使用无连接适配器。"""


@pytest.fixture
def keys(monkeypatch):
    """隔离测试用密钥和进程内缓存。"""
    monkeypatch.setenv("ACCOUNT_SESSION_KEYS", KEY)
    session.keyring.cache_clear()
    yield
    session.keyring.cache_clear()


@pytest.fixture
async def account_env(monkeypatch, keys):
    """为每个集成用例建立独立数据库，只清理本用例创建的随机库。"""
    port = os.environ.get("CSI_TEST_MONGO_PORT")
    if not port:
        pytest.skip("请设置本机隔离 MongoDB 的 CSI_TEST_MONGO_PORT")
    client = AsyncIOMotorClient("127.0.0.1", int(port), serverSelectionTimeoutMS=3000)
    database = client["test_accounts_" + uuid4().hex]
    models = [
        AccountModel, UserModel, PlatformModel, ActionBlueprintModel, ActionInstanceModel,
        LoginSessionModel, GroupModel, PermissionCodeModel,
        ActionInstanceNodeModel, ComponentRunModel, AlertEventModel, AlertInstanceModel,
        AlertObservationInboxModel, AlertRuleEvaluationStateModel, AlertRuleModel,
        AlertSignalStateModel, AlertStreamOutboxModel,
    ]
    for model in models:
        monkeypatch.setattr(model, "_document_settings", model._document_settings)
    storage = TemporaryStorage()
    monkeypatch.setattr(session, "get_redis", lambda: storage)
    monkeypatch.setattr(session, "verify_password", lambda password, _: password == "pass")
    monkeypatch.setitem(providers, "sample", SimulatedProvider)
    try:
        await init_beanie(database=database, document_models=models)
        register_builtin_alert_sources()
        user = UserModel(id="owner", username="u", display_name="持有人", password_hash="mock", is_system=True)
        await user.insert()
        for key in ("sample", "legacy"):
            await PlatformModel(id=key, name=key, description="", type="", net_type="", status="",
                                url="", logo="", category="", sub_category="").insert()
        created = await api.create_account(AccountCreateRequest(platform_id="sample", account_name="测试账号"), user)
        yield SimpleNamespace(user=user, storage=storage, account_id=created.data.id)
    finally:
        await client.drop_database(database.name)
        client.close()


async def authenticate(env, account_id=None):
    """逐步使用真实登录路由，确保响应和临时存储没有明文认证材料。"""
    account_id = account_id or env.account_id
    step = (await api.start_auth(
        account_id, LoginStart(identifier="test-id", current_password="pass"), Response(), env.user,
    )).data
    assert step.step == "code" and "challenge-state" not in str(env.storage)
    for value, expected in (("1234", "password"), ("once", "confirm"), ("confirm", "ready")):
        verify = LoginVerify(challenge_id=step.challenge_id, value=value)
        response = Response()
        step = (await api.verify_auth(account_id, verify, response, env.user)).data
        assert step.step == expected and response.headers["cache-control"] == "no-store"
        assert SESSION not in str(env.storage) and SESSION not in step.model_dump_json()
        with pytest.raises(ApiException) as caught:
            await api.verify_auth(account_id, verify, Response(), env.user)
        assert caught.value.code == status_codes.ACCOUNT_CHALLENGE_EXPIRED
    return await load_account(account_id)


def test_session_cipher_is_bound_and_rotatable(keys, monkeypatch):
    """T18 明文回退、跨账号、跨平台、跨用途和被篡改密文均不可用。"""
    first = SimpleNamespace(id="a", platform_id="p")
    sealed = session.seal(first, "session", SESSION)
    assert sealed.startswith("v1:") and SESSION not in sealed
    assert session.seal(first, "session", SESSION) != sealed
    for account, purpose, payload in (
        (first, "challenge", sealed), (first, "session", SESSION), (first, "session", sealed[:-4]),
        (SimpleNamespace(id="b", platform_id="p"), "session", sealed),
        (SimpleNamespace(id="a", platform_id="q"), "session", sealed),
    ):
        with pytest.raises(ApiException) as caught:
            session.unseal(account, purpose, payload)
        assert caught.value.code == status_codes.ACCOUNT_IDENTITY_CONFLICT
    monkeypatch.setenv("ACCOUNT_SESSION_KEYS", NEXT_KEY + "," + KEY)
    session.keyring.cache_clear()
    assert session.unseal(first, "session", sealed) == SESSION
    assert session.seal(first, "session", SESSION).startswith("v2:")
    monkeypatch.setenv("ACCOUNT_SESSION_KEYS", "")
    session.keyring.cache_clear()
    with pytest.raises(ApiException):
        session.seal(first, "session", SESSION)


def test_request_scope_and_runtime_fields():
    """T16 SDK 不允许自选账号或参数，普通请求无权写入运行状态。"""
    for key in ("account_id", "target", "url", "headers", "session", "operation"):
        with pytest.raises(ValidationError):
            SDKAccountRequest.model_validate({"site": "sample", "attempt": 1, key: "unsafe"})
        with pytest.raises(ValueError):
            validate_extra_fields({"nested": [{key if key in ("headers", "session") else "token": "x"}]})
    with pytest.raises(ValueError):
        validate_extra_fields({"item": float("inf")})
    update = AccountUpdateRequest.model_validate({
        "auth_session": {"headers": {}}, "enabled": False, "status": "RISK", "scheduler": {"is_busy": True},
        "rate_limit": {"blocked_until": None, "current_usage": 0}, "meta": {"key": "secret"},
    })
    assert service.configuration(update) == {}
    for key in ("session", "apiHash", "session_ciphertext", "auth_key", "challenge_id", "verification_code"):
        with pytest.raises(ApiException):
            service.configuration(AccountUpdateRequest(credentials={"extra_fields": {"hidden": [{key: "x"}]}}))
    with pytest.raises(ApiException):
        service.configuration(AccountUpdateRequest(environment={"proxy": "account:password@proxy"}))
    now = datetime.now(timezone.utc)
    limit = RateLimitModel(strategy="minutely", max_requests=2, current_usage=2,
                           blocked_until=now + timedelta(seconds=10), reset_at=now + timedelta(seconds=60))
    account = SimpleNamespace(rate_limit=limit)
    assert next_available(account, now) == limit.reset_at
    with pytest.raises(ApiException):
        reserve_request(account, now)
    assert reserve_request(account, limit.reset_at)["rate_limit.current_usage"] == 1


def test_account_signal_thresholds_and_redaction():
    """T21 时钟阈值只依赖本地记录，观测中没有业务目标或平台材料。"""
    now = datetime.now(timezone.utc)
    for duration, overdue, failures in ((899, 59, 2), (900, 60, 3), (0, 0, 0)):
        row = {
            "rate_limit": {"blocked_until": now + timedelta(seconds=duration)},
            "scheduler": {"is_busy": True, "lease_expires_at": now - timedelta(seconds=overdue)},
            "proxy_failure_count": failures, "lost_targets": ["private-target"],
            "auth_session": {"expired_at": now, "session_ciphertext": SESSION},
        }
        values = alerts.account_values(row, now)
        assert values["cooldown_remaining_seconds"] == duration
        assert values["lease_overdue_seconds"] == overdue and values["proxy_failure_count"] == failures
        assert values["reauth_required"] and values["lost_target_count"] == 1
        event = alerts.observation("internal-id", "lost_target_count", 1, now, 8)
        assert "private-target" not in event.model_dump_json() and SESSION not in event.model_dump_json()
    assert not any(alerts.account_values({"status": "ACTIVE", "enabled": False}, now).values())


async def test_configuration_compatibility(account_env):
    """T16 旧记录缺少新字段，空补丁及伪造字段均不改变运行计数。"""
    env = account_env
    now = datetime.now(timezone.utc)
    await AccountModel.get_motor_collection().insert_one({
        "_id": "legacy", "account_name": "old", "platform_id": "legacy", "is_deleted": False,
        "rate_limit": {"strategy": "minutely", "max_requests": 5, "current_usage": 3,
                       "blocked_until": now + timedelta(days=1)},
        "scheduler": {"usage_count_total": 9}, "credentials": {"password": "saved"},
    })
    legacy = await load_account("legacy")
    assert legacy.enabled and not legacy.auth_version
    patch = AccountUpdateRequest.model_validate({
        "account_name": "new", "scheduler": {"usage_count_total": 0}, "rate_limit": {},
        "credentials": {"password": ""}, "auth_session": {"session_ciphertext": "x"},
    })
    result = (await api.update_configuration("legacy", patch, env.user)).data
    assert result.login_state == "unsupported" and result.account_name == "new"
    assert result.scheduler.usage_count_total == 9 and result.credentials.password == "saved"
    assert result.rate_limit.strategy == "minutely" and result.rate_limit.current_usage == 3
    updated = await service.save_configuration(await load_account("legacy"), AccountUpdateRequest(rate_limit={"strategy": "none"}))
    assert updated.rate_limit.current_usage == 3 and updated.rate_limit.blocked_until is not None
    assert not updated.auth_session
    page = await api.get_account_list(PageParamsSchema(), "sample", env.user)
    assert len(page.items) == 1 and page.items[0].id == env.account_id
    with pytest.raises(ApiException):
        await api.update_configuration(env.account_id, AccountUpdateRequest(credentials={"password": "secret"}), env.user)


async def test_identity_binding_and_logout(account_env, monkeypatch):
    """T17、T18 同一身份不可重复绑定，停用与注销分离，重启后允许轮换密钥。"""
    env = account_env
    account = await authenticate(env)
    assert account.identity_id == "identity-12345678"
    response = (await api.get_account_detail(account.id, Response(), env.user)).data
    assert response.login_state == "ready" and not response.credentials
    assert "session_ciphertext" not in response.model_dump_json() and "lease_token" not in response.model_dump_json()
    other = (await api.create_account(AccountCreateRequest(platform_id="sample", account_name="第二个"), env.user)).data
    with pytest.raises(ApiException) as conflict:
        await authenticate(env, other.id)
    assert conflict.value.code == status_codes.ACCOUNT_IDENTITY_CONFLICT
    assert not (await load_account(other.id)).auth_session
    monkeypatch.setenv("ACCOUNT_SESSION_KEYS", NEXT_KEY + "," + KEY)
    session.keyring.cache_clear()
    await api.check_auth(account.id, env.user)
    assert (await load_account(account.id)).auth_session.session_ciphertext.startswith("v2:")
    await api.disable_account(account.id)
    disabled = await load_account(account.id)
    assert not disabled.enabled and disabled.auth_session and disabled.auth_version > account.auth_version
    with pytest.raises(ApiException):
        await api.delete_account(account.id)
    await api.enable_account(account.id)
    result = (await api.logout(account.id, env.user)).data
    assert result.step == "logged_out" and not (await load_account(account.id)).auth_session
    await api.delete_account(account.id)
    with pytest.raises(ApiException):
        await load_account(account.id)


async def test_confirmation_and_batch_budget(account_env):
    """最后一次认证刚好用完配额时仍可确认，批次不足时不消耗额外请求。"""
    account = await load_account(account_env.account_id)
    await service.save_configuration(account, AccountUpdateRequest(rate_limit={"strategy": "minutely", "max_requests": 3}))
    account = await authenticate(account_env)
    assert account.rate_limit.current_usage == 3
    account = await service.save_configuration(account, AccountUpdateRequest(rate_limit={"max_requests": 4}))
    with pytest.raises(ApiException) as limited:
        async with AccountBatch(account, "worker", "collect"):
            pytest.fail("不应发出无法完成批次的请求")
    assert limited.value.code == status_codes.ACCOUNT_RATE_LIMITED
    assert (await load_account(account.id)).rate_limit.current_usage == 3
    account = await service.save_configuration(account, AccountUpdateRequest(rate_limit={"max_requests": 1}))
    with pytest.raises(ApiException) as config:
        async with AccountBatch(account, "worker", "collect"):
            pytest.fail("批次上限不足时不能不断重试")
    assert config.value.code == status_codes.MISSING_REQUIRED_CONFIG
    await session.logout(account, account_env.user)
    assert not (await load_account(account.id)).auth_session


async def test_exclusive_lease_stale_release_and_disabled_result(account_env):
    """T17 真实并发领取只能成功一次，失效令牌既不能提交也不能释放新锁。"""
    account = await authenticate(account_env)
    one, two = AccountBatch(account, "job-a", "collect"), AccountBatch(account, "job-b", "collect")
    results = await asyncio.gather(one.__aenter__(), two.__aenter__(), return_exceptions=True)
    assert sum(isinstance(item, ApiException) for item in results) == 1
    old = next(item for item in results if isinstance(item, AccountBatch))
    with pytest.raises(ApiException):
        await service.release_stale(old.account, old.account.revision)
    expired = await update_account(old.account, {
        "scheduler.lease_expires_at": datetime.now(timezone.utc) - timedelta(seconds=95),
    })
    released = await service.release_stale(expired, expired.revision)
    async with AccountBatch(released, "job-c", "collect") as current:
        await old.__aexit__(None, None, None)
        assert (await load_account(account.id)).scheduler.lease_token == current.token
        with pytest.raises(ApiException):
            await old.save({"status": "RISK"})
        await api.disable_account(account.id)
        with pytest.raises(ApiException):
            await current.save({"status": "RISK"})
    result = await load_account(account.id)
    assert not result.enabled and not result.scheduler.is_busy and result.status == "ACTIVE"


async def prepare_bound_run(env, binding, *, site="sample", version="1.0.0", options=None):
    """将真实授权、执行计划和单站点制品写入隔离库，供读取和状态反馈用例复用。"""
    release = {"component_id": f"collector_{site}", "version": version, "sha256": "a" * 64, "environment": "b" * 64}
    execution = {
        "driver": "component", "handler": "collector",
        "config": {"component": {
            "component_ids": [COLLECTOR_COMPONENT_ID],
            "collector_catalog": {site: {**release, "capabilities": "default,keyword" if options else "default"}},
        }},
    }
    plan = BlueprintExecutionPlan(
        plan_schema_version=3, invocation_mode="standalone", edges=[],
        nodes=[{"id": "node", "node_kind": "ordinary", "definition_id": "def",
                "execution": execution, "instance_config": binding}],
    )
    with pytest.raises(ForbiddenException):
        await runtime.freeze_accounts(plan, None)
    await runtime.freeze_accounts(plan, env.user.id)
    await ActionInstanceModel(
        id="a", blueprint_id="bp", initiator_user_id=env.user.id, status="running",
        blueprint_snapshot={
            "blueprint_id": "bp", "name": "快照", "version": "1", "description": "", "target": "",
            "graph": {"nodes": [], "edges": [], "viewport": {"x": 0, "y": 0, "zoom": 1}},
        }, execution_plan_snapshot=plan,
    ).insert()
    await ActionInstanceNodeModel(
        id="ni", action_id="a", node_id="node", definition_id="def", status="running",
        definition_snapshot={}, execution_spec_snapshot=execution, instance_config=plan.nodes[0].instance_config,
        configs=[{"key": k, "value": v} for k, v in (options or {}).items()],
    ).insert()
    run = ComponentRunModel(
        id="run", node_instance_id="ni", action_id="a", component_id=COLLECTOR_COMPONENT_ID,
        collector_releases={site: release}, status="running", execution_backend=LOCAL_BACKEND,
        lease_expires_at=datetime.now() + timedelta(minutes=2),
    )
    await run.insert()
    return plan, run


async def test_runtime_credentials_and_revocation(account_env):
    """自定义站点无需注册后端适配器，凭据读取仍受运行身份、站点及版本约束。"""
    from app.main import app

    env = account_env
    site = "custom_news"
    platform = await PlatformModel.get("legacy")
    await platform.set({"spider_name": site})
    created = await api.create_account(AccountCreateRequest(platform_id=platform.id, account_name="自定义站点"), env.user)
    account = await load_account(created.data.id)
    app_fields = {"api_id": "102030", "api_hash": "application-only", "token": "shared"}
    private = {"session": "private-session\nline2", "token": "personal", "region.key": "test"}
    for owner, fields in ((platform, app_fields), (account, private)):
        await credentials.change(owner, CredentialChange(
            revision=0, action="save", fields=[{"name": key, "value": value} for key, value in fields.items()],
        ), env.user.id)
    account = await load_account(account.id)
    grant = {"user_id": env.user.id, "target": site, "operation": "use_credentials"}
    account = await service.change_grants(account, GrantUpdate(auth_version=account.auth_version, grants=[grant]))
    binding = {"account_id": account.id, "account_target": site, "account_operation": grant["operation"], "platforms": [site]}
    plan, run = await prepare_bound_run(env, binding, site=site)
    assert not any(value in plan.model_dump_json() for value in ("application-only", "private-session"))
    opts = await runtime.account_token_options(run)
    assert opts == {"account_attempt": 1, "account_report_only": False}
    access = create_component_token("a", "ni", "run", **opts)
    assert (await service.account_impact(account.id))["active_actions"] == 1
    assert not await runtime.account_waiting(await ActionInstanceModel.get("a"), "ni")
    path = "/action/sdk/run/account/credentials"
    payload = {"site": site, "attempt": 1}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1/") as client:
        for token in (create_component_token("a", "ni", "run"), create_component_token("a", "ni", "run", 1, True)):
            client.headers["Authorization"] = "Bearer " + token
            assert (await client.post(path, json=payload)).json()["code"] == status_codes.FORBIDDEN
        client.headers["Authorization"] = "Bearer " + access
        for bad in ({"site": "other"}, {"attempt": 2}, {"platform_id": "other"}, {"account_id": env.account_id}):
            assert (await client.post(path, json={**payload, **bad})).json()["code"] != 0
        response = await client.post(path, json=payload)
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["data"] == {"application": app_fields, "account": private}
        await platform.set({"spider_name": "other"})
        assert (await client.post(path, json=payload)).json()["code"] == status_codes.FORBIDDEN
        await platform.set({"spider_name": site})
        await run.set({"cancel_requested": True})
        assert (await client.post(path, json=payload)).json()["code"] == status_codes.FORBIDDEN
        await run.set({"cancel_requested": False})
        for revision, action in ((1, "disable"), (2, "enable")):
            await credentials.change(await PlatformModel.get("legacy"), CredentialChange(
                action=action, revision=revision,
            ), env.user.id)
            assert (await client.post(path, json=payload)).json()["code"] != 0
        await api.disable_account(account.id)
        await api.enable_account(account.id)
        assert (await client.post(path, json=payload)).json()["code"] != 0
    current = await load_account(account.id)
    await service.change_grants(current, GrantUpdate(auth_version=current.auth_version, grants=[]))
    with pytest.raises(ForbiddenException):
        await runtime.freeze_accounts(plan, env.user.id)


@pytest.mark.parametrize("code,expected,signal", [
    ("expired", "EXPIRED", "reauth_required"), ("risk", "RISK", "risk_active"),
    ("captcha", "CAPTCHA", "risk_active"), ("banned", "BANNED", "banned"),
])
async def test_feedback_without_provider(account_env, code, expected, signal):
    """直接采集站点可反馈状态，不能读取会话、切换账号、重复计数或复活已撤销的权限。"""
    from app.main import app

    env = account_env
    created = await api.create_account(AccountCreateRequest(platform_id="legacy", account_name="直接采集"), env.user)
    account = await load_account(created.data.id)
    platform = await PlatformModel.get("legacy")
    await platform.set({"spider_name": "sample"})
    assert (await service.account_response(account, env.user)).feedback_site == "sample"
    grant = {"user_id": env.user.id, "target": "sample", "operation": "report_status"}
    with pytest.raises(ApiException):
        await service.change_grants(account, GrantUpdate(auth_version=0, grants=[dict(grant, target="other")]))
    account = await service.change_grants(account, GrantUpdate(auth_version=0, grants=[grant]))
    assert (await api.available_accounts("sample", env.user)).data[0]["id"] == account.id
    binding = {"account_id": account.id, "account_target": "sample", "account_operation": "report_status",
               "platforms": ["sample"]}
    _, run = await prepare_bound_run(env, binding)
    options = await runtime.account_token_options(run)
    assert options == {"account_attempt": 1, "account_report_only": True}
    access = create_component_token("a", "ni", "run", **options)
    base = "/action/sdk/run/account/"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1/") as client:
        client.headers["Authorization"] = "Bearer " + access
        payload = {"site": "sample", "attempt": 1, "event_id": uuid4().hex,
                   "status": code, "observed_at_us": time.time_ns() // 1000}
        assert (await client.post(base + "credentials", json={"site": "sample", "attempt": 1})).json()["code"] == status_codes.FORBIDDEN
        for change in ({"account_id": account.id}, {"session": "secret"}, {"status": "ACTIVE"},
                       {"retry_after": 60}, {"status": "limited"}, {"status": "limited", "retry_after": True}):
            response = await client.post(base + "report", json={**payload, **change})
            assert response.json()["code"] == status_codes.VALIDATION_ERROR
        for change in ({"attempt": 2}, {"site": "other"}, {"observed_at_us": 1}):
            assert (await client.post(base + "report", json={**payload, **change})).json()["code"] != 0
        await run.set({"cancel_requested": True})
        assert (await client.post(base + "report", json=payload)).json()["code"] == status_codes.FORBIDDEN
        await run.set({"cancel_requested": False})
        assert (await load_account(account.id)).revision == account.revision
        for applied in (True, False):
            response = await client.post(base + "report", json=payload)
            assert response.json()["data"] == {"event_id": payload["event_id"], "applied": applied}
            assert response.headers["cache-control"] == "no-store"
        assert (await client.post(base + "report", json=dict(payload, status="success"))).json()["code"] != 0
    current = await load_account(account.id)
    assert current.status == expected and current.auth_version == account.auth_version + 1
    assert current.auth_session is None and current.revision == account.revision + 1
    assert current.alert_state[signal]["value"] is True
    assert await AlertObservationInboxModel.find_all().count() == 1
    assert (await service.account_response(current, env.user)).can_confirm_recovery
    with pytest.raises(ApiException):
        await api.confirm_recovery(current.id, api.RecoveryRequest(revision=0, verified=True), env.user)
    await api.confirm_recovery(current.id, api.RecoveryRequest(revision=current.revision, verified=True), env.user)
    recovered = await load_account(account.id)
    assert recovered.status == "ACTIVE" and recovered.auth_version > current.auth_version
    assert recovered.alert_state[signal]["value"] is False and not service.can_confirm_recovery(recovered)
    assert await AlertObservationInboxModel.find_all().count() == 2


async def test_feedback_ordering_limits_and_recovery(account_env):
    """并发重放只计一次，过期事件不覆盖新值，目标和代理恢复不解除强制等待。"""
    from app.schemas.action.sdk import SDKAccountReportRequest

    account = await authenticate(account_env)
    account = await service.change_grants(account, GrantUpdate(auth_version=account.auth_version, grants=[GRANT]))
    binding = {"account_id": account.id, "account_target": "feed-7", "account_operation": "list"}
    _, run = await prepare_bound_run(account_env, binding)
    token = decode_component_token(create_component_token("a", "ni", "run", **await runtime.account_token_options(run)))
    ctx = ComponentContext("a", "ni", "run", COLLECTOR_COMPONENT_ID, frozenset(token["scope"]), token)

    def event(status, **extra):
        """构造一个只绑定当前站点和轮次的反馈。"""
        return SDKAccountReportRequest(site="sample", attempt=1, event_id=uuid4().hex, status=status,
                                       observed_at_us=time.time_ns() // 1000, **extra)

    first = event("proxy")
    replies = await asyncio.gather(*(runtime.report_account_status(ctx, first) for _ in range(3)))
    assert sum(row["applied"] for row in replies) == 1
    for _ in range(2):
        await runtime.report_account_status(ctx, event("proxy"))
    assert (await load_account(account.id)).proxy_failure_count == 3
    with pytest.raises(ApiException):
        await runtime.report_account_status(ctx, first)
    await runtime.report_account_status(ctx, event("denied"))
    assert not (await load_account(account.id)).lost_targets
    await runtime.report_account_status(ctx, event("success"))
    await runtime.report_account_status(ctx, event("denied"))
    assert (await load_account(account.id)).lost_targets == ["feed-7"]
    await runtime.report_account_status(ctx, event("limited", retry_after=1200))
    blocked = (await load_account(account.id)).rate_limit.blocked_until
    await runtime.report_account_status(ctx, event("limited", retry_after=5))
    await runtime.report_account_status(ctx, event("success"))
    current = await load_account(account.id)
    assert not current.lost_targets and current.proxy_failure_count == 0
    assert current.rate_limit.blocked_until == blocked and current.alert_state["cooldown_remaining_seconds"]["value"] >= 900
    assert current.alert_state["proxy_failure_count"]["value"] == current.alert_state["lost_target_count"]["value"] == 0
    await service.change_grants(current, GrantUpdate(auth_version=current.auth_version, grants=[]))
    with pytest.raises(ForbiddenException):
        await runtime.report_account_status(ctx, event("expired"))


async def test_remote_logout_unconfirmed_and_recovery(account_env, monkeypatch):
    """A09 注销结果未知时清除本地材料，核验前禁止使用和删除。"""
    account = await authenticate(account_env)
    async def uncertain(self, raw):
        """模拟平台断线。"""
        raise TimeoutError

    monkeypatch.setattr(SimulatedProvider, "logout", uncertain)
    assert (await api.logout(account.id, account_env.user)).data.step == "unconfirmed"
    current = await load_account(account.id)
    assert current.logout_unconfirmed and not current.auth_session
    with pytest.raises(ApiException):
        await api.enable_account(account.id)
    with pytest.raises(ApiException):
        await api.delete_account(account.id)
    await api.confirm_logout(account.id, account_env.user)
    assert not (await load_account(account.id)).logout_unconfirmed


async def test_nine_preset_rules_fire_acknowledge_and_recover(account_env):
    """T20 九项预置规则在真实告警引擎中触发、去重、确认和自动恢复。"""
    await alerts.ensure_account_rules()
    rules = await AlertRuleModel.find_all().to_list()
    assert {rule.field_key for rule in rules} == set(alerts.PRESETS)
    assert all(rule.enabled and rule.evaluation_mode == "hybrid" for rule in rules)
    engine = AlertEngine()
    now = datetime.now(timezone.utc)
    account_id = account_env.account_id
    conditions = {
        "reauth_required": {"status": "EXPIRED"}, "risk_active": {"status": "RISK"},
        "banned": {"status": "BANNED"}, "session_integrity_error": {"session_integrity_error": True},
        "cooldown_remaining_seconds": {"rate_limit.blocked_until": now + timedelta(minutes=20)},
        "lease_overdue_seconds": {"scheduler.is_busy": True, "scheduler.lease_expires_at": now - timedelta(seconds=70)},
        "proxy_failure_count": {"proxy_failure_count": 3}, "lost_target_count": {"lost_targets": ["private-target"]},
        "logout_unconfirmed": {"logout_unconfirmed": True},
    }
    for key, (_, severity, threshold) in alerts.PRESETS.items():
        await AccountModel.get_motor_collection().update_one({"_id": account_id}, {"$set": conditions[key]})
        rule = next(item for item in rules if item.field_key == key)
        trial = (await alert_routes.test_rule(rule.id, max_resources=10, user=account_env.user)).data
        assert trial.scanned == trial.matched == len(trial.samples) == 1
        assert "private-target" not in trial.model_dump_json() and "测试账号" not in trial.model_dump_json()
        unusual = alerts.observation(account_id, key, threshold, now, 1)
        assert await engine.process_observation(unusual, realtime_only=True) == 1
        assert await engine.process_observation(unusual) == 0
        active = await AlertInstanceModel.find_one({"status": "firing", "resource_id": account_id})
        assert active and active.current_severity == severity
        assert active.resource_url.endswith("account_id=" + account_id)
        ack = await AlertLifecycleService.acknowledge(active.id, active.version)
        assert ack.status == "acknowledged"
        normal = alerts.observation(account_id, key, False if threshold is True else 0, now + timedelta(seconds=2), 2)
        assert await engine.process_observation(normal) == 1
        assert (await AlertInstanceModel.get(active.id)).status == "resolved"
        assert await engine.process_observation(unusual) == 0
        recurrence = alerts.observation(account_id, key, threshold, now + timedelta(seconds=3), 3)
        assert await engine.process_observation(recurrence) == 1
        repeated = await AlertInstanceModel.find_one({"status": "firing", "resource_id": account_id})
        assert repeated and active.id != repeated.id
        recovery = alerts.observation(account_id, key, normal.value, now + timedelta(seconds=4), 4)
        assert await engine.process_observation(recovery) == 1
        assert (await AlertInstanceModel.get(repeated.id)).status == "resolved"
    assert await AlertInstanceModel.find_all().count() == 18
    await rules[0].set({"enabled": False, "name": "自定义规则"})
    await rules[1].set({"is_deleted": True})
    await alerts.ensure_account_rules()
    assert await AlertRuleModel.find_all().count() == 9
    assert not (await AlertRuleModel.get(rules[0].id)).enabled and (await AlertRuleModel.get(rules[0].id)).name == "自定义规则"
    assert (await AlertRuleModel.get(rules[1].id)).is_deleted


async def test_mixed_legacy_account_dates(account_env):
    """旧账号的 ISO 时间与原生日期可以同时扫描，损坏时间不产生正常观测。"""
    await AccountModel.get_motor_collection().insert_many([
        {"_id": "legacy-iso", "is_deleted": False, "status": "ACTIVE",
         "updated_at": "2025-03-08T16:00:00.000Z", "auth_session": {"expired_at": "2025-03-09T00:00:00+08:00"}},
        {"_id": "legacy-bad", "is_deleted": False, "updated_at": "invalid"},
    ])
    source = alerts.AccountAlertSource()
    for key in alerts.PRESETS:
        page = await source.iter_observations(
            field_key=key, active_from=datetime(1970, 1, 1, tzinfo=timezone.utc), cursor=None, limit=10,
        )
        observed = {item.resource_id: item for item in page.items}
        assert set(observed) == {account_env.account_id, "legacy-iso"}
        if key == "reauth_required":
            assert observed["legacy-iso"].value is True and observed[account_env.account_id].value is False
        if key == "risk_active":
            assert observed["legacy-iso"].observed_at == datetime(2025, 3, 8, 16, tzinfo=timezone.utc)


async def test_inbox_failure_and_periodic_scan(account_env, monkeypatch):
    """T21 收件箱不可用时仍保留状态，重发幂等，定期复查不触碰平台。"""
    account = await authenticate(account_env)
    async def unavailable(*args):
        """模拟告警收件箱暂时异常。"""
        raise RuntimeError

    with monkeypatch.context() as patch:
        patch.setattr(alerts.AlertObservationInboxService, "publish", unavailable)
        failed = await update_account(account, {"proxy_failure_count": 3, "status": "RISK"})
        assert len(failed.alert_pending) == 2
    await alerts.flush_pending(account.id, failed.alert_pending)
    await alerts.flush_pending(account.id, failed.alert_pending)
    assert not (await load_account(account.id)).alert_pending
    assert await AlertObservationInboxModel.find_all().count() == 2
    source = alerts.AccountAlertSource()
    for key in alerts.PRESETS:
        page = await source.iter_observations(
            field_key=key, active_from=datetime(1970, 1, 1, tzinfo=timezone.utc), cursor=None, limit=2,
        )
        assert len(page.items) == 1 and SESSION not in page.model_dump_json()
        if key == "proxy_failure_count":
            assert page.items[0].value == 3
    assert (await load_account(account.id)).proxy_failure_count == 3


async def test_login_cancel_expiry_and_platform_wait(account_env, monkeypatch):
    """T18、T21 旧取消请求无效，核对身份时取消会注销临时会话，平台等待与本地冷却分开。"""
    env = account_env
    start = LoginStart(identifier="test-id", current_password="pass")
    first = (await api.start_auth(env.account_id, start, Response(), env.user)).data
    next_step = (await api.verify_auth(
        env.account_id, LoginVerify(challenge_id=first.challenge_id, value="1234"), Response(), env.user,
    )).data
    with pytest.raises(ApiException):
        await api.cancel_auth(env.account_id, LoginChallenge(challenge_id=first.challenge_id), Response(), env.user)
    pending = (await api.verify_auth(
        env.account_id, LoginVerify(challenge_id=next_step.challenge_id, value="once"), Response(), env.user,
    )).data
    logout = AsyncMock()
    monkeypatch.setattr(SimulatedProvider, "logout", logout)
    await api.cancel_auth(env.account_id, LoginChallenge(challenge_id=pending.challenge_id), Response(), env.user)
    logout.assert_awaited_once_with(SESSION)
    current = await load_account(env.account_id)
    assert not current.auth_session and not current.challenge_hash
    env.storage.clear()
    second = (await api.start_auth(env.account_id, start, Response(), env.user)).data
    current = await update_account(await load_account(env.account_id), {
        "challenge_expires_at": datetime.now(timezone.utc) - timedelta(seconds=2),
    })
    with pytest.raises(ApiException) as expired:
        await session.verify_login(current, env.user, LoginVerify(challenge_id=second.challenge_id, value="1234"))
    assert expired.value.code == status_codes.ACCOUNT_CHALLENGE_EXPIRED
    current = await service.save_configuration(current, AccountUpdateRequest(rate_limit={"cooldown_seconds": 1200}))
    async with AccountBatch(current, "worker", "login") as batch:
        with pytest.raises(ApiException) as limited:
            await batch.record_failure(ProviderFailure("limited", seconds=25), None)
        assert limited.value.code == status_codes.ACCOUNT_RATE_LIMITED
    after = await load_account(env.account_id)
    now = datetime.now(timezone.utc)
    assert 0 < (utc(after.rate_limit.blocked_until) - now).total_seconds() <= 25
    assert (next_available(after, now) - now).total_seconds() > 1100
    assert alerts.account_values(after.model_dump(), now)["cooldown_remaining_seconds"] <= 25


async def test_http_permissions_account_alerts_and_stream(account_env, monkeypatch):
    """AC-T1、AC-T3 通过真正的用户与组件令牌验证权限矩阵、统计、历史及 SSE 过滤。"""
    from app.main import app

    env = account_env
    account = await authenticate(env)
    now = datetime.now(timezone.utc)
    codes = ["operation:action:account-use:execute", "operation:alert:instance:read",
             "operation:action:account-authenticate:execute", "operation:action:account-list:read"]
    for code in codes:
        await PermissionCodeModel(id=code, perm_key=code, name=code, category="operation").insert()
    await GroupModel(id="g", group_name="group", display_name="仅执行", permissions=codes).insert()
    operator = UserModel(id="limited", username="limited", display_name="执行用户", password_hash="mock", groups=["g"])
    await operator.insert()
    headers = {}
    for actor in (env.user, operator):
        sid = "session-" + actor.id
        await LoginSessionModel(
            id=sid, user_id=actor.id, created_at=now, last_activity_at=now,
            expires_at=now + timedelta(hours=1), credential_version=1, authorization_version=1,
        ).insert()
        headers[actor.id] = {"Authorization": "Bearer " + create_access_token(actor.id, sid, 1, 1)}
    headers["component"] = {"Authorization": "Bearer " + create_component_token("a", "n", "c", 1)}
    await alerts.ensure_account_rules()
    event = alerts.observation(account.id, "risk_active", True, now, 2)
    await AlertEngine().process_observation(event)
    alert = await AlertInstanceModel.find_one({"resource_id": account.id})
    assert alert is not None
    path = "/action/accounts"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1/") as client:
        client.headers.update(headers["limited"])
        detail = f"{path}/detail/{account.id}"
        assert (await client.get(detail)).json()["code"] == status_codes.FORBIDDEN
        assert (await client.post(f"{path}/{account.id}/disable")).json()["code"] == status_codes.FORBIDDEN
        assert (await client.post(f"{path}/{account.id}/auth/start", json={
            "identifier": "test-id", "current_password": "pass",
        })).json()["code"] == status_codes.FORBIDDEN
        assert (await client.get(path + "/available?site=sample")).json()["data"] == []
        assert (await client.get(path + "/list")).json()["data"]["items"][0]["active_alerts"] is None
        assert (await client.get("/alerts/instances")).json()["data"]["total"] == 0
        assert (await client.get("/alerts/stats")).json()["data"]["firing"] == 0
        for suffix in ("", "/events"):
            assert (await client.get(f"/alerts/instances/{alert.id}{suffix}")).json()["code"] == status_codes.FORBIDDEN
        assert (await client.get(path + "/list", headers=headers["component"])).json()["code"] == status_codes.UNAUTHORIZED
        assert (await client.post("/action/sdk/c/account/credentials", json={"site": "sample", "attempt": 1})).json()["code"] == status_codes.UNAUTHORIZED
        client.headers.update(headers["owner"])
        authorized = await client.get(detail)
        assert authorized.headers["cache-control"] == "no-store"
        assert SESSION not in authorized.text and "lease_token" not in authorized.text and "identity-12345678" not in authorized.text
        assert (await client.get(path + "/list")).json()["data"]["items"][0]["active_alerts"] == 1
        assert (await client.get("/alerts/stats")).json()["data"]["firing"] == 1
        assert (await client.put(f"{path}/{account.id}/grants", json={
            "auth_version": account.auth_version, "grants": [{**GRANT, "user_id": operator.id}],
        })).json()["code"] == 0
        allowed = (await client.get(path + "/available?site=sample", headers=headers["limited"])).json()["data"]
        assert allowed == [{"id": account.id, "account_name": account.account_name,
                            "scopes": [{"target": GRANT["target"], "operation": GRANT["operation"]}]}]
    monkeypatch.setattr(alert_routes.AlertStreamService, "replay_status", AsyncMock(return_value=(False, "0", "1")))
    monkeypatch.setattr(alert_routes.AlertStreamService, "read_after", AsyncMock(return_value=[
        ("1", {"event": "alert.created", "data": '{"data":{"source_key":"action.account"}}'}),
        ("2", {"event": "stats.changed", "data": '{"source_key":"action.account"}'}),
        ("3", {"event": "alert.created", "data": '{"data":{"source_key":"action.instance"}}'}),
    ]))
    request = SimpleNamespace(is_disconnected=AsyncMock(side_effect=[False, True]))
    response = await alert_routes.stream_alerts(request, user=operator, after_id="0", last_event_id=None)
    frames = [item async for item in response.body_iterator]
    assert len(frames) == 1 and "action.instance" in frames[0]


async def test_integrity_alerts_and_adapter_removal(account_env, monkeypatch):
    """A01～A04 及 A07 从真实适配器异常流转验证，关闭适配器仍可清除本地登录。"""
    env = account_env
    account = await authenticate(env)
    for reason, expected in (("expired", "EXPIRED"), ("captcha", "CAPTCHA"),
                             ("risk", "RISK"), ("banned", "BANNED")):
        async with AccountBatch(account, env.user.id, "check") as batch:
            await batch.record_failure(ProviderFailure(reason), None)
        account = await load_account(env.account_id)
        assert account.status == expected
        with pytest.raises(ApiException):
            async with AccountBatch(account, "task", "collect"):
                pytest.fail("异常账号不能开始采集")
        await api.check_auth(account.id, env.user)
        account = await load_account(account.id)
        assert account.status == "ACTIVE"
    for i in range(3):
        async with AccountBatch(account, env.user.id, "check") as batch:
            await batch.record_failure(ProviderFailure("proxy"), None)
        account = await load_account(account.id)
        assert account.proxy_failure_count == i + 1
    account = await service.save_configuration(account, AccountUpdateRequest(environment={"proxy": "managed-1"}))
    assert (await service.account_response(account, env.user)).login_state == "check_required"
    await api.check_auth(account.id, env.user)
    account = await load_account(account.id)
    assert account.proxy_failure_count == 0 and account.last_checked_at
    with monkeypatch.context() as patch:
        patch.setattr(SimulatedProvider, "restore", AsyncMock(return_value=VerifiedSession("unexpected", SESSION)))
        with pytest.raises(ApiException) as mismatch:
            await api.check_auth(account.id, env.user)
        assert mismatch.value.code == status_codes.ACCOUNT_IDENTITY_CONFLICT
    assert (await load_account(account.id)).session_integrity_error
    await api.check_auth(account.id, env.user)
    clean = await load_account(account.id)
    assert not clean.session_integrity_error
    await update_account(clean, {"auth_session.session_ciphertext": "corrupt"})
    with pytest.raises(ApiException):
        await api.check_auth(account.id, env.user)
    assert (await load_account(account.id)).session_integrity_error
    monkeypatch.delitem(providers, "sample")
    result = (await api.logout(account.id, env.user)).data
    assert result.step == "unconfirmed" and result.local_blocked and result.remote_revoked is None
    assert not (await load_account(account.id)).auth_session
    await api.confirm_logout(account.id, env.user)
    assert not (await load_account(account.id)).logout_unconfirmed


def test_credential_validation():
    """拒绝含糊更新、空值、重复字段和伪造状态。"""
    for fields in (
        [{"name": "cookie", "value": " "}],
        [{"name": "token", "value": "a"}, {"name": "TOKEN", "value": "b"}],
        [{"name": "$invalid", "value": "a"}],
        [{"name": "token", "value": "a" * 65537}],
        [{"name": "token", "value": "a", "enabled": True}],
    ):
        with pytest.raises(ValidationError):
            CredentialChange(action="save", revision=0, fields=fields)
    with pytest.raises(ValidationError):
        CredentialChange(action="clear", revision=1, fields=[])
    with pytest.raises(ValidationError):
        CredentialChange(action="save", revision=1, fields=[{"name": "id", "value": "a"}], remove=["id"])


async def test_credential_http_lifecycle(account_env, monkeypatch):
    """真实路由验证加密、权限、持有人、局部轮换、到期、清空和并发保护。"""
    from app.main import app

    env = account_env
    now = datetime.now(timezone.utc)
    headers = {}
    code = "operation:action:account-credential:update"
    await PermissionCodeModel(id=code, perm_key=code, name=code, category="operation").insert()
    await GroupModel(id="operators", group_name="ops", display_name="测试", permissions=[code]).insert()
    other = UserModel(id="other", username="other", display_name="其他用户", password_hash="mock", groups=["operators"])
    await other.insert()
    for user in (env.user, other):
        sid = f"sid-{user.id}"
        await LoginSessionModel(id=sid, user_id=user.id, created_at=now, last_activity_at=now,
                                expires_at=now + timedelta(hours=1), credential_version=1, authorization_version=1).insert()
        headers[user.id] = {"Authorization": "Bearer " + create_access_token(user.id, sid, 1, 1)}
    path = "/platform/legacy/credentials"
    private = f"/action/accounts/{env.account_id}/credentials"
    values = {"api_id": "1034567", "api_hash": "protected-app-hash", "region.key": "test-only-field"}
    body = {"revision": 0, "action": "save", "fields": [{"name": k, "value": v} for k, v in values.items()]}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1/") as client:
        client.headers.update(headers["other"])
        for url in (path, private):
            assert (await client.get(url)).json()["code"] == status_codes.FORBIDDEN
            assert (await client.patch(url, json=body)).json()["code"] == status_codes.FORBIDDEN
        client.headers.update(headers["owner"])
        assert (await client.get(path)).json()["data"]["status"] == "empty"
        bad = await client.patch(path, json={**body, "fields": body["fields"] * 2})
        assert bad.json()["code"] == status_codes.VALIDATION_ERROR and "protected-app-hash" not in bad.text
        first, second = await asyncio.gather(client.patch(path, json=body), client.patch(path, json=body))
        assert {first.json()["code"], second.json()["code"]} == {0, status_codes.CONFLICT_STATE}
        result = await client.get(path)
        assert result.headers["cache-control"] == "no-store"
        assert result.json()["data"]["field_names"] == sorted(values)
        assert result.json()["data"]["adapter_registered"] is False
        raw = await PlatformModel.get_motor_collection().find_one({"_id": "legacy"})
        assert raw["credential_set"]["ciphertext"].startswith("v1:")
        public = await client.get("/platform/detail/legacy")
        assert "credential_set" not in public.text
        for value in values.values():
            assert value not in str(raw) + public.text + first.text + second.text + result.text
        assert (await client.delete("/platform/legacy")).json()["code"] != 0
        edit = {"action": "save", "revision": 1, "fields": [{"name": "api_hash", "value": "new-hash"}],
                "remove": ["region.key"], "expires_at": (now + timedelta(hours=1)).isoformat()}
        assert (await client.patch(path, json=edit)).json()["data"]["revision"] == 2
        assert credentials.read_fields(await PlatformModel.get("legacy")) == {"api_id": "1034567", "api_hash": "new-hash"}
        for revision, action, expected in [(2, "disable", "disabled"), (3, "enable", "configured")]:
            out = await client.patch(path, json={"action": action, "revision": revision})
            assert out.json()["data"]["status"] == expected
        monkeypatch.setenv("ACCOUNT_SESSION_KEYS", NEXT_KEY)
        session.keyring.cache_clear()
        assert (await client.get(path)).json()["data"]["status"] == "unreadable"
        assert (await client.patch(path, json={**edit, "revision": 4})).json()["code"] != 0
        assert (await client.patch(path, json={"action": "clear", "revision": 4})).json()["data"]["status"] == "empty"
        assert not (await PlatformModel.get("legacy")).credential_set.ciphertext
        assert (await client.patch(path, json=body)).json()["code"] == status_codes.CONFLICT_STATE
        assert (await client.delete("/platform/legacy")).json()["code"] == 0
        assert (await client.get(path)).json()["code"] != 0


class CredentialAdapter(SimulatedProvider):
    """模拟平台声明所需字段，未声明的值不能进入适配器。"""

    application_fields = ("api_id", "api_hash")
    account_fields = ("cookie", "session")

    def bind_credentials(self, *, application, account):
        """验证平台与账号分离，包含换行的会话原样到达。"""
        assert application == {"api_id": "102030", "api_hash": "protected-hash"}
        assert account == {"cookie": "user=test-only", "session": "line-one\nline-two"}
        self.cookie = account["cookie"]


async def test_credential_adapter_and_revocation(account_env, monkeypatch):
    """从管理接口到登录适配器校验路径，拒绝泄漏、跨域密文、过期及撤销后的读取。"""
    from app.api.v1.endpoints import platform as platform_api

    env = account_env
    monkeypatch.setitem(providers, "sample", CredentialAdapter)
    with pytest.raises(ApiException):
        await authenticate(env)
    app_values = {"api_id": "102030", "api_hash": "protected-hash", "token": "do-not-deliver"}
    private = {"session": "line-one\nline-two", "cookie": "user=test-only", "token": "private-token"}
    for key, values in (("sample", app_values), (env.account_id, private)):
        change = CredentialChange(revision=0, action="save", fields=[{"name": k, "value": v} for k, v in values.items()])
        endpoint = platform_api.update_platform_credentials if key == "sample" else api.update_account_credentials
        res = await endpoint(key, change, Response(), env.user)
        assert res.data.status == "configured" and res.data.adapter_registered
    owner = await load_account(env.account_id)
    assert "user=test-only" not in str(owner.model_dump())
    detail = await service.account_response(owner, env.user)
    assert detail.is_holder and "private-token" not in detail.model_dump_json()
    owner.challenge_expires_at = datetime.now(timezone.utc) + timedelta(minutes=1)
    with pytest.raises(ApiException):
        await credentials.change(owner, CredentialChange(revision=1, action="clear"), env.user.id)
    owner.challenge_expires_at = None
    with pytest.raises(ApiException):
        await service.save_configuration(owner, AccountUpdateRequest(platform_id="legacy"))
    other = await PlatformModel.get("legacy")
    other.credential_set = owner.credential_set
    with pytest.raises(ApiException):
        credentials.read_fields(other)
    owner.credential_set.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    with pytest.raises(ApiException):
        await credentials.resolve(owner, CredentialAdapter)
    account = await authenticate(env)
    account = await service.change_grants(account, GrantUpdate(auth_version=account.auth_version, grants=[GRANT]))
    plan, _ = await prepare_bound_run(env, {"account_id": account.id, "account_target": "feed-7", "account_operation": "list"})
    assert "protected-hash" not in plan.model_dump_json()
    token = decode_component_token(create_component_token("a", "ni", "run", 1))
    context = ComponentContext("a", "ni", "run", COLLECTOR_COMPONENT_ID, frozenset(token["scope"]), token)
    data = SDKAccountRequest(site="sample", attempt=1)
    # 普通登录授权不能取走手动凭据。
    with pytest.raises(ForbiddenException):
        await runtime.get_credentials(context, data)
    for revision, action in [(1, "disable"), (2, "enable")]:
        await credentials.change(await PlatformModel.get("sample"), CredentialChange(revision=revision, action=action), env.user.id)
        assert bool((await api.available_accounts("sample", env.user)).data) == (action == "enable")
        with pytest.raises(ApiException):
            await runtime.get_credentials(context, data)
    before = await load_account(account.id)
    await credentials.change(before, CredentialChange(revision=1, action="clear"), env.user.id)
    after = await load_account(account.id)
    assert after.auth_version > before.auth_version and not after.credential_set.ciphertext
    assert after.last_checked_at is None


async def test_manual_search_end_to_end(account_env, monkeypatch):
    """由 SDK 取凭据后在采集器内直接搜索；模拟网络出口，使用真实鉴权、存储和反馈路由。"""
    import json
    import runpy
    import sys
    from pathlib import Path
    from unittest.mock import MagicMock, Mock

    from app.main import app
    from app.service.component.catalog import select_collectors

    env = account_env
    root = Path(__file__).resolve().parents[3]
    site = root / "csi-collectors/twitter"
    spec = json.loads((site / "manifest.json").read_bytes())
    options = json.loads((site.parent / "samples/twitter.json").read_bytes())["config"]
    samples = options.pop("samples")["twitter"]
    options.update(crawler_type="keyword", platforms=["twitter"])
    platform = await PlatformModel.get("legacy")
    await platform.set({"spider_name": "twitter"})
    created = await api.create_account(AccountCreateRequest(platform_id="legacy", account_name="手动认证"), env.user)
    assert set(created.data.operations) == {"use_credentials", "report_status"}
    account = await load_account(created.data.id)
    grant = {"user_id": env.user.id, "target": "twitter", "operation": "use_credentials"}
    with pytest.raises(ApiException):
        await service.change_grants(account, GrantUpdate(auth_version=account.auth_version, grants=[grant]))
    shared = "Bearer sample-authorization-only"
    private = "auth_token=sample-secret-token; other=not-forwarded; ct0=sample-xsrf"
    for owner, key, value in ((platform, "authorization", shared), (account, "cookie", private)):
        await credentials.change(owner, CredentialChange(
            revision=0, action="save", fields=[{"name": key, "value": value}],
        ), env.user.id)
    account = await load_account(account.id)
    account = await service.change_grants(account, GrantUpdate(auth_version=account.auth_version, grants=[grant]))
    assert (await api.available_accounts("twitter", env.user)).data[0]["scopes"] == [
        {"target": "twitter", "operation": "use_credentials"}
    ]
    binding = {"account_id": account.id, "account_target": "twitter", "account_operation": "use_credentials",
               "platforms": ["twitter"], "crawler_type": "keyword"}
    plan, run = await prepare_bound_run(env, binding, site="twitter", version=spec["version"], options=options)
    assert private not in plan.model_dump_json() and shared not in plan.model_dump_json()
    node = await ActionInstanceNodeModel.get("ni")
    assert select_collectors(node, plan.nodes[0].execution.config["component"]["collector_catalog"]) == run.collector_releases
    access = create_component_token("a", "ni", "run", **await runtime.account_token_options(run))
    # 从独立 SDK 环境或交付包加载客户端，不给后端添加运行依赖。
    sdk_root = root / "base_components_sdk"
    sdk = os.environ.get("CSI_TEST_SDK_WHEEL") or str(sdk_root)
    monkeypatch.setattr(sys, "path", [sdk, *sys.path, str(sdk_root / ".venv/Lib/site-packages"),
                                    *map(str, (sdk_root / ".venv/lib").glob("python*/site-packages"))])
    from csi_base_component_sdk.backend_client import BackendClient
    from csi_base_component_sdk.collector import context as sdk_context

    assert Path(sys.modules[BackendClient.__module__].__file__).is_relative_to(Path(sdk))
    backend = BackendClient("http://test/api/v1", "run")
    backend.set_token(access)
    backend.attempt = 1
    loop = asyncio.get_running_loop()
    collect = runpy.run_path(str(site / "collector.py"))["collect"]
    calls = []
    network = MagicMock()
    http = MagicMock()
    http.client.IncompleteRead = EOFError
    http.client.HTTPSConnection.return_value = network
    monkeypatch.setattr(sdk_context, "http", http)
    monkeypatch.setattr(sdk_context, "ssl", MagicMock())
    monkeypatch.setattr(sdk_context, "socket", SimpleNamespace(
        SOCK_STREAM=1, getaddrinfo=Mock(return_value=[(None, None, None, None, ("1.1.1.1", 443))]),
    ))
    responses = []
    url = next(key for key in samples if "SearchTimeline" in key)
    for code, content in [(200, entry["response"]) for entry in samples[url]] + [(302, {}), (429, {}), (401, {})]:
        response = MagicMock(status=code)
        response.__enter__.return_value = response
        response.read1.side_effect = [json.dumps(content).encode(), b""]
        response.getheader.side_effect = {"Retry-After": "60", "Location": "https://example.invalid"}.get
        responses.append(response)
    network.getresponse.side_effect = responses

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1/") as client:
        def sdk_transport(method, url, **kwargs):
            """仅凭据和状态走 CSI，其余请求必须在站点进程发出。"""
            endpoint = url.rsplit("/", 1)[-1]
            assert endpoint in ("credentials", "report") and not kwargs["allow_redirects"]
            assert kwargs["headers"]["Authorization"] == "Bearer " + access
            assert "sample-secret-token" not in str(kwargs["json"]) and shared not in str(kwargs["json"])
            calls.append(endpoint)
            future = asyncio.run_coroutine_threadsafe(client.request(
                method, url, headers=kwargs["headers"], json=kwargs["json"],
            ), loop)
            return future.result(10)

        monkeypatch.setattr(backend._session, "request", sdk_transport)

        def search():
            """以真实采集上下文发起新一轮搜索。"""
            ctx = sdk_context.CollectorContext(spec, options, {}, Mock(), credential_reader=backend.get_credentials,
                                              account_reporter=backend.report_account_status)
            ctx._interval = 0
            return list(collect(ctx))

        rows = await asyncio.to_thread(search)
        assert [row["post_type"] for row in rows] == ["original", "reply"]
        assert shared not in str(rows) and "sample-secret-token" not in str(rows)
        assert calls == ["credentials", "report"]
        assert network.request.call_count == 2
        for request, sample in zip(network.request.call_args_list, samples[url], strict=True):
            assert request.args == ("POST", url.removeprefix("https://x.com"))
            assert json.loads(request.kwargs["body"]) == sample["request"]
            headers = request.kwargs["headers"]
            assert headers["authorization"] == shared and headers["x-csrf-token"] == "sample-xsrf"
            assert headers["Cookie"] == "auth_token=sample-secret-token; ct0=sample-xsrf"
        current = await load_account(account.id)
        assert current.verified_targets == ["twitter"] and not current.identity_id
        with pytest.raises(ValueError, match="重定向"):
            await asyncio.to_thread(search)
        with pytest.raises(ValueError, match="429"):
            await asyncio.to_thread(search)
        current = await load_account(account.id)
        assert next_available(current, datetime.now(timezone.utc))
        await update_account(current, {"rate_limit.blocked_until": None, "rate_limit.cooldown_until": None})
        with pytest.raises(ValueError, match="401"):
            await asyncio.to_thread(search)
        current = await load_account(account.id)
        assert current.status == "EXPIRED" and service.can_confirm_recovery(current)
        assert not (await api.available_accounts("twitter", env.user)).data
        assert network.request.call_count == 5
        backend.close()


async def test_database_index_preflight(account_env):
    """在隔离测试库中为旧数据建立索引前列出冲突，避免输出平台身份。"""
    database = AccountModel.get_motor_collection().database
    await check_identity_index(database)
    # 使用独立集合模拟尚未建唯一索引的历史版本。
    collection = database.get_collection("previous_accounts")
    previous = SimpleNamespace(get_collection=lambda _: collection)
    await check_identity_index(previous)
    await collection.insert_many([
        {"_id": "before-1", "platform_id": "old", "is_deleted": False, "identity_id": "sensitive-value"},
        {"_id": "before-2", "platform_id": "old", "is_deleted": False, "identity_id": "sensitive-value"},
    ])
    with pytest.raises(RuntimeError) as duplicate:
        await check_identity_index(previous)
    assert "before-1" in str(duplicate.value) and "before-2" in str(duplicate.value)
    assert "sensitive-value" not in str(duplicate.value)
    await collection.update_one({"_id": "before-2"}, {"$set": {"is_deleted": True}})
    await check_identity_index(previous)


async def test_telegram_batch_replay_and_identity(account_env, monkeypatch, tmp_path):
    """用真实账号授权、执行计划和隔离库验证身份冻结、串行、漏回执重投及重复确认。"""
    from app.models.action.node import ActionNodeModel
    from app.schemas.action.sdk import SDKMessageRequest
    from app.service.action import messaging, telegram
    from hashlib import md5
    from app.service.action.compiler import BlueprintCompiler
    from app.models.action.blueprint import GraphModel
    from app.service.component.catalog import select_collectors

    db = AccountModel.get_motor_collection().database
    monkeypatch.setattr(telegram, "get_mongodb", lambda: db)
    monkeypatch.setattr(messaging, "get_mongodb", lambda: db)
    monkeypatch.setattr(ActionNodeModel, "_document_settings", ActionNodeModel._document_settings)
    await init_beanie(database=db, document_models=[ActionNodeModel])
    await telegram.sync_telegram_node()
    await telegram.sync_telegram_node()
    node = await ActionNodeModel.get(telegram.TELEGRAM_NODE_ID)
    assert node.builtin_key == "telegram.collect"
    platform = await PlatformModel.get("legacy")
    await platform.set({"spider_name": "telegram", "type": "message"})
    created = await api.create_account(AccountCreateRequest(platform_id="legacy", account_name="消息联调"), account_env.user)
    account = await load_account(created.data.id)
    await credentials.change(account, CredentialChange(
        revision=0, action="save", fields=[{"name": k, "value": v} for k, v in {
            "api_id": "1", "api_hash": "a" * 32, "session": SESSION,
        }.items()],
    ), account_env.user.id)
    account = await load_account(account.id)
    await service.change_grants(account, GrantUpdate(auth_version=account.auth_version, grants=[
        {"user_id": account_env.user.id, "target": "telegram", "operation": "use_credentials"},
    ]))
    binding = dict(account_id=account.id, account_target="telegram", account_operation="use_credentials",
                   platforms=["telegram"], telegram_mode="verify")
    plan, run = await prepare_bound_run(account_env, binding, site="telegram", version="1.0.2")
    plan.nodes[0].definition_id = node.id
    await ActionInstanceModel.get_motor_collection().update_one({"_id": "a"}, {"$set": {"execution_plan_snapshot": plan.model_dump()}})
    await ActionInstanceNodeModel.get_motor_collection().update_one({"_id": "ni"}, {"$set": {"definition_id": node.id}})
    identity = dict(action_id="a", node_instance_id="ni", component_run_id="run", component_id=COLLECTOR_COMPONENT_ID)
    grant = await runtime.account_token_options(run)
    claims = decode_component_token(create_component_token("a", "ni", "run", **grant))
    producer = ComponentContext(**identity, claims=claims, scopes=frozenset(claims["scope"]))
    assert "sdk:messaging" in producer.scopes

    async def exchange(operation, ctx=producer, **data):
        """模拟经过令牌验证的批次接口调用。"""
        command = SDKMessageRequest(operation=operation, data=data, attempt=1)
        return await messaging.exchange_batch(ctx, command)

    await exchange("open")
    await exchange("identity", user_id="42")
    await exchange("close")
    await exchange("open")
    with pytest.raises(ForbiddenException):
        await exchange("identity", user_id="43")
    await exchange("close")
    sink = ActionNodeModel(
        id="store", name="最终实体存储", type="storage", version="1", description="", inputs=[],
        execution={"driver": "component", "handler": "component.run"},
        related_components=[telegram.VERIFY_STORAGE_ID],
        handles=[dict(id=telegram.STORAGE_PORT, type="target", position="left", data_type="reference",
                      interface_type_id=telegram.STORAGE_PORT)],
    )
    cfg = dict(binding, telegram_mode="history", all_history=True, conversation_id="-1000000000456", max_messages=5)
    cfg.pop("platforms")
    graph = GraphModel(
        viewport={"x": 0, "y": 0, "zoom": 1},
        nodes=[dict(id=name, type=definition.type, position={"x": 0, "y": 0}, data={
            "definition_id": definition.id, "version": definition.version, "form_data": [], "instance_config": options,
        }) for name, definition, options in [("node", node, cfg), ("sink", sink, {})]],
        edges=[dict(id="stream", source="node", target="sink", sourceHandle=telegram.OUTPUT_PORT, targetHandle=telegram.STORAGE_PORT)],
    )
    release = {"component_id": telegram.VERIFY_STORAGE_ID, "version": "1.0.10", "sha256": "c" * 64, "environment": "b" * 64}
    releases = {"collector_telegram": {**run.collector_releases["telegram"], "capabilities": "default"},
                telegram.VERIFY_STORAGE_ID: release}
    definitions = {node.id: node, sink.id: sink}
    with pytest.raises(ValueError):
        BlueprintCompiler.compile(graph, definitions, "standalone", debug=True, local_releases=releases)
    graph.nodes[0].data.instance_config["output"] = "bypass"
    with pytest.raises(ValueError):
        BlueprintCompiler.compile(graph, definitions, "standalone", local_releases=releases)
    graph.nodes[0].data.instance_config.pop("output")
    plan = BlueprintCompiler.compile(graph, definitions, "standalone", local_releases=releases)
    await runtime.freeze_accounts(plan, account_env.user.id)
    await ActionInstanceModel.get_motor_collection().update_one({"_id": "a"}, {"$set": {"execution_plan_snapshot": plan.model_dump()}})
    await ActionInstanceNodeModel.get_motor_collection().update_one({"_id": "ni"}, {"$set": {"instance_config": plan.nodes[0].instance_config}})
    source = await ActionInstanceNodeModel.get("ni")
    assert select_collectors(source, {"telegram": releases["collector_telegram"]}) == run.collector_releases
    source.definition_id = "generic"
    source.inputs = {"platforms": SimpleNamespace(type="value", key="platforms", value=["telegram"])}
    with pytest.raises(ValueError):
        select_collectors(source, {"telegram": releases["collector_telegram"]})
    state = await exchange("open")
    assert state["revision"] == 0
    with pytest.raises(ForbiddenException):
        await exchange("stage", parts=[], cursor={}, revision=0)
    await exchange("identity", user_id="42")
    parts = [dict(schema="csi.messaging.v1", kind="user", part_key=f"user:telegram:user:{uid}", payload={
        "platform": "Telegram", "user_id": uid, "source_id": "telegram:user:" + uid,
        "entity_type": "user", "uuid": md5(f"user:telegram:{uid}".encode()).hexdigest(),
        "display_name": "测试", "crawled_at": "2026-02-01T00:00:00+00:00",
    }) for uid in ["12", "13"]]
    with pytest.raises(BadRequestException, match="可见依据"):
        await exchange("stage", parts=parts, cursor={"high": 106, "before": 104}, revision=0)
    for uid, seq in [("12", 106), ("13", 104)]:
        src = f"telegram:{cfg['conversation_id']}:{seq}"
        parts.append(dict(schema="csi.messaging.v1", kind="message", part_key="message:" + src, payload={
            "platform": "Telegram", "conversation_id": cfg["conversation_id"], "source_id": src,
            "entity_type": "message", "spider_name": "telegram", "data_version": 1,
            "record_type": "message", "sequence": seq, "message_id": str(seq), "message_type": "text",
            "uuid": md5(("message:" + src).encode()).hexdigest(), "clean_content": "隔离样本",
            "sender_id": uid, "sender_type": "user", "publish_at": "2026-01-01T00:00:00+00:00",
            "crawled_at": "2026-02-01T00:00:00+00:00",
        }))
    staged = await exchange("stage", parts=parts, cursor={"high": 106, "before": 104}, revision=0)
    await exchange("close")
    await ActionInstanceNodeModel(
        id="si", node_id="sink", action_id="a", definition_id=sink.id, status="running",
        definition_snapshot={}, execution_spec_snapshot=plan.nodes[1].execution, configs=[],
    ).insert()
    writer = ComponentRunModel(
        id="writer", action_id="a", node_instance_id="si", component_id=telegram.VERIFY_STORAGE_ID, status="running",
        local_release=release, execution_backend=LOCAL_BACKEND, lease_expires_at=datetime.now() + timedelta(minutes=2),
    )
    await writer.insert()
    target = SimpleNamespace(action_id="a", component_run_id=writer.id, node_instance_id="si")
    keys = list((await db.message_sync.find_one({}))["pending"]["parts"])
    page = staged["page"]
    with pytest.raises(ForbiddenException):
        await exchange("commit", target, page=page, keys=keys)
    with pytest.raises(ForbiddenException):
        await exchange("prepare", producer, page=page, keys=keys)
    await exchange("prepare", target, page=page, keys=keys[:-1])
    receipt = await exchange("commit", target, page=page, keys=keys[:-1])
    assert receipt["remaining"] == 1
    resumed = await exchange("open")
    assert len(resumed["pending"]) == 1 and resumed["cursor"] == {}
    await exchange("close")
    await exchange("prepare", target, page=page, keys=keys[-1:])
    assert (await exchange("commit", target, page=page, keys=keys[-1:]))["committed"]
    assert (await exchange("commit", target, page=page, keys=keys))["duplicate"]
    assert await db.external_users.count_documents({}) == 2
    assert (await exchange("open"))["cursor"]["before"] == 104
    await exchange("close")

    # 固定模拟时钟，隔离调度入口只派发到本测试的已授权运行，始终不连接平台。
    from app.models.action.schedule import ActionScheduleModel
    from app.service.action.schedule import ActionScheduleService
    from test_action_schedule import _patch_schedule_lock, _schedule

    slot = datetime(2026, 7, 20, 1, tzinfo=timezone.utc)
    schedule = _schedule(blueprint_id="bp", initiator_user_id=account_env.user.id)
    actions = ActionInstanceModel.get_motor_collection()
    graph.nodes[0].data.instance_config = dict(cfg, telegram_mode="incremental", all_history=False, max_messages=3)
    dispatched = []

    async def dispatch(blueprint_id, params, **kwargs):
        """用隔离执行计划模拟正常派发，回传系统调度器生成的任务令牌。"""
        assert kwargs["request_start"] and not kwargs["debug"] and not params and blueprint_id == "bp"
        frozen = BlueprintCompiler.compile(graph, definitions, "standalone", local_releases=releases)
        await runtime.freeze_accounts(frozen, kwargs["initiator_user_id"])
        key = "scheduled-" + str(len(dispatched))
        original = await actions.find_one({"_id": "a"})
        await actions.insert_one({**original, "_id": key, "execution_plan_snapshot": frozen.model_dump(),
                                  "schedule_id": schedule.id, "trigger_key": kwargs["trigger_key"]})
        for nid, rid in [("ni", "run"), ("si", "writer")]:
            node_data = await db.action_instance_nodes.find_one({"_id": nid})
            if nid == "ni":
                node_data["instance_config"] = frozen.nodes[0].instance_config
            await db.action_instance_nodes.insert_one({**node_data, "_id": key + nid, "action_id": key})
            run_data = await db.component_runs.find_one({"_id": rid})
            await db.component_runs.insert_one({**run_data, "_id": key + rid, "action_id": key, "node_instance_id": key + nid})
        dispatched.append(kwargs["trigger_key"])
        return True, key

    with monkeypatch.context() as local:
        _patch_schedule_lock(local)
        local.setattr(ActionScheduleModel, "find_one", AsyncMock(return_value=schedule))
        local.setattr(ActionBlueprintModel, "find_one", AsyncMock(return_value=SimpleNamespace(is_template=False)))
        local.setattr("app.service.action.schedule.ActionInstanceService.init", dispatch)
        for n, numbers in enumerate(([112, 111, 110], [109, 108, 107], [], [113])):
            due = slot + timedelta(hours=n)
            key = await ActionScheduleService.trigger_due_schedule(schedule.id, due)
            assert key == f"scheduled-{n}"
            assert await ActionScheduleService.trigger_due_schedule(schedule.id, due) is None
            claims = decode_component_token(create_component_token(key, key + "ni", key + "run", **grant))
            current = ComponentContext(action_id=key, node_instance_id=key + "ni", component_run_id=key + "run",
                                       component_id=COLLECTOR_COMPONENT_ID, claims=claims, scopes=frozenset(claims["scope"]))
            sink_ctx = SimpleNamespace(action_id=key, component_run_id=key + "writer", node_instance_id=key + "si")
            state = await exchange("open", current)
            assert state["cursor"]["low"] == (112 if n == 3 else 106)
            if n in (1, 2):
                assert state["cursor"]["before"] == 110 and state["cursor"]["high"] == 112
            if not numbers:
                assert [p["payload"]["sequence"] for p in state["pending"]] == [107]
                assert state["pending"][0]["event_key"] == page + ":" + keys[-1]
                await exchange("close", current)
                keys = keys[-1:]
                assert (await exchange("prepare", sink_ctx, page=page, keys=keys))["prepared"] == 1
            else:
                await exchange("identity", current, user_id="42")
                rows = []
                for seq in numbers:
                    src = f"telegram:{cfg['conversation_id']}:{seq}"
                    doc = dict(parts[-1]["payload"], sequence=seq, message_id=str(seq), source_id=src,
                               uuid=md5(("message:" + src).encode()).hexdigest())
                    rows.append(dict(parts[-1], payload=doc, part_key="message:" + src))
                cursor = [{"low": 106, "high": 112, "before": 110, "done": False}, {"low": 112},
                          {"low": 113}][state["revision"]]
                page = (await exchange("stage", current, parts=rows, cursor=cursor, revision=state["revision"]))["page"]
                await exchange("close", current)
                stored = await db.message_sync.find_one({"mode": "incremental"})
                keys = list(stored["pending"]["parts"])
                await exchange("prepare", sink_ctx, page=page, keys=keys)
            if n == 1:
                assert (await exchange("commit", sink_ctx, page=page, keys=keys[:2]))["remaining"] == 1
                await actions.update_one({"_id": key}, {"$set": {"status": "paused"}})
                with pytest.raises(ForbiddenException):
                    await exchange("commit", sink_ctx, page=page, keys=keys[-1:])
                with pytest.raises(ForbiddenException):
                    await exchange("open", current)
                await actions.update_one({"_id": key}, {"$set": {"status": "running"}})
                assert len((await exchange("open", current))["pending"]) == 1
                await exchange("close", current)
                await actions.update_one({"_id": key}, {"$set": {"status": "stopped"}})
                with pytest.raises(ForbiddenException):
                    await exchange("open", current)
                continue
            assert (await exchange("commit", sink_ctx, page=page, keys=keys))["committed"]
            stored = await db.message_sync.find_one({"mode": "incremental"})
            assert "pending" not in stored and stored["cursor"] == cursor
            await actions.update_one({"_id": key}, {"$set": {"status": "completed"}})
        assert len(set(dispatched)) == len(dispatched) == 4
        previous = await db.component_runs.find_one({"_id": "scheduled-1run"})
        assert previous["telegram_sync"]["pending"] == 1 and previous["telegram_sync"]["persisted"] == 2
    saved_history = await db.message_sync.find_one({"mode": "history"})
    assert saved_history["cursor"]["high"] == 106
    assert [(row["items"], row["messages"]) for row in saved_history["receipt_samples"]] == [(4, 2)]
    assert [row["messages"] for row in stored["receipt_samples"]] == [3, 3, 1]
    assert not await db.message_accounts.count_documents({"run": {"$exists": True}})

    # 按同一账号切到无出边的补采节点，保持原来的同步页和回执。
    import json
    from app.core.config import settings
    from app.service.component.catalog import check_action_platform
    from app.service.files import graph as files, ingest, telegram_media
    from app.service.files.policy import FileSettings, Policy, digest

    baseline = await db.message_sync.find({}).to_list(None)
    profile = tmp_path / "test-profile.json"
    profile.write_text(json.dumps({
        "protocol": files.PROTOCOL, "environment": "b" * 64, "telegram_media": "a" * 64, "components": {},
        "binding": digest([settings.COS_ENDPOINT.rstrip("/"), settings.COS_BUCKET_NAME]),
    }))
    storage = Policy.from_config(FileSettings(_env_file=None, sdk_mode="shadow", catalog_read=True,
                                             sdk_revisions="*", sdk_release_file=str(profile), telegram_media=True,
                                             upload_bucket="private-test"))
    monkeypatch.setattr(files, "policy", lambda: storage)
    monkeypatch.setattr(ingest, "policy", lambda: storage)
    monkeypatch.setattr(telegram_media, "policy", lambda: storage)
    monkeypatch.setattr(telegram_media, "get_mongodb", lambda: db)
    monkeypatch.setattr(telegram_media, "get_es", lambda: None)
    graph.nodes = graph.nodes[:1]
    graph.edges = []
    graph.nodes[0].data.instance_config = dict(cfg, telegram_mode="media_backfill", all_history=False,
                                               media_ids=["106"], media_enabled=True, media_types=["image"])
    preview = BlueprintCompiler.compile(graph, definitions, "standalone")
    assert "files" not in preview.nodes[0].execution.config["component"]
    plan = BlueprintCompiler.compile(graph, definitions, "standalone", local_releases=releases)
    await runtime.freeze_accounts(plan, account_env.user.id)
    check_action_platform(plan)
    altered = plan.model_copy(deep=True)
    altered.nodes[0].instance_config["media_ids"] = ["100"]
    with pytest.raises(ValueError):
        check_action_platform(altered)
    run.file_access = plan.nodes[0].execution.config["component"]["files"]
    await run.save()
    await ActionInstanceModel.get_motor_collection().update_one({"_id": "a"}, {"$set": {"execution_plan_snapshot": plan.model_dump()}})
    await ActionInstanceNodeModel.get_motor_collection().update_one({"_id": "ni"}, {"$set": {"instance_config": plan.nodes[0].instance_config}})
    claims = decode_component_token(create_component_token("a", "ni", "run", **grant, **files.file_token_options(run)))
    preview_ctx = ComponentContext(**identity, claims=claims, scopes=frozenset(claims["scope"]))
    assert "sdk:files:telegram" in preview_ctx.scopes and "sdk:files:register" not in preview_ctx.scopes
    assert await exchange("open", preview_ctx) == {"media": True}
    with pytest.raises(ForbiddenException):
        await telegram_media.MediaIngest.open(preview_ctx, run)
    await exchange("identity", preview_ctx, user_id="42")
    assert await ingest.authorize(preview_ctx, 1, "candidates")
    assert (await telegram_media.MediaIngest.open(preview_ctx, run)).scope
    for attempt, operation in [(2, "candidates"), (1, "upload"), (1, "register"), (1, "commit")]:
        with pytest.raises(ForbiddenException):
            await ingest.authorize(preview_ctx, attempt, operation)
    with pytest.raises(ForbiddenException):
        await exchange("stage", preview_ctx, parts=[], revision=0, cursor={})
    await exchange("close", preview_ctx)
    with pytest.raises(ForbiddenException):
        await telegram_media.MediaIngest.open(preview_ctx, run)
    await db.message_sources.update_one({}, {"$set": {"user_id": "43"}})
    with pytest.raises(BadRequestException, match="原采集账号"):
        await exchange("open", preview_ctx)
    assert baseline == await db.message_sync.find({}).to_list(None)
    assert not await db.message_accounts.count_documents({"run": "run"})
