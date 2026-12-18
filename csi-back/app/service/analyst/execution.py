"""CSI 业务工具执行边界，统一回执、审批与幂等记账。"""

from __future__ import annotations

import hashlib
import json
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import Any

from loguru import logger

from app.core.exceptions import ForbiddenException
from app.core.safe_mode import BLOCKED_MESSAGE
from app.schemas.agent.nanobot_agent import AgentServiceError
from app.service.analyst.access import authorize_tool
from app.service.analyst import context
from app.db.mongodb import get_mongodb
from app.service.analyst.receipts import reconcile_execution, saved_submission
from app.service.analyst.tool_execution_store import AnalystToolExecutionStore
from app.service.nanobot.agent.tools.result import ToolResult

APPROVAL_TARGETS = {
    "modify_entity": ("entity_type", "entity_uuid"),
    "wiki_edit": ("wiki_id",),
    "wiki_create": ("title",),
    "evidence_create": ("title",),
    "evidence_delete": ("chain_id",),
    "evidence_save": ("chain_id",),
}
APPROVED_WRITES = frozenset(APPROVAL_TARGETS)
current_invocation: ContextVar[Invocation | None] = ContextVar("tool_invocation", default=None)


def normalize_receipt(name: str, value: Any, *, read_only: bool) -> ToolResult:
    """按工具协议解释存量返回，不在普通文档正文中搜索错误词。

    Args:
        name: 工具的注册名。
        value: 标准回执、旧工具文本或多模态内容。
        read_only: 工具是否没有业务副作用。

    Returns:
        仅有已知成功语义的写回执可被成功缓存。
    """
    if isinstance(value, ToolResult):
        return value
    raw = value if isinstance(value, str) else ""
    if raw.startswith(("修改被拒绝", "创建被拒绝", "编辑被拒绝", "修改未获得", "创建未获得", "编辑未获得")):
        return ToolResult("rejected", message=raw, error_code="approval_rejected")
    if raw.startswith("[错误] 修订号冲突"):
        return ToolResult("conflict", message=raw, error_code="revision_conflict")
    if raw.startswith(("[错误]", "Error:")) or raw == BLOCKED_MESSAGE:
        return ToolResult("failed", message=raw, error_code="tool_error")
    if name.startswith("mcp_") and raw.startswith(("(MCP tool call ", "(MCP resource ", "(MCP prompt ")):
        return ToolResult("failed" if read_only else "unknown", message=raw, error_code="mcp_unavailable")
    if name.startswith(("evidence_", "wiki_")) or name == "web_fetch":
        try:
            doc = json.loads(raw) if raw else value
        except ValueError:
            doc = None
        if isinstance(doc, dict):
            if doc.get("ok") is False or (name == "web_fetch" and doc.get("error")):
                error = doc.get("error")
                info = error if isinstance(error, dict) else {}
                code = str(info.get("code") or "operation_failed")
                status = "failed"
                if code == "approval_rejected":
                    status = "rejected"
                elif code in {"revision_conflict", "validation_changed", "240409", "241003"}:
                    status = "conflict"
                elif not read_only and code in {"execution_unavailable", "request_in_progress_or_unknown"}:
                    status = "unknown"
                return ToolResult(status, data=value, message=str(info.get("message") or error or "执行失败"), error_code=code)
            if doc.get("ok") is True:
                return ToolResult("success", value, revision=doc.get("revision"))
    if read_only or name in {"submit_task_result", "write_todos", "notify_user"}:
        return ToolResult("success", value)
    if name == "modify_entity" and raw.startswith("修改已获批准"):
        return ToolResult("success", value)
    return ToolResult("unknown", message="未收到可核实的写入回执", error_code="unverified_receipt")


class AnalysisExecutionError(RuntimeError):
    """可以展示给本次任务参与者的受控运行错误。"""


def public_failure(exc: Exception) -> str:
    """仅回传业务错误，阻止第三方异常中的连接信息进入会话、报告和事件。"""
    if isinstance(exc, (AgentServiceError, ForbiddenException)):
        return exc.message
    if isinstance(exc, AnalysisExecutionError):
        return str(exc)
    return "分析执行异常，请使用运行编号核对服务日志"


class RunSuspended(Exception):
    """已到达可挂起的审批边界，交由持有租约的 Worker 推进。"""

    def __init__(self, pending: dict):
        self.pending = pending
        super().__init__("等待人工批准")


class ReceiptReady(Exception):
    """在执行写入前已获得拒绝、冲突或历史回执。"""

    def __init__(self, result: ToolResult):
        self.result = result
        super().__init__(result.status)


@dataclass
class Invocation:
    """一次调用的运行关联和持久化写入权。"""

    name: str
    params: dict
    call_id: str
    run_id: str
    lease: str
    operation_id: str
    arguments_hash: str
    workspace_id: str | None = None
    claimed: bool = False

    async def claim(self) -> ToolResult | None:
        """在最后一次权限复核后领取写入权，历史结果禁止再次执行。"""
        action, value = await AnalystToolExecutionStore.claim(
            run_id=self.run_id,
            session_id=context.get_current_session_id(),
            agent_id=context.get_current_agent_id(),
            tool_call_id=self.call_id,
            tool_name=self.name,
            arguments_hash=self.arguments_hash,
            operation_id=self.operation_id,
            lease_token=self.lease,
        )
        if action == "cached":
            if self.name == "submit_task_result":
                from app.service.analyst.tools.submit_task_result import project_submission

                saved = await saved_submission(context.get_current_session_id(), self.run_id, self.operation_id)
                if not saved:
                    return ToolResult("unknown", message="未找到已提交的机读结果，请核对会话")
                await project_submission(context.get_current_agent_id(), context.get_current_session_id(), *saved)
            return ToolResult("success", value, operation_id=self.operation_id)
        if action != "execute":
            return ToolResult(action if action in {"unknown", "conflict"} else "failed",
                              message=str(value), error_code="write_blocked")
        self.claimed = True
        return None


