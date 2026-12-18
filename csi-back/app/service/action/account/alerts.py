"""采集账号告警源、预置规则与投递补偿。"""

import asyncio
from datetime import datetime, timezone
from math import ceil, floor
from urllib.parse import quote

from loguru import logger
from pymongo.errors import DuplicateKeyError

from app.models.action.accounts import AccountModel
from app.models.alert.rule import AlertRuleModel
from app.schemas.action.accounts import utc
from app.schemas.alert.observation import AlertObservation, AlertObservationPage
from app.schemas.alert.rule import AlertRuleCreateRequest
from app.schemas.alert.source import AlertFieldDescriptor, AlertSourceDescriptor
from app.service.alert.observation_inbox import AlertObservationInboxService
from app.service.alert.rule_service import AlertRuleService
from app.utils.id_lib import generate_id

SOURCE = "action.account"
# 字段键同时作为事件聚合键；布尔项恢复到 false，数值项恢复到 0。
PRESETS = {
    "reauth_required": ("登录失效", "error", True),
    "risk_active": ("平台风控", "warning", True),
    "banned": ("账号封禁", "critical", True),
    "session_integrity_error": ("身份或会话校验失败", "critical", True),
    "cooldown_remaining_seconds": ("长时间限流", "warning", 900),
    "lease_overdue_seconds": ("账号占用超时", "error", 60),
    "proxy_failure_count": ("代理连接连续失败", "warning", 3),
    "lost_target_count": ("已授权目标失去访问权", "warning", 1),
    "logout_unconfirmed": ("远端注销待确认", "error", True),
}
MODES = ["realtime", "interval", "hybrid"]


def account_values(data: dict, now: datetime) -> dict[str, bool | int]:
    """仅使用本地投影计算告警，时间边界按秒向安全方向取整。

    Args:
        data: 账号本地状态，包含限流、租约和异常摘要。
        now: 当前 UTC 时间。
    """
    status = data.get("status")
    lease = data.get("scheduler") or {}
    blocked = utc((data.get("rate_limit") or {}).get("blocked_until"))
    expires = utc(lease.get("lease_expires_at")) if lease.get("is_busy") else None
    session_end = utc((data.get("auth_session") or {}).get("expired_at"))
    return {
        "reauth_required": status in ("EXPIRED", "INVALID_PWD") or bool(session_end and session_end <= now),
        "risk_active": status in ("RISK", "CAPTCHA"),
        "banned": status == "BANNED",
        "session_integrity_error": bool(data.get("session_integrity_error")),
        "cooldown_remaining_seconds": max(0, ceil((blocked - now).total_seconds())) if blocked else 0,
        "lease_overdue_seconds": max(0, floor((now - expires).total_seconds())) if expires else 0,
        "proxy_failure_count": data.get("proxy_failure_count", 0),
        "lost_target_count": len(data.get("lost_targets") or []),
        "logout_unconfirmed": bool(data.get("logout_unconfirmed")),
    }


def observation(account_id: str, key: str, value: bool | int, at: datetime, version: int) -> AlertObservation:
    """生成不含用户标识、会话材料和目标明细的稳定观测。"""
    event = f"{SOURCE}:{account_id}:{key}:{version}:{value}"
    return AlertObservation(
        observation_id=generate_id(event),
        source_event_id=event,
        ordering_key=f"{version:020d}:{at.timestamp():020.3f}",
        source_key=SOURCE,
        resource_type="action_account",
        resource_id=account_id,
        resource_name=f"采集账号 · {account_id[-6:]}",
        resource_url=f"/action/resource-config?tab=accounts&account_id={quote(account_id, safe='')}",
        field_key=key,
        signal_key=key,
        value_type="boolean" if isinstance(value, bool) else "number",
        value=value,
        observed_at=at,
    )


async def flush_pending(account_id: str, pending: list[dict]) -> None:
    """按写入顺序投递账号状态变更，仅在收件箱确认后移除。"""
    if not pending:
        return
    try:
        for item in pending:
            event = AlertObservation.model_validate(item)
            await AlertObservationInboxService.publish(event)
            await AccountModel.get_motor_collection().update_one(
                {"_id": account_id},
                {"$pull": {"alert_pending": {"observation_id": event.observation_id}}},
            )
    except Exception:
        logger.warning("采集账号告警待补发，账号尾号 {}", account_id[-6:])


