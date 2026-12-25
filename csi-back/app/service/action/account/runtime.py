"""行动冻结账号范围与组件调用时的二次授权。"""

from datetime import datetime, timezone
from typing import TYPE_CHECKING

from app.core.exceptions import ApiException, ForbiddenException
from app.db.mongodb import get_mongodb
from app.models.action.accounts import AccountModel
from app.models.action.action import ActionInstanceModel, ActionInstanceNodeModel
from app.models.action.component_run import ComponentRunModel
from app.models.auth.user import UserModel
from app.schemas.action.accounts import AccountBinding, next_available, utc
from app.schemas.action.execution import BlueprintExecutionPlan
from app.schemas.action.sdk import SDKAccountRequest, SDKAccountReportRequest
from app.schemas.constants import COLLECTOR_COMPONENT_ID, LOCAL_BACKEND
from app.service.action.account.credentials import collector_credentials, resolve
from app.service.action.account.providers import ProviderFailure, get_provider
from app.service.action.account.repository import load_account, update_account
from app.service.action.account.scheduler import READ_REQUESTS, failure_changes, verify_available
from app.service.action.account.service import REPORT_ONLY, USE_CREDENTIALS, feedback_site, granted_scopes
from app.service.action.telegram import TELEGRAM_NODE_ID, VERIFY_STORAGE_ID
from app.service.component.catalog import validate_site_release
from app.utils import status_codes

if TYPE_CHECKING:
    from app.dependencies.auth import ComponentContext


def account_attempt(run: ComponentRunModel) -> int | None:
    """仅向已接入的单站点采集器授予本轮账号调用能力。"""
    if getattr(run, "component_id", None) != COLLECTOR_COMPONENT_ID or run.execution_backend != LOCAL_BACKEND:
        return None
    sites = getattr(run, "collector_releases", {})
    if len(sites) == 1:
        return run.attempt
    return None


async def account_token_options(run: ComponentRunModel) -> dict:
    """发证与续签都按绑定区分状态反馈和凭据读取，不向普通组件签发账号能力。"""
    if getattr(run, "component_id", None) == VERIFY_STORAGE_ID and run.execution_backend == LOCAL_BACKEND:
        return {"message_attempt": run.attempt}
    attempt = account_attempt(run)
    if attempt is None:
        return {}
    node = await ActionInstanceNodeModel.get_motor_collection().find_one(
        {"_id": run.node_instance_id, "action_id": run.action_id, "instance_config.account_id": {"$type": "string"}},
        {"instance_config.account_operation": 1, "instance_config._account_version": 1},
    )
    config = (node or {}).get("instance_config", {})
    if "_account_version" not in config:
        return {}
    options = {"account_attempt": attempt, "account_report_only": config.get("account_operation") != USE_CREDENTIALS}
    if "telegram" in run.collector_releases and not options["account_report_only"]:
        options["message_attempt"] = attempt
    return options


async def authorized_account(binding: AccountBinding, user_id: str | None) -> AccountModel:
    """执行身份、操作和目标均从已保存的信息复核，缺少任一项即拒绝。"""
    denied = ForbiddenException("当前执行人无权使用指定的采集账号、目标或操作")
    if not user_id:
        raise denied
    user = await UserModel.find_one({"_id": user_id, "is_deleted": False, "enabled": True})
    if not user or (user.expired_at and utc(user.expired_at) <= datetime.now(timezone.utc)):
        raise denied
    account = await load_account(binding.account_id)
    scope = {"target": binding.account_target, "operation": binding.account_operation}
    if scope not in await granted_scopes(account, user):
        raise denied
    if not account.enabled or account.logout_started_at or account.logout_unconfirmed:
        raise denied
    if binding.account_operation in (REPORT_ONLY, USE_CREDENTIALS):
        if await feedback_site(account) != binding.account_target:
            raise denied
    elif binding.account_operation not in get_provider(account.platform_id).operations:
        raise denied
    return account


