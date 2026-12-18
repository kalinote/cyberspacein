"""模型工具统一执行回执。"""

from dataclasses import dataclass
from typing import Any, Literal


@dataclass(frozen=True, slots=True)
class ToolResult:
    """区分业务状态和模型可见内容，保留图片等多模态返回。"""

    status: Literal["success", "failed", "rejected", "conflict", "unknown"]
    data: Any = None
    message: str = ""
    error_code: str = ""
    retryable: bool = False
    operation_id: str | None = None
    revision: int | str | None = None

    def as_event(self, name: str) -> dict[str, Any]:
        """生成不携带完整工具内容的步骤摘要。"""
        event = {
            "name": name,
            "status": "ok" if self.status == "success" else "error",
            "outcome": self.status,
            "detail": (self.message or ("执行成功" if self.status == "success" else "执行失败"))[:120],
            "retryable": self.retryable,
        }
        if self.error_code:
            event["error_code"] = self.error_code
        if self.operation_id:
            event["operation_id"] = self.operation_id
        if self.revision is not None:
            event["revision"] = self.revision
        return event
