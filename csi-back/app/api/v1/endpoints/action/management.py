"""行动运行监控与受信任组件审核。API 只暂存文件，禁止加载组件。"""

import asyncio
import hashlib
import json
import os
import re
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from app.core.config import settings
from app.service.action.message_progress import progress_view
from app.service.component.collector_draft import DraftRequest, generate_draft
from app.service.component.trial_comparison import compare_samples
from app.db.mongodb import get_mongodb
from app.schemas.constants import COLLECTOR_COMPONENT_ID
from app.schemas.response import ApiResponseSchema as R

router = APIRouter(prefix="/local", tags=["行动调度中心"])
MAX_PACKAGE = 8 * 1024 * 1024


@router.get("/runs", summary="按运行阶段查看行动组件")
async def runtime_runs(
    phase: Literal["all", "waiting", "queued", "running", "problem", "done"] = "all",
    backend: Literal["all", "local", "historical"] = "all",
    keyword: str = Query("", max_length=100),
    page: int = Query(1, ge=1, le=10000),
):
    """仅查询可见行动，返回运行标识、版本和统计，排除配置、凭证与原始业务输出。"""
    db = get_mongodb()
    waiting = phase == "waiting"
    collection = db.action_instance_nodes if waiting else db.component_runs
    statuses = {
        "waiting": ["pending", "unready", "ready", "queued"],
        "queued": ["created", "dispatched"],
        "running": ["running"],
        "problem": ["failed", "timed_out"],
        "done": ["succeeded", "cancelled"],
    }
    match = {}
    if phase in statuses:
        match["status"] = {"$in": statuses[phase]}
    if waiting:
        match["execution_spec_snapshot.driver"] = "component"
    elif backend != "all":
        match["execution_backend"] = "local" if backend == "local" else {"$ne": "local"}
    query = [
        {"$match": match},
        {"$sort": {"_id": -1} if waiting else {"updated_at": -1, "_id": -1}},
        {
            "$lookup": {
                "from": "action_instances",
                "localField": "action_id",
                "foreignField": "_id",
                "pipeline": [
                    {
                        "$project": {
                            "blueprint_snapshot.name": 1,
                            "visibility": 1,
                            "status": 1,
                            "is_deleted": 1,
                            "created_at": 1,
                        }
                    }
                ],
                "as": "action",
            }
        },
        {"$unwind": "$action"},
        {
            "$match": {
                "action.visibility": {"$ne": "embedded"},
                "action.is_deleted": {"$ne": True},
                **({"action.status": "running"} if waiting else {}),
            }
        },
    ]
    if keyword.strip():
        query.append(
            {
                "$match": {
                    "$or": [
                        {key: {"$regex": re.escape(keyword.strip()), "$options": "i"}}
                        for key in (
                            "_id",
                            "action_id",
                            "component_id",
                            "action.blueprint_snapshot.name",
                            "definition_snapshot.name",
                        )
                    ]
                }
            }
        )
    query.extend(
        [
            {"$skip": (page - 1) * 30},
            {"$limit": 31},
            {
                "$project": {
                    "_id": 0,
                    "id": "$_id",
                    "action_id": 1,
                    "action_name": "$action.blueprint_snapshot.name",
                    "node_instance_id": "$_id" if waiting else "$node_instance_id",
                    "component_id": "$definition_snapshot.name" if waiting else "$component_id",
                    "status": 1,
                    "progress": 1,
                    "created_at": "$action.created_at" if waiting else 1,
                    "started_at": 1,
                    "finished_at": 1,
                    "last_heartbeat_at": 1,
                    "lease_expires_at": 1,
                    "error_message": 1,
                    "log_count": 1,
                    "execution_backend": {"$cond": [{"$eq": ["$execution_backend", "local"]}, "local", "historical"]},
                    "claimed": {"$ne": [{"$ifNull": ["$local_claim_id", None]}, None]},
                    "version": "$local_release.version",
                    "collectors": "$collector_releases",
                    "item_counts": "$outputs.item_counts",
                    "telegram": "$outputs.telegram",
                    "sync": "$telegram_sync",
                    "total_stored": "$outputs.total_stored",
                    "failed_sites": "$outputs.failed_spiders",
                    "site_seconds": "$outputs.site_seconds",
                    "request_stats": "$outputs.request_stats",
                    "output_file": {
                        "$cond": [
                            {"$and": [
                                {"$eq": ["$component_id", COLLECTOR_COMPONENT_ID]},
                                {"$eq": ["$execution_backend", "local"]},
                                {"$eq": ["$status", "succeeded"]},
                            ]},
                            "$outputs.output_file",
                            "$$REMOVE",
                        ]
                    },
                }
            },
        ]
    )
    rows = await collection.aggregate(query, allowDiskUse=True).to_list(length=31)
    targets = {row["id"]: row for row in rows[:30] if not waiting and "telegram" in (row.get("collectors") or {})}
    if targets:
        now = datetime.now(timezone.utc)
        # 运行中心只读取范围和计数，暂存内容不离开数据库。
        async for state in db.message_sync.aggregate([
            {"$match": {"last_run": {"$in": list(targets)}}},
            {"$project": {
                "last_run": 1, "mode": 1, "member_filter": 1, "member_scan": 1, "cursor": 1, "failure": 1,
                "feedback_failed": 1, "last_success_at": 1, "committed_at": 1, "last_receipt.action": 1,
                "pending.received_at": 1, "pending.action": 1, "receipt_samples": 1,
                "received": {"$size": {"$objectToArray": {"$ifNull": ["$pending.parts", {}]}}},
                "saved": {"$size": {"$ifNull": ["$pending.acks", []]}},
                "committed": {"$size": {"$ifNull": ["$last_receipt.keys", []]}},
            }},
        ]):
            row = targets[state["last_run"]]
            row["sync"] = progress_view(state, row["action_id"], now)
            row["sync"]["samples"] = state.get("receipt_samples", [])
    return R.success(data={"items": rows[:30], "more": len(rows) > 30})


