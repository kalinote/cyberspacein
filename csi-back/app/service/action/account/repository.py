"""采集账号局部更新、授权失效及告警观测的原子写入。"""

from datetime import datetime, timezone
from typing import Any

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.core.exceptions import ApiException
from app.models.action.accounts import AccountModel
from app.service.action.account.alerts import account_values, flush_pending, observation
from app.utils import status_codes


async def load_account(account_id: str) -> AccountModel:
    """按稳定 ID 加载未删除的账号。"""
    account = await AccountModel.find_one({"_id": account_id, "is_deleted": False})
    if account is None:
        raise ApiException(status_codes.NOT_FOUND_ACCOUNT, "账号不存在或已删除")
    return account


async def update_account(
    account: AccountModel, changes: dict[str, Any], *, invalidate: bool = False,
    guard: dict | None = None, now: datetime | None = None,
) -> AccountModel:
    """用账号版本和可选租约条件更新本次涉及的字段。

    Args:
        account: 校验过的原始账号快照。
        changes: 服务端白名单生成的 MongoDB 点路径更新。
        invalidate: 是否同时撤销旧授权和进行中的挑战。
        guard: 租约和授权等额外写入条件。
        now: 本次观测的 UTC 时间。
    """
    now = now or datetime.now(timezone.utc)
    version = account.revision + 1
    updates = {**changes, "revision": version, "updated_at": now}
    if invalidate:
        updates.update(auth_version=account.auth_version + 1, challenge_hash=None, challenge_expires_at=None)

    data = account.model_dump(exclude={"alert_pending", "credentials", "meta", "grants"})
    previous = account_values(data, now)
    for path, value in updates.items():
        parent = data
        parts = path.split(".")
        for part in parts[:-1]:
            parent = parent.setdefault(part, {})
        parent[parts[-1]] = value
    current = account_values(data, now)
    pending = []
    # 新租约沿用相同的秒数也属于新一轮观察，避免前一次超时恢复后漏报。
    if changes.get("scheduler.is_busy") is True:
        updates["alert_state.lease_overdue_seconds"] = {"at": now, "value": 0, "version": version}
    for key, value in current.items():
        # 倒计时自然流逝由周期查询处理，其他账号编辑不能制造新的失败次数。
        if previous[key] == value:
            continue
        updates[f"alert_state.{key}"] = {"at": now, "value": value, "version": version}
        pending.append(observation(account.id, key, value, now, version).model_dump())
    command = {"$set": updates}
    if pending:
        command["$push"] = {"alert_pending": {"$each": pending}}
    query = {
        "_id": account.id, "is_deleted": False,
        "revision": account.revision or {"$in": [None, 0]},
        **(guard or {}),
    }
    try:
        row = await AccountModel.get_motor_collection().find_one_and_update(
            query, command, return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError:
        raise ApiException(status_codes.ACCOUNT_IDENTITY_CONFLICT, "平台身份已绑定其他账号") from None
    if not row:
        raise ApiException(status_codes.CONFLICT_STATE, "账号状态已变化，请刷新后重试")
    result = AccountModel.model_validate(row)
    if result.alert_pending:
        await flush_pending(account.id, result.alert_pending)
    return result
