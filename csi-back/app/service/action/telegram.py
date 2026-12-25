"""Telegram 专用节点定义及冻结参数，与通用网页采集节点隔离。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.db.mongodb import get_mongodb
from app.models.action.node import ActionNodeModel
from app.schemas.action.accounts import AccountBinding
from app.schemas.constants import COLLECTOR_COMPONENT_ID
from app.utils.id_lib import generate_id

TELEGRAM_KEY = "telegram.collect"
TELEGRAM_NODE_ID = generate_id(f"backend_builtin:{TELEGRAM_KEY}:1")
VERIFY_STORAGE_ID = "69665f9d6d9534925bd9f910"
OUTPUT_PORT = "2c6d7723c9fc877c56df3a4f14507ede"
STORAGE_PORT = "2b1fe999774c1b5edf01040f1c9e2832"


class TelegramOptions(BaseModel):
    """采集目标、模式和预算均在编译时确定，站点与账号操作固定。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    telegram_mode: Literal["verify", "history", "incremental", "members", "refresh"]
    conversation_id: str | None = Field(default=None, pattern=r"^-[1-9][0-9]{0,18}$")
    conversation_username: str | None = Field(default=None, pattern=r"^@?[A-Za-z][A-Za-z0-9_]{2,31}$")
    all_history: bool = False
    start_time: int | None = Field(default=None, ge=0, le=253402300799)
    end_time: int | None = Field(default=None, ge=1, le=253402300799)
    incremental_start: Literal["baseline", "now"] = "baseline"
    member_filter: Literal["all", "admins"] = "all"
    user_ids: list[str] = Field(default_factory=list, max_length=50)
    max_messages: int = Field(default=500, ge=1, le=500)
    max_members: int = Field(default=200, ge=1, le=200)
    max_runtime_seconds: int = Field(default=60, ge=10, le=300)

    @model_validator(mode="after")
    def check_scope(self):
        """核对会话 ID 与时间窗，不把缺少范围解释为全量读取。"""
        if self.conversation_username:
            self.conversation_username = self.conversation_username.lstrip("@").lower()
        if self.telegram_mode != "verify" and not self.conversation_id:
            raise ValueError("请填写带负号的群或频道 ID")
        if self.telegram_mode == "history" and not self.all_history:
            if self.start_time is None or self.end_time is None or self.start_time >= self.end_time:
                raise ValueError("历史回补需要有效起止时间，或明确选择全部可见历史")
        else:
            self.start_time = self.end_time = None
        if self.telegram_mode != "refresh":
            self.user_ids = []
        if any(not uid.isascii() or not uid.isdecimal() or uid.startswith("0") or len(uid) > 19 for uid in self.user_ids):
            raise ValueError("用户 ID 必须是十进制正整数字符串")
        self.user_ids = sorted(set(self.user_ids))
        return self


def freeze_telegram(config: dict, node_id: str, edges: list, definitions: dict, nodes: dict, debug: bool) -> dict:
    """限定专用节点的动态参数与输出拓扑。

    Args:
        config: 蓝图表单和账号绑定。
        node_id: 当前图节点。
        edges: 生效边。
        definitions: 服务端加载的节点定义。
        nodes: 按图节点 ID 建立的索引。
        debug: 是否为蓝图调试运行。
    """
    if debug or any(e.target == node_id for e in edges):
        raise ValueError("Telegram 只允许独立配置并通过正式行动执行")
    if config.get("account_target") != "telegram" or config.get("account_operation") != "use_credentials":
        raise ValueError("请选择具有使用凭据权限的 Telegram 账号")
    try:
        account = AccountBinding.model_validate(config)
        raw = {k: v for k, v in config.items() if k not in AccountBinding.model_fields}
        for key in ("conversation_id", "conversation_username", "start_time", "end_time"):
            if raw.get(key) in ("", None):
                raw.pop(key, None)
        fields = TelegramOptions.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors(include_input=False)[0]
        field = ".".join(str(k) for k in first["loc"])
        raise ValueError(f"Telegram 参数无效，请检查 {field or first['msg'].removeprefix('Value error, ')}") from None
    outgoing = [e for e in edges if e.source == node_id]
    if fields.telegram_mode == "verify":
        if outgoing:
            raise ValueError("核验身份不输出内容，请断开下游连接")
    else:
        if len(outgoing) != 1:
            raise ValueError("Telegram 采集必须且只能连接一个最终实体存储节点")
        edge = outgoing[0]
        sink = definitions[nodes[edge.target].data.definition_id]
        if (sink.related_components != [VERIFY_STORAGE_ID]
                or (edge.source_port_id or edge.sourceHandle) != OUTPUT_PORT
                or (edge.target_port_id or edge.targetHandle) != STORAGE_PORT
                or any(e.source == edge.target or (e.target == edge.target and e.id != edge.id) for e in edges)):
            raise ValueError("Telegram 结果只能直连独立的最终实体存储输入")
    return {**fields.model_dump(exclude_none=True), **account.model_dump(), "platforms": ["telegram"], "crawler_type": "default"}