@router.get("/usage/{component_id}", summary="查询直接引用组件的蓝图")
async def component_usage(component_id: str):
    """采集站点经统一节点选择，返回可能受影响的蓝图。"""
    db = get_mongodb()
    collector = component_id.startswith("collector_")
    ids = await db.action_nodes.distinct(
        "_id",
        {
            "related_components": COLLECTOR_COMPONENT_ID if collector else component_id,
        },
    )
    rows = (
        await db.action_blueprints.find(
            {"is_deleted": {"$ne": True}, "graph.nodes.data.definition_id": {"$in": ids}},
            {"name": 1},
        )
        .sort("name", 1)
        .to_list(length=101)
    )
    return R.success(data={"items": rows[:100], "more": len(rows) > 100, "potential": collector})


class Review(BaseModel):
    sha256: str = Field(pattern="^[0-9a-f]{64}$")
    decision: Literal["approve", "reject", "retry"]
    sample: dict | None = None


def inbox() -> Path | None:
    """未配置时禁用上传，不在当前工作目录写入文件。"""
    if not settings.LOCAL_COMPONENT_CATALOG or not settings.LOCAL_COMPONENT_INBOX:
        return None
    folder = Path(settings.LOCAL_COMPONENT_INBOX)
    if folder.is_absolute() and folder.is_dir():
        return folder
    return None


def retry_folder(folder: Path) -> Path:
    """计算同一失败记录唯一的复测目录，供状态查询及并发登记共用。"""
    if not re.fullmatch("[a-f0-9]{32}", folder.name):
        raise ValueError("复测来源无效")
    key = hashlib.sha256(("retry:" + folder.name).encode()).hexdigest()[:32]
    return folder.with_name(key)


def trial_sample(folder: Path, review: dict, *, allow_legacy=False) -> dict:
    """读取本次审核绑定的样本，历史无摘要记录仅供原有编辑流程使用。

    Args:
        folder: 当前审核目录。
        review: 服务端保存的审核决定。
        allow_legacy: 允许载入旧版没有样本摘要的失败记录。
    """
    if not re.fullmatch("[a-f0-9]{32}", review["sample"]):
        raise ValueError("试跑样本标识无效")
    sample = folder / (review["sample"] + ".json")
    if sample.is_symlink() or not sample.is_file() or sample.stat().st_size > 1024 * 1024:
        raise ValueError("试跑样本无效")
    payload = sample.read_bytes()
    if not (allow_legacy and "sample_sha256" not in review):
        if hashlib.sha256(payload).hexdigest() != review.get("sample_sha256"):
            raise ValueError("试跑样本摘要不符")
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise ValueError("试跑样本格式错误")
    return data


