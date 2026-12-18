"""任务范围内的已审核知识与显式外部变更。"""

from __future__ import annotations

from pymongo.errors import DuplicateKeyError

from app.core.exceptions import BadRequestException, ForbiddenException, NotFoundException
from app.schemas.agent.investigation import ReportTransfer
from app.service.analyst.access import EXECUTE, scope, tool_permissions
from app.service.analyst.investigation import REPORT_UPDATE, find_dispatch
from app.service.analyst.snapshot import digest
from app.service.analyst.sources import read_source
from app.db.mongodb import get_mongodb
from app.service.analyst.access import AnalysisScope, READ, session_filter
from app.service.analyst.investigation import REPORT_READ
from app.service.analyst.reports import inspect_report


async def reviewed_facts(actor: AnalysisScope, workspace_id: str, target_id: str) -> tuple[list, set]:
    """仅从当前工作区、同一目标、仍可验证的最新发布版读取事实。

    Args:
        actor: 发起本次调查的用户。
        workspace_id: 任务工作区。
        target_id: 经核验的目标。

    Returns:
        有限数量的事实与所需权限，不携带偏好、未审摘要、推断或假设。
    """
    db = get_mongodb()
    if not actor.allows(READ, REPORT_READ) or (not actor.allows("*") and workspace_id not in actor.workspaces):
        raise ForbiddenException("无权查看目标调查成果")
    if not await db.intel_targets.find_one({"_id": target_id, "deleted": {"$ne": True}}, {"_id": 1}):
        raise NotFoundException("目标不可见")
    links = await db.intel_links.distinct("key", {"target": target_id, "kind": "report", "state": "linked"})
    options = {"workspace_id": workspace_id, "status": "published",
               "$or": [{"source.kind": "target", "source.id": target_id}, {"_id": {"$in": links}}],
               **session_filter(actor=actor)}
    permissions = set()
    facts = []
    remaining = 16000
    async for row in db.analysis_reports.find(options, {
        "_id": 1, "required_permissions": 1, "task_id": 1,
    }).sort("published_at", -1).limit(20):
        if not await db.analysis_tasks.find_one(
            {"_id": row["task_id"], "published_report_id": row["_id"], **session_filter(actor=actor)}, {"_id": 1}
        ):
            continue
        try:
            report = await inspect_report(row["_id"], actor=actor)
        except (NotFoundException, ForbiddenException):
            continue
        if report["checks"] or report.get("restricted"):
            continue
        for item in report["payload"]["conclusions"]:
            if item["kind"] != "fact":
                continue
            fact = {"report_id": report["_id"], "revision": report["revision"], "id": item["id"],
                    "text": item["text"], "evidence": item["evidence"], "counterevidence": item["counterevidence"]}
            length = len(str(fact))
            if length > remaining:
                continue
            facts.append(fact)
            permissions.update(row["required_permissions"])
            remaining -= length
            if len(facts) == 10:
                return facts, permissions
    return facts, permissions