async def freeze_accounts(plan: BlueprintExecutionPlan, user_id: str | None) -> None:
    """生成新行动时由服务端写入授权版本，重试时仍须复核当前权限。"""
    for node in plan.nodes:
        config = node.instance_config
        if "account_id" not in config or COLLECTOR_COMPONENT_ID not in node.execution.config.get("component", {}).get("component_ids", []):
            continue
        binding = AccountBinding.model_validate(config)
        account = await authorized_account(binding, user_id)
        sites = config.get("platforms")
        if isinstance(sites, dict):
            sites = sites.get("value")
        if isinstance(sites, str):
            sites = sites.split(",")
        direct = binding.account_operation in (REPORT_ONLY, USE_CREDENTIALS)
        site = binding.account_target if direct else get_provider(account.platform_id).site
        if direct and (account.status != "ACTIVE" or not sites):
            raise ForbiddenException("账号不可用或未指定采集站点")
        if sites and (not isinstance(sites, list) or {str(item).strip() for item in sites} != {site}):
            raise ForbiddenException("采集账号仅可绑定所属的单个站点")
        config["_account_version"] = account.auth_version
        config.pop("_credential_versions", None)
        if binding.account_operation == USE_CREDENTIALS:
            config["_credential_versions"] = (await collector_credentials(account, site)).versions
        elif not direct:
            bundle = await resolve(account, get_provider(account.platform_id))
            if bundle.versions:
                config["_credential_versions"] = bundle.versions


async def account_waiting(action: ActionInstanceModel, node_instance_id: str) -> bool:
    """跳过冷却或正在占用的采集节点，保留原队列位置，不占用执行槽。

    Args:
        action: 现有调度器正在尝试派发的行动。
        node_instance_id: 组件所属节点的实例 ID。
    """
    plan = getattr(action, "execution_plan_snapshot", None)
    if not plan or not any("account_id" in node.instance_config for node in plan.nodes):
        return False
    row = await ActionInstanceNodeModel.get_motor_collection().find_one(
        {"_id": node_instance_id, "action_id": action.id}, {"node_id": 1},
    )
    if not row:
        return False
    frozen = next((item for item in plan.nodes if item.id == row["node_id"]), None)
    if not frozen or "account_id" not in frozen.instance_config:
        return False
    account = await AccountModel.find_one({
        "_id": frozen.instance_config["account_id"], "is_deleted": False, "enabled": True,
        "auth_version": frozen.instance_config.get("_account_version"),
    })
    if not account:
        return False
    if frozen.definition_id == TELEGRAM_NODE_ID and await get_mongodb().message_accounts.find_one(
        {"_id": account.id, "lease_until": {"$gt": datetime.now(timezone.utc)}}, {"_id": 1},
    ):
        return True
    single = frozen.instance_config.get("account_operation") in (REPORT_ONLY, USE_CREDENTIALS)
    return account.scheduler.is_busy or next_available(
        account, datetime.now(timezone.utc), requests=1 if single else READ_REQUESTS,
    ) is not None


async def check_run(
    context: "ComponentContext", data: SDKAccountRequest,
) -> tuple[AccountModel, AccountBinding, dict]:
    """读取凭据或接收反馈前验证运行租约、冻结制品与账号授权。

    Args:
        context: 已验证组件凭证中的运行身份。
        data: SDK 只能声明站点、执行次数、反馈事实。
    """
    denied = ForbiddenException("采集运行已失效或超出冻结的账号范围")
    reporting = isinstance(data, SDKAccountReportRequest)
    scope = "sdk:account:report" if reporting else "sdk:account:credentials"
    if context.claims.get("account_attempt") != data.attempt or scope not in context.scopes:
        raise denied
    run = await ComponentRunModel.find_one({
        "_id": context.component_run_id, "node_instance_id": context.node_instance_id,
        "action_id": context.action_id, "attempt": data.attempt, "status": "running",
        "cancel_requested": {"$ne": True}, "lease_expires_at": {"$gt": datetime.now()},
    })
    if not run or account_attempt(run) != data.attempt or data.site not in run.collector_releases:
        raise denied
    node = await ActionInstanceNodeModel.find_one({
        "_id": context.node_instance_id, "action_id": context.action_id,
        "status": "running", "finalization_claimed": {"$ne": True},
    })
    action = await ActionInstanceModel.find_one({"_id": context.action_id, "is_deleted": False, "status": "running"})
    if reporting and run.started_at and data.observed_at_us < int(run.started_at.timestamp() * 1_000_000):
        raise denied
    if not node or not action:
        raise denied
    frozen = next((item for item in action.execution_plan_snapshot.nodes
                   if item.id == node.node_id and item.definition_id == node.definition_id), None)
    if not frozen:
        raise denied
    component = frozen.execution.config.get("component", {})
    if data.site == "telegram" and frozen.definition_id != TELEGRAM_NODE_ID:
        raise denied
    release = component.get("collector_catalog", {}).get(data.site)
    if COLLECTOR_COMPONENT_ID not in component.get("component_ids", []):
        raise denied
    try:
        validate_site_release(data.site, release)
        binding = AccountBinding.model_validate(frozen.instance_config)
    except ValueError:
        raise denied from None
    if {key: value for key, value in release.items() if key != "capabilities"} != run.collector_releases[data.site]:
        raise denied
    account = await authorized_account(binding, action.initiator_user_id)
    if not reporting and binding.account_operation != USE_CREDENTIALS:
        raise denied
    if binding.account_operation in (REPORT_ONLY, USE_CREDENTIALS):
        if binding.account_target != data.site:
            raise denied
    elif get_provider(account.platform_id).site != data.site:
        raise denied
    version = frozen.instance_config.get("_account_version")
    if version != account.auth_version:
        # 仅允许上次已落库、导致版本失效的反馈重试取得相同回执。
        previous = account.meta.get("last_account_report", {})
        if not (reporting and version == account.auth_version - 1
                and previous.get("invalidated") and previous.get("version") == version
                and previous.get("run") == run.id and previous.get("event") == data.model_dump()):
            raise denied
    return account, binding, frozen.instance_config