@dataclass
class AnalystToolExecutor:
    """每次运行独立装配的业务工具执行器。"""

    workspace_id: str | None = None
    write_outcome: str | None = None
    rejected_targets: set[str] = field(default_factory=set)

    def record_outcome(self, name: str, status: str) -> None:
        """合并写入结果，调用准备阶段的失败也不能被后续模型回答掩盖。"""
        if self.write_outcome == "unknown" or status == "success":
            return
        if status == "unknown" or name in APPROVED_WRITES:
            self.write_outcome = status

    async def execute(self, tool, params: dict, call_id: str) -> ToolResult:
        """执行业务调用并校验持久化回执。

        Args:
            tool: 经白名单筛选的工具。
            params: 通过工具参数校验的输入。
            call_id: 模型生成的本次调用 ID。

        Returns:
            保留业务错误类型、版本和操作标识的回执。
        """
        name = tool.name
        if self.workspace_id:
            try:
                await authorize_tool(self.workspace_id, name, params)
            except ForbiddenException as exc:
                self.record_outcome(name, "failed")
                return ToolResult("failed", message=exc.message, error_code="forbidden")
        target = None
        if name in APPROVED_WRITES:
            # 按本轮操作和业务目标记录拒绝。更换理由、请求编号或修改内容不能重新弹出同一审批。
            identity_parts = [str(params.get(key) or "").strip() for key in APPROVAL_TARGETS[name]]
            target = hashlib.sha256(json.dumps([name, *identity_parts], ensure_ascii=False).encode()).hexdigest()
            if target in self.rejected_targets:
                self.record_outcome(name, "rejected")
                return ToolResult("rejected", message="本轮已拒绝对该目标的操作，请等待用户发起新一轮分析",
                                  error_code="already_rejected")
        run_id = context.get_current_run_id()
        lease = context.get_current_run_lease_token()
        invocation = None
        if run_id and not tool.read_only:
            if not lease or not context.get_current_session_id() or not context.get_current_agent_id():
                self.record_outcome(name, "failed")
                return ToolResult("failed", message="缺少写入租约或会话身份", error_code="missing_lease")
            canonical = dict(params)
            if name in APPROVED_WRITES:
                canonical.pop("reason", None)
            digest = hashlib.sha256(json.dumps(
                [name, canonical], sort_keys=True, ensure_ascii=False, separators=(",", ":")
            ).encode()).hexdigest()
            key = digest if name in APPROVED_WRITES else call_id or digest
            invocation = Invocation(name, params, call_id or digest, run_id, lease, f"{run_id}:{key}",
                                    digest, self.workspace_id)
        token = current_invocation.set(invocation)
        try:
            replay = None
            if invocation and name in APPROVED_WRITES:
                replay = await AnalystToolExecutionStore.existing(
                    run_id, invocation.call_id, invocation.operation_id, name, invocation.arguments_hash
                )
            elif invocation:
                replay = await invocation.claim()
            if replay is not None:
                result = replay
            else:
                value = await tool.execute(**params)
                result = normalize_receipt(name, value, read_only=tool.read_only)
        except RunSuspended:
            raise
        except ReceiptReady as exc:
            result = exc.result
        except ForbiddenException as exc:
            result = ToolResult("failed", message=exc.message, error_code="forbidden")
        except Exception:
            logger.exception("工具执行异常，工具名={}，调用编号={}", name, call_id)
            result = ToolResult(
                "unknown" if invocation and invocation.claimed else "failed",
                message="工具执行异常，请核对业务状态", error_code="tool_exception",
            )
        finally:
            current_invocation.reset(token)
        if invocation and invocation.claimed:
            result = replace(result, operation_id=invocation.operation_id)
            identity = dict(run_id=run_id, tool_call_id=invocation.call_id, lease_token=lease)
            try:
                if result.status == "success":
                    committed = await AnalystToolExecutionStore.succeed(
                        **identity, result=result.data, revision=result.revision
                    )
                else:
                    committed = await AnalystToolExecutionStore.fail(
                        **identity, error_message=result.message, outcome=result.status
                    )
            except Exception:
                committed = False
                logger.warning("写入回执持久化失败，操作编号 {}", invocation.operation_id)
            if not committed:
                result = ToolResult("unknown", message="写入回执未保存，请核对业务记录", error_code="commit_lost")
            if result.status == "unknown":
                try:
                    saved = await get_mongodb().nanobot_tool_executions.find_one(
                        {"_id": f"{run_id}:{invocation.call_id}", "operation_id": invocation.operation_id}
                    )
                    if saved:
                        result = await reconcile_execution(saved) or result
                except Exception:
                    logger.warning("无法查询写入回执，操作编号 {}", invocation.operation_id)
        if result.status == "rejected" and target:
            self.rejected_targets.add(target)
        self.record_outcome(name, result.status)
        return result
