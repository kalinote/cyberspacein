"""正式任务、版本、来源反查和人工复核接口。"""

from fastapi import APIRouter, Query

from app.core.exceptions import ForbiddenException, NotFoundException
from app.db.mongodb import get_mongodb
from app.schemas.agent.investigation import ReportTransfer, ReviewDecision
from app.schemas.response import ApiResponseSchema as R
from app.service.analyst.access import scope, session_filter
from app.service.analyst.investigation import filter_task_links
from app.service.analyst.knowledge import propose_transfer, reviewed_facts
from app.service.analyst.reports import decide_report, inspect_report, report_summary

router = APIRouter()
_TASK_FIELDS = {key: 1 for key in (
    "title", "goal", "scope", "expected", "source", "workspace_id", "agent_id", "owner_user_id",
    "progress", "created_at", "updated_at", "latest_run_at", "latest_run_id", "context_session_id",
    "published_report_id", "published_revision", "budget_limits",
)}
_REPORT_FIELDS = {key: 1 for key in (
    "task_id", "title", "revision", "status", "created_at", "published_at", "run_id", "session_id", "checks",
)}


@router.get("/tasks")
async def list_tasks(workspace_id: str = "", source_kind: str = "", source_id: str = "",
                     page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100)):
    """按有权读取的任务集合分页，记录总数使用相同范围。"""
    db = get_mongodb()
    query = session_filter(require_read=True)
    for field, value in (("workspace_id", workspace_id), ("source.kind", source_kind), ("source.id", source_id)):
        if value:
            query[field] = value
    rows = await db.analysis_tasks.find(query, _TASK_FIELDS).sort(
        [("updated_at", -1), ("_id", -1)]
    ).skip((page - 1) * page_size).limit(page_size).to_list(None)
    await filter_task_links(rows, [])
    return R.success({"items": rows, "total": await db.analysis_tasks.count_documents(query)})


@router.get("/tasks/{task_id}")
async def task_detail(task_id: str, before_revision: int | None = Query(None, ge=1),
                      run_offset: int = Query(0, ge=0)):
    """保留多个会话与版本的运行链，运行只返回允许比较的快照摘要。"""
    db = get_mongodb()
    allowed = session_filter(require_read=True)
    task = await db.analysis_tasks.find_one({"_id": task_id, **allowed}, _TASK_FIELDS)
    if not task:
        raise NotFoundException("调查任务不可见")
    sessions = await db.nanobot_sessions.distinct("_id", {"task_id": task_id, **allowed})
    query = {"task_id": task_id, "session_id": {"$in": sessions}}
    fields = {key: 1 for key in (
        "session_id", "agent_id", "generation", "previous_run_id", "status", "source",
        "result.task_outcome", "snapshot", "budget.used", "budget.limits", "budget.billing_uncertain",
        "created_at", "started_at", "finished_at", "waiting_since", "waiting_seconds", "resume_count",
    )}
    runs = await db.nanobot_runs.find(query, fields).sort(
        [("created_at", -1), ("_id", -1)]
    ).skip(run_offset).limit(51).to_list(None)
    reports_query = {**query, **allowed}
    if before_revision is not None:
        reports_query["revision"] = {"$lt": before_revision}
    versions = await db.analysis_reports.find(reports_query, _REPORT_FIELDS).sort("revision", -1).limit(51).to_list(None)
    await filter_task_links([task], runs)
    return R.success({"task": task, "runs": runs[:50], "reports": versions[:50],
                      "more_runs": len(runs) > 50, "more_reports": len(versions) > 50})


@router.get("/reports")
async def reports_by_source(kind: str, source_id: str, page: int = Query(1, ge=1)):
    """从业务来源定位受影响报告版本。"""
    db = get_mongodb()
    query = {"source_keys": f"{kind}:{source_id}", **session_filter(require_read=True)}
    rows = await db.analysis_reports.find(query, _REPORT_FIELDS).sort(
        [("created_at", -1), ("_id", -1)]
    ).skip((page - 1) * 50).limit(50).to_list(None)
    return R.success({"items": rows, "total": await db.analysis_reports.count_documents(query)})


@router.get("/reports/{report_id}")
async def get_report(report_id: str):
    """打开报告时检查来源，附上可访问的独立业务写入记录。"""
    report = await inspect_report(report_id)
    if not report.get("restricted"):
        # 旧版仅调整显示摘要，保留已审核的原始版本。
        summary = report_summary(report["payload"]["summary"])
        report["payload"] = {**report["payload"], "summary": summary or "原报告未提供调查摘要"}
        db = get_mongodb()
        sessions = await db.nanobot_sessions.distinct("_id", {
            "transfer_report_id": report_id, **session_filter(require_read=True)
        })
        report["transfers"] = await db.nanobot_runs.find(
            {"session_id": {"$in": sessions}, "transfer.report_id": report_id},
            {"session_id": 1, "agent_id": 1, "status": 1, "created_at": 1, "transfer.kind": 1,
             "transfer.target_id": 1, "result.payload": 1, "error_message": 1},
        ).sort("created_at", -1).limit(50).to_list(None)
    return R.success(report)


@router.post("/reports/{report_id}/review")
async def review_report(report_id: str, data: ReviewDecision):
    """服务端按送审、退回和发布分别验证权限。"""
    return R.success(await decide_report(report_id, data))


@router.get("/knowledge")
async def knowledge(workspace_id: str, target_id: str):
    """按任务范围查阅已核验的目标知识。"""
    actor = scope.get()
    if not actor:
        raise ForbiddenException("需要有效身份")
    facts, _ = await reviewed_facts(actor, workspace_id, target_id)
    return R.success(facts)


@router.post("/reports/{report_id}/transfers")
async def transfer_report(report_id: str, data: ReportTransfer):
    """为一次显式知识变更创建审批。"""
    return R.success(await propose_transfer(report_id, data))