class AccountAlertSource:
    """复用行动系统下的采集账号资源及现有告警引擎。"""

    def describe(self) -> AlertSourceDescriptor:
        """声明规则可用的字段、单位和检测能力。"""
        fields = []
        for key, (label, _, threshold) in PRESETS.items():
            boolean = isinstance(threshold, bool)
            fields.append(AlertFieldDescriptor(
                field_key=key, field_name=label, signal_key=key,
                value_type="boolean" if boolean else "number",
                unit="秒" if key.endswith("_seconds") else None,
                supported_operators=["eq", "ne"] if boolean else ["eq", "ne", "gt", "gte", "lt", "lte"],
                supported_evaluation_modes=MODES,
                default_interval_seconds=60 if key == "lease_overdue_seconds" else 300,
            ))
        return AlertSourceDescriptor(
            source_key=SOURCE, module_key="action", module_name="行动系统",
            resource_type="action_account", resource_name="采集账号",
            fields=fields, supported_evaluation_modes=MODES,
        )

    async def iter_observations(self, *, field_key: str, active_from: datetime, cursor: str | None, limit: int) -> AlertObservationPage:
        """按稳定 ID 分页，只读取最小观测字段，禁止访问远端平台。"""
        if field_key not in PRESETS:
            raise ValueError("未知账号观测字段")
        query = {"is_deleted": False}
        if cursor:
            query["_id"] = {"$gt": cursor}
        projection = dict.fromkeys((
            "status", "updated_at", "auth_session.expired_at", "scheduler.is_busy",
            "scheduler.lease_expires_at", "rate_limit.blocked_until", "session_integrity_error",
            "proxy_failure_count", "logout_unconfirmed", "alert_state",
        ), 1)
        projection["lost_target_count"] = {"$size": {"$ifNull": ["$lost_targets", []]}}
        rows = await AccountModel.get_motor_collection().find(query, projection).sort("_id", 1).limit(limit).to_list(limit)
        now = datetime.now(timezone.utc)
        items = []
        for row in rows:
            state = row.get("alert_state", {}).get(field_key, {})
            try:
                value = account_values(row, now)[field_key]
                # 旧记录的更新时间可能是本地时间，不能排在之后的真实事件前面。
                at = min(utc(state.get("at") or row.get("updated_at")) or now, now)
            except ValueError:
                # 异常记录不产生虚假的恢复观测，也不能阻塞同一页的其他账号。
                logger.warning("采集账号时间格式异常，跳过本次观测，账号尾号 {}", row["_id"][-6:])
                continue
            if field_key == "lost_target_count":
                value = row["lost_target_count"]
            if field_key.endswith("_seconds") or (field_key == "reauth_required" and (row.get("auth_session") or {}).get("expired_at")):
                if value != state.get("value", False):
                    at = now
            if at >= utc(active_from):
                items.append(observation(row["_id"], field_key, value, at, state.get("version", 0)))
        return AlertObservationPage(items=items, next_cursor=rows[-1]["_id"] if len(rows) == limit else None)


async def ensure_account_rules() -> None:
    """使用稳定标识初始化规则，保留同键规则的编辑、停用及删除记录。"""
    service = AlertRuleService()
    for key, (label, severity, threshold) in PRESETS.items():
        preset_id = generate_id(f"{SOURCE}:preset:v1:{key}")
        if await AlertRuleModel.get(preset_id) is not None:
            continue
        boolean = isinstance(threshold, bool)
        payload = AlertRuleCreateRequest(
            name=f"采集账号 · {label}", source_key=SOURCE, field_key=key, severity=severity,
            evaluation_mode="hybrid", interval_seconds=60 if key == "lease_overdue_seconds" else 300,
            initial_evaluation_policy="include_existing",
            trigger_expression={"conditions": [{"field_key": key, "operator": "eq" if boolean else "gte", "value": {"value": threshold}}]},
            recovery_expression={"conditions": [{"field_key": key, "operator": "eq", "value": {"value": False if boolean else 0}}]},
        )
        try:
            await service.create(payload, preset_id=preset_id)
        except DuplicateKeyError:
            if await AlertRuleModel.get(preset_id) is None:
                raise


async def retry_observations(stop: asyncio.Event) -> None:
    """由现有告警进程补发未送达的账号事件，独立于规则启停。"""
    while not stop.is_set():
        try:
            rows = AccountModel.get_motor_collection().find(
                {"alert_pending.0": {"$exists": True}}, {"alert_pending": 1},
            ).sort("_id", 1)
            async for row in rows:
                if stop.is_set():
                    return
                await flush_pending(row["_id"], row["alert_pending"])
        except Exception:
            logger.warning("采集账号告警补偿暂时不可用")
        try:
            await asyncio.wait_for(stop.wait(), timeout=30)
        except TimeoutError:
            continue