def upload_state(folder: Path, details: bool = False) -> dict:
    """按不可逆的文件事件还原一次审核的状态。"""
    if not re.fullmatch("[a-f0-9]{32}", folder.name) or folder.is_symlink():
        raise ValueError("上传标识无效")
    row = json.loads((folder / "upload.json").read_bytes())
    row["state"] = "checking"
    for key in ("inspection", "review", "result"):
        path = folder / (key + ".json")
        if path.exists():
            event = json.loads(path.read_bytes())
            row[key] = event
            row["state"] = event["state"]
    review = row.get("review", {})
    inspection = row.get("inspection", {})
    if (
        row["state"] == "failed"
        and not row.get("result", {}).get("retry_blocked")
        and inspection.get("manifest", {}).get("type") == "collector"
        and inspection.get("state") == "pending"
        and review.get("state") == "testing"
        and review.get("sha256") == inspection.get("sha256") == row["sha256"]
        and re.fullmatch("[a-f0-9]{32}", review.get("sample", ""))
        and (folder / "claimed").is_file()
    ):
        child = retry_folder(folder)
        if (child / "upload.json").is_file():
            row["retry_id"] = child.name
        else:
            row["can_retry"] = True
    if details and row.get("can_retry"):
        try:
            row["suggested_sample"] = trial_sample(folder, review, allow_legacy=not row.get("retry_of"))
        except (OSError, ValueError, RecursionError):
            row.pop("can_retry")
            row["sample_error"] = "上次样本不可用或摘要不一致，无法继续复测"
    if details and row.get("can_retry"):
        # 手动上传的采集器也要保留上次使用的对照要求。
        original = row["suggested_sample"].get("config") or {}
        if isinstance(original, dict) and not row.get("requires_check"):
            key = (
                "rule_expectations"
                if inspection["manifest"]["runtime"] == "rules"
                else "article_expectations"
            )
            if isinstance(original.get(key), dict) and isinstance(original[key].get("pages"), list):
                row.update(requires_check=True, sample_pages=max(1, len(original[key]["pages"])))
        row["source"] = json.loads((folder / "source.json").read_bytes())
    if details and row["state"] == "pending":
        row["source"] = json.loads((folder / "source.json").read_bytes())
        if row.get("origin") in ("ai_rules", "ai_json_feed", "ai_json_html"):
            row["suggested_sample"] = json.loads((folder / "suggested.json").read_bytes())
    if details and row.get("retry_of") and row["state"] in ("tested", "failed"):
        # 只读相邻的失败记录，不沿历史链递归加载，也不让归档缺失阻断本次详情。
        try:
            parent = folder.with_name(row["retry_of"])
            if retry_folder(parent) != folder:
                raise ValueError("复测来源无效")
            prior = upload_state(parent)
            if (
                prior["id"] != parent.name
                or prior.get("retry_id") != folder.name
                or prior["sha256"] != row["sha256"]
                or review["sha256"] != row["sha256"]
                or inspection["sha256"] != row["sha256"]
                or prior["inspection"]["environment"] != inspection["environment"]
                or prior["inspection"]["manifest"] != inspection["manifest"]
            ):
                raise ValueError("复测与原审核记录不匹配")
            result = prior["result"]
            row["previous_trial"] = {
                k: result[k] for k in ("message", "failure_code", "check", "request_stats") if k in result
            }
            row["sample_changes"] = compare_samples(
                trial_sample(parent, prior["review"]),
                row.get("suggested_sample") or trial_sample(folder, review),
                inspection["manifest"],
            )
        except (KeyError, TypeError, AttributeError, ValueError, OSError, RecursionError):
            row["comparison_error"] = "历史记录或样本无法核验，部分对照不可用"
    return row


@router.get("/uploads")
async def uploads():
    """仅返回最新的审核记录，不批量读取源文件。"""
    root = inbox()
    if root is None:
        return R.success(data={"enabled": False, "items": []})
    folders = sorted(
        (
            p
            for p in root.iterdir()
            if re.fullmatch("[a-f0-9]{32}", p.name) and not p.is_symlink() and (p / "upload.json").is_file()
        ),
        key=lambda p: (p / "upload.json").stat().st_mtime,
        reverse=True,
    )
    rows = await asyncio.gather(*(asyncio.to_thread(upload_state, p) for p in folders[:100]))
    heartbeat = root / "heartbeat"
    online = heartbeat.is_file() and time.time() - heartbeat.stat().st_mtime < 90
    return R.success(
        data={
            "enabled": True,
            "online": online,
            "items": rows,
            "ai_enabled": bool(settings.COLLECTOR_AI_MODEL_ID),
        }
    )