async def get_credentials(context: "ComponentContext", data: SDKAccountRequest) -> dict[str, dict[str, str]]:
    """仅向当前采集任务交付所属平台和已绑定账号的手动凭据。"""
    account, _, config = await check_run(context, data)
    if account.status != "ACTIVE" or account.session_integrity_error:
        raise ApiException(status_codes.ACCOUNT_LOGIN_REQUIRED, "账号状态异常，请先核验")
    if account.scheduler.is_busy:
        raise ApiException(status_codes.ACCOUNT_BUSY, "账号正在使用", {"retry_seconds": 2})
    verify_available(account, datetime.now(timezone.utc), purpose="feedback")
    bundle = await collector_credentials(account, data.site)
    if bundle.versions != config.get("_credential_versions"):
        raise ForbiddenException("凭据已变更，请重新发起行动")
    return {"application": bundle.application, "account": bundle.account}


async def report_account_status(context: "ComponentContext", data: SDKAccountReportRequest) -> dict:
    """校验运行归属，将去重依据、账号变更和告警待投递记录原子写入。

    Args:
        context: 已验证的当前组件凭证。
        data: 不含账号标识或认证材料的状态事件。
    """
    for attempt in range(3):
        account, binding, _ = await check_run(context, data)
        previous = account.meta.get("last_account_report", {})
        event = data.model_dump()
        last = previous.get("event", {})
        if last.get("event_id") == data.event_id:
            if previous.get("run") == context.component_run_id and last == event:
                return {"event_id": data.event_id, "applied": False}
            raise ApiException(status_codes.CONFLICT_STATE, "账号反馈标识已使用")
        now = datetime.now(timezone.utc)
        age = int(now.timestamp() * 1_000_000) - data.observed_at_us
        if (not -5_000_000 <= age <= 300_000_000
                or data.observed_at_us <= last.get("observed_at_us", 0)
                or (account.last_checked_at and data.observed_at_us < int(utc(account.last_checked_at).timestamp() * 1_000_000))):
            raise ApiException(status_codes.CONFLICT_STATE, "账号反馈已过期或顺序无效")
        if account.scheduler.is_busy:
            raise ApiException(status_codes.ACCOUNT_BUSY, "账号正在使用，暂不能接收状态反馈")
        if (account.status != "ACTIVE" or account.session_integrity_error
                or (account.challenge_expires_at and utc(account.challenge_expires_at) > now)):
            raise ApiException(status_codes.ACCOUNT_LOGIN_REQUIRED, "当前账号需要人工核验")
        target = binding.account_target
        if data.status == "success":
            # 访问成功只能证明本次连接及目标可用，不能恢复登录或解除平台等待。
            changes = {
                "proxy_failure_count": 0,
                "verified_targets": sorted(set(account.verified_targets) | {target}),
                "lost_targets": [item for item in account.lost_targets if item != target],
            }
        else:
            failure = ProviderFailure(data.status, seconds=data.retry_after or 0)
            changes = failure_changes(account, failure, target, now)
        invalidated = "status" in changes
        changes["meta.last_account_report"] = {
            "run": context.component_run_id, "event": event,
            "version": account.auth_version, "invalidated": invalidated, "direct": binding.account_operation in (REPORT_ONLY, USE_CREDENTIALS),
        }
        try:
            await update_account(account, changes, invalidate=invalidated, now=now,
                                 guard={"scheduler.is_busy": {"$ne": True}})
        except ApiException as exc:
            if exc.code == status_codes.CONFLICT_STATE and attempt < 2:
                continue
            raise
        return {"event_id": data.event_id, "applied": True}
