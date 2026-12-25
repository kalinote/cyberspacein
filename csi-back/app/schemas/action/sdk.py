from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class SDKFilesRequest(BaseModel):
    """文件批次只允许客户端给出操作参数和请求键，执行关系由服务端校验。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    protocol: Literal["csi.files.v1"] = Field(alias="schema")
    attempt: int = Field(ge=1)
    request_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,96}$")
    items: list[dict[str, Any]] = Field(min_length=1, max_length=100)


class SDKMessageRequest(BaseModel):
    """仅允许本轮消息生产者或其冻结入库端操作对应的业务页。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    attempt: int = Field(ge=1)
    operation: Literal["open", "identity", "stage", "close", "prepare", "commit"]
    data: dict[str, Any] = Field(max_length=5)


class SDKAccountRequest(BaseModel):
    """账号和授权范围只能由服务端从执行计划中读取。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    site: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,90}$")
    attempt: int = Field(ge=1)


class SDKAccountReportRequest(SDKAccountRequest):
    """仅接受本轮的结构化事实，禁止提交账号 ID、认证材料或任意补丁。"""

    event_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    observed_at_us: int = Field(gt=0, le=9_007_199_254_740_991)
    status: Literal["expired", "risk", "captcha", "banned", "limited", "proxy", "denied", "success"]
    retry_after: int | None = Field(default=None, ge=1, le=31536000)

    @model_validator(mode="after")
    def validate_wait(self):
        """仅限流反馈允许并要求等待时间。"""
        if (self.status == "limited") != (self.retry_after is not None):
            raise ValueError("限流反馈必须提供等待时间，其他状态不得提供")
        return self


class SDKResultRequest(BaseModel):
    result_id: str = Field(min_length=1, max_length=128)
    attempt: int = Field(ge=1)
    status: Literal["success", "failed", "cancelled", "timed_out"] = Field(description="运行结果")
    error: str | None = Field(default=None, description="错误信息")
    outputs: dict[str, Any] = Field(default_factory=dict, description="输出结果")
    has_successful_result: bool = Field(
        default=False,
        description="本次运行是否已产生至少一个成功业务结果",
    )
    exit_code: int | None = None


class SDKHeartbeatRequest(BaseModel):
    progress: float = Field(default=0, ge=0, le=100)
    message: str = Field(default="", max_length=1024)


class SDKHeartbeatResponse(BaseModel):
    command: Literal["continue", "cancel"] = "continue"
    lease_expires_at: str
    component_token: str | None = None


class SDKComponentInitResponse(BaseModel):
    action_id: str
    node_instance_id: str
    component_run_id: str
    component_id: str
    attempt: int
    messaging: bool = False
    files: dict[str, Any] | None = None
    credential_access: bool = False
    account_feedback: bool = False
    config: dict[str, Any] = Field(default_factory=dict)
    inputs: dict[str, Any] = Field(default_factory=dict)
    outputs: dict[str, Any] = Field(default_factory=dict)
    heartbeat_interval: int
    lease_seconds: int
    timeout_seconds: int
    reference_consumer_ack_timeout_seconds: int
    reference_consumer_ack_safety_margin_seconds: int