async def sync_telegram_node() -> None:
    """按固定版本幂等注册内置组件节点，保留已有启用状态和运行快照。"""
    fields = [
        ("telegram_mode", "select", "任务模式", "verify"),
        ("conversation_id", "string", "会话 ID", ""),
        ("conversation_username", "string", "公开用户名", ""),
        ("all_history", "boolean", "全部可见历史", False),
        ("start_time", "datetime", "开始时间", ""),
        ("end_time", "datetime", "结束时间", ""),
        ("incremental_start", "select", "增量起点", "baseline"),
        ("member_filter", "select", "成员范围", "all"),
        ("user_ids", "tags", "刷新用户 ID", []),
        ("max_messages", "int", "消息上限", 500),
        ("max_members", "int", "成员上限", 200),
        ("max_runtime_seconds", "int", "运行秒数", 60),
    ]
    options = {
        "telegram_mode": [("核验身份", "verify"), ("历史回补", "history"), ("增量追新", "incremental"),
                          ("可见成员", "members"), ("刷新资料", "refresh")],
        "incremental_start": [("延续历史基线", "baseline"), ("首次从现在开始", "now")],
        "member_filter": [("可见成员", "all"), ("仅管理员", "admins")],
    }
    node = ActionNodeModel(
        id=TELEGRAM_NODE_ID, name="Telegram 采集", type="crawler", version="1.0.0",
        description="使用已授权的普通用户账号核验身份、同步群和频道消息或刷新可见成员。",
        definition_origin="backend_builtin", builtin_key=TELEGRAM_KEY,
        execution={"driver": "component", "handler": "component.run"},
        related_components=[COLLECTOR_COMPONENT_ID], component_timeouts={COLLECTOR_COMPONENT_ID: 420},
        handles=[dict(id=OUTPUT_PORT, port_id=OUTPUT_PORT, handle_config_id=OUTPUT_PORT, interface_type_id=OUTPUT_PORT,
                      compatible_interface_type_ids=[STORAGE_PORT], handle_name="crawler_result", data_type="reference",
                      label="消息流", type="source", position="right", color="#238ac4")],
        inputs=[dict(id=key, name=key, label=label, description=label, type=kind, position="center",
                     default=default, required=key == "telegram_mode",
                     options=[dict(label=title, value=value) for title, value in options.get(key, [])])
                for key, kind, label, default in fields], default_configs=[],
    )
    await ActionNodeModel.get_motor_collection().update_one(
        {"_id": node.id, "builtin_key": TELEGRAM_KEY},
        {"$setOnInsert": node.model_dump(by_alias=True)}, upsert=True,
    )
    db = get_mongodb()
    await db.external_users.create_index([("platform", 1), ("user_id", 1)], unique=True)
    await db.conversation_members.create_index([("platform", 1), ("conversation_id", 1), ("user_id", 1)], unique=True)
    await db.conversation_members.create_index([("platform", 1), ("conversation_id", 1), ("status", 1), ("user_id", 1)])