@router.post("/uploads")
async def upload_package(request: Request):
    """流式接收单个 ZIP，API 不解压也不执行上传内容。"""
    root = inbox()
    if root is None:
        return R.error(240425, "未配置组件审核目录")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_PACKAGE:
            return R.error(240425, "组件包不能超过 8 MiB")
        data.extend(chunk)
    if not data.startswith(b"PK\x03\x04"):
        return R.error(240425, "请选择包含清单的 ZIP 文件")
    return await stage_package(request, root, data)


@router.post("/collector-drafts", summary="生成文章规则或 JSON 采集器并提交静态校验")
async def collector_draft(request: Request, body: DraftRequest):
    """生成操作只创建一个候选包，不执行页面请求、试跑或发布。"""
    root = inbox()
    if not root or not settings.COLLECTOR_AI_MODEL_ID:
        return R.error(240425, "请先配置组件审核目录和采集器生成模型")
    model = await get_mongodb().agent_models.find_one({"_id": settings.COLLECTOR_AI_MODEL_ID})
    if not model:
        return R.error(240425, "找不到采集器生成模型")
    try:
        data, sample = await generate_draft(body, model)
    except ValueError as exc:
        return R.error(240425, str(exc))
    return await stage_package(
        request,
        root,
        data,
        sample,
        origin="ai_" + body.template,
        policy=body.policy.model_dump() if body.policy else None,
    )


async def stage_package(
    request: Request,
    root: Path,
    data: bytes | bytearray,
    sample: dict | None = None,
    *,
    origin: str | None = None,
    policy: dict | None = None,
):
    """原子提交候选版本，审核服务只读取已完成写入的目录。

    Args:
        request: 提交者身份来源。
        root: 现有审核目录。
        data: 候选 ZIP 数据。
        sample: 自动生成的建议样本，审核人可替换。
        origin: 由服务端记录生成模板。
        policy: 与候选代码一致的分页策略，独立于可替换样本。
    """
    folder = root / uuid4().hex
    folder.mkdir()
    # 保留暂存根目录继承的组标记，确保审核账户能读取后续样本。
    folder.chmod(0o770 | (folder.stat().st_mode & 0o2000))
    row = {
        "id": folder.name,
        "sha256": hashlib.sha256(data).hexdigest(),
        "operator": str(request.state.auth_context.user.id),
        "at": datetime.now(timezone.utc).isoformat(),
    }
    if sample is not None:
        row.update(origin=origin, model_id=settings.COLLECTOR_AI_MODEL_ID)
        if "article_expectations" in sample.get("config", {}):
            row["requires_check"] = True
            if policy:
                row["policy"] = policy
            row["sample_pages"] = len(sample["config"]["article_expectations"]["pages"])
        elif "rule_expectations" in sample.get("config", {}):
            row["requires_check"] = True
        await asyncio.to_thread(
            (folder / "suggested.json").write_text, json.dumps(sample, ensure_ascii=False), encoding="utf8"
        )
    await asyncio.to_thread((folder / "package.zip").write_bytes, data)
    (folder / "upload.tmp").write_text(json.dumps(row), encoding="utf8")
    os.replace(folder / "upload.tmp", folder / "upload.json")
    return R.success(data=row)


@router.get("/uploads/{upload_id}")
async def review_detail(upload_id: str):
    """只向发布管理员展示已通过静态校验的候选代码。"""
    root = inbox()
    if not root or not re.fullmatch("[a-f0-9]{32}", upload_id):
        return R.error(240425, "上传记录无效")
    try:
        return R.success(data=await asyncio.to_thread(upload_state, root / upload_id, True))
    except (ValueError, OSError):
        return R.error(240425, "审核信息暂不可用")