async def propose_transfer(report_id: str, data: ReportTransfer):
    """把已审核事实转成固定工具参数，仅创建预览审批，禁止静默写入。

    Args:
        report_id: 已发布版本。
        data: 目标、期望修订及选中的事实编号。

    Returns:
        独立审批运行引用，重复提交返回同一引用。
    """
    from app.service.analyst.service import AnalystService

    actor = scope.get()
    if not actor or not actor.allows(EXECUTE, REPORT_UPDATE):
        raise ForbiddenException("没有发起知识写入的权限")
    report = await inspect_report(report_id, actor=actor)
    if report.get("restricted") or report["status"] != "published":
        raise BadRequestException("请先发布可复核的调查成果")
    db = get_mongodb()
    origin = await db.nanobot_runs.find_one({"_id": report["run_id"]}, {"agent_id": 1})
    if not origin:
        raise NotFoundException("报告原运行不可见")
    selected = sorted(set(data.conclusion_ids))
    facts = {item["id"]: item for item in report["payload"]["conclusions"] if item["kind"] == "fact"}
    if not set(selected).issubset(facts):
        raise BadRequestException("只能转入已审核的事实")
    signature = digest(["transfer", report_id, data.kind, data.target_id, data.expected_revision, selected])
    dispatch = {"run_id": signature[:32], "request_digest": signature, "workspace_id": report["workspace_id"]}
    existing = await find_dispatch(dispatch)
    if existing:
        return existing
    if report["checks"]:
        raise BadRequestException("先核对报告中的失效引用")
    version, _ = await read_source(actor, data.kind, data.target_id)
    if version != str(data.expected_revision):
        raise BadRequestException("目标版本已更新，请重新确认")
    reason = f"引用已发布调查 {report_id} 第 {report['revision']} 版"
    if data.kind == "wiki":
        tool = "wiki_edit"
        text = "\n\n".join(f"{key}　{facts[key]['text']}" for key in selected)
        params = {"wiki_id": data.target_id, "operation": "add_section", "expected_revision": data.expected_revision,
                  "params": {"title": report["title"], "parent_section": "main", "content": text + "\n\n" + reason},
                  "reason": reason, "change_summary": reason}
    else:
        tool = "evidence_save"
        operations = [{"op": "add_node", "client_key": f"fact{index}",
                       "node": {"kind": "note", "label": facts[key]["text"][:200],
                                "description": facts[key]["text"] + "\n" + reason,
                                "attributes": {"报告": report_id, "结论": key}}}
                      for index, key in enumerate(selected)]
        params = {"chain_id": data.target_id, "expected_revision": data.expected_revision,
                  "request_id": signature, "reason": reason, "operations": operations}
    reads = tool_permissions(actor, tool, params)
    if not await db.nanobot_agents.find_one({
        "_id": origin["agent_id"], "workspace_id": report["workspace_id"], "tools": tool
    }) or not await db.nanobot_workspaces.find_one({"_id": report["workspace_id"], "enabled_tools": tool}):
        raise ForbiddenException("原调查引擎或工作区未启用该工具")
    saved = await db.analysis_reports.find_one({"_id": report_id}, {"required_permissions": 1})
    dispatch.update(
        source={"kind": "report", "id": report_id, "version": report["revision"], "verified": True},
        required_permissions=sorted(reads.union(saved["required_permissions"])),
        transfer={"kind": data.kind, "target_id": data.target_id, "report_id": report_id, "tool": tool,
                  "params": params, "conclusion_ids": selected},
    )
    try:
        return await AnalystService.start_agent(
            origin["agent_id"], reason, initiator_user_id=actor.user_id, dispatch=dispatch,
        )
    except DuplicateKeyError:
        prior = await find_dispatch(dispatch, wait=True)
        if prior:
            return prior
        raise


async def execute_transfer(journal, tools):
    """仅执行服务端绑定的单次写入，不进行模型推理，恢复时再次检查报告。"""
    import json

    from app.schemas.constants import NanobotSessionStatusEnum
    from app.service.analyst.access import authorize_run
    from app.service.analyst.service import AnalystRunOutcome
    from app.service.nanobot.providers.base import ToolCallRequest

    run = journal.run
    transfer = run.transfer
    actor = await authorize_run(run.initiator_user_id, run.session_id, run.workspace_id)
    report = await inspect_report(transfer["report_id"], actor=actor)
    if not actor.allows(REPORT_UPDATE) or report["status"] != "published" or report["checks"]:
        raise ForbiddenException("报告引用或操作权限已变化，已停止写入")
    tool = tools.get(transfer["tool"])
    if not tool or tool.name not in {"wiki_edit", "evidence_save"}:
        raise ForbiddenException("目标写入工具不可用")
    call = ToolCallRequest("transfer", tool.name, transfer["params"])
    journal.model_key = "transfer"
    journal.state.setdefault("pending", [call.id])
    key, cached = await journal.tool(call)
    if cached:
        payload = cached[0]
    else:
        receipt = await journal.executor.execute(tool, call.arguments, call.id)
        detail = receipt.data
        if isinstance(detail, str):
            try:
                detail = json.loads(detail)
            except ValueError:
                detail = None
        payload = {"status": receipt.status, "operation_id": receipt.operation_id,
                   "revision": receipt.revision, "message": receipt.message,
                   "target_id": transfer["target_id"], "report_id": transfer["report_id"],
                   "receipt": detail if isinstance(detail, dict) else {}}
        await journal.record_tool(key, call, (payload, receipt.as_event(tool.name), None))
    success = payload["status"] == "success"
    result = {"success": success, "result_version": 2, "task_outcome": "succeeded" if success else "failed",
              "tools_used": [tool.name], "payload": payload, "user_markdown": "外部变更已提交" if success else "外部变更未完成"}
    return AnalystRunOutcome(
        NanobotSessionStatusEnum.COMPLETED if success else NanobotSessionStatusEnum.FAILED,
        result, None if success else payload["message"] or "外部变更未完成",
    )