@router.post("/uploads/{upload_id}/review")
async def review_upload(upload_id: str, body: Review, request: Request):
    """审核绑定当前摘要，只接受一次决定，试跑仅允许普通输入和脱敏样本。"""
    root = inbox()
    if not root or not re.fullmatch("[a-f0-9]{32}", upload_id):
        return R.error(240425, "上传记录无效")
    folder = root / upload_id
    retry = body.decision == "retry"
    try:
        row = await asyncio.to_thread(upload_state, folder, retry)
    except (OSError, ValueError):
        return R.error(240425, "上传记录无效")
    if row["sha256"] != body.sha256 or not (row.get("can_retry") if retry else row["state"] == "pending"):
        return R.error(240425, "当前版本无法审核，请刷新")
    approved = body.decision in ("approve", "retry")
    event = {
        "sha256": body.sha256,
        "operator": str(request.state.auth_context.user.id),
        "at": datetime.now(timezone.utc).isoformat(),
        "state": "testing" if approved else "rejected",
    }
    unique = uuid4().hex
    temp = folder / (unique + ".tmp")
    if approved:
        sample = body.sample
        if row.get("requires_check"):
            config = (sample or {}).get("config")
            key = (
                "article_expectations"
                if row["inspection"]["manifest"]["runtime"] == "python"
                else "rule_expectations"
            )
            minimum = row.get("sample_pages", 2)
            expected = config.get(key) if isinstance(config, dict) else None
            if (
                not isinstance(expected, dict)
                or not isinstance(expected.get("pages"), list)
                or len(expected["pages"]) < minimum
                or not isinstance(expected.get("articles"), dict)
                or not expected["articles"]
            ):
                return R.error(240425, f"请保留至少 {minimum} 页及文章预期，检查 {key}")
            if policy := row.get("policy"):
                pages = len(expected["pages"])
                requests = pages + (len(expected["articles"]) if row["origin"] == "ai_json_html" else 0)
                if pages > policy["max_pages"] or requests > policy["request_budget"]:
                    return R.error(
                        240425, f"样本需要 {pages} 页、{requests} 次请求，超过候选包的页数或请求预算"
                    )
        collector = row["inspection"].get("manifest", {}).get("type") == "collector"
        if (
            not sample
            or (collector and sample.get("outputs"))
            or any(
                not isinstance(sample.get(key, {}), dict)
                or any(
                    not isinstance(v, dict) or v.get("type") != "value" for v in sample.get(key, {}).values()
                )
                for key in ("inputs", "outputs")
            )
        ):
            return R.error(240425, "请输入脱敏 JSON 样本，禁止连接业务队列")
        try:
            payload = json.dumps(sample, ensure_ascii=False, allow_nan=False).encode()
        except ValueError:
            return R.error(240425, "样本必须是有效 JSON")
        if len(payload) > 1024 * 1024:
            return R.error(240425, "样本不能超过 1 MiB")
        event["sample"] = unique
        event["sample_sha256"] = hashlib.sha256(payload).hexdigest()
        if retry:
            package = folder / "package.zip"
            if package.is_symlink() or not package.is_file() or package.stat().st_size > MAX_PACKAGE:
                return R.error(240425, "原制品不可用，请重新上传")
            raw = await asyncio.to_thread(package.read_bytes)
            if hashlib.sha256(raw).hexdigest() != body.sha256:
                return R.error(240425, "原制品摘要已变化，请重新上传")
            # 每次失败只有一个后继目录，完整写入后原子登记，防止并发重复复测。
            child = retry_folder(folder)
            metadata = {
                key: row[key]
                for key in ("sha256", "origin", "model_id", "requires_check", "sample_pages", "policy")
                if key in row
            }
            metadata.update(
                id=child.name,
                retry_of=upload_id,
                attempt=row.get("attempt", 1) + 1,
                at=event["at"],
                operator=event["operator"],
                retry_environment=row["inspection"]["environment"],
            )
            with tempfile.TemporaryDirectory(prefix=".retry-", dir=root) as temp_dir:
                stage = Path(temp_dir)
                stage.chmod(0o770 | (stage.stat().st_mode & 0o2000))
                await asyncio.to_thread((stage / "package.zip").write_bytes, raw)
                (stage / (unique + ".json")).write_bytes(payload)
                (stage / "review.json").write_text(json.dumps(event), encoding="utf8")
                (stage / "upload.json").write_text(json.dumps(metadata), encoding="utf8")
                try:
                    stage.rename(child)
                except OSError:
                    if child.exists():
                        return R.error(240425, "该记录已提交复测，请刷新")
                    raise
            return R.success(data=metadata)
        (folder / (unique + ".json")).write_bytes(payload)
    temp.write_text(json.dumps(event), encoding="utf8")
    try:
        os.link(temp, folder / "review.json")
    except FileExistsError:
        return R.error(240425, "该上传已经审核")
    finally:
        temp.unlink(missing_ok=True)
    return R.success(data=event)
