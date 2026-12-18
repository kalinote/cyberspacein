"""分析协议迁移与盘点。默认只读，写入和恢复均须显式指定批次及数据库。"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import re
import zipfile
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import DuplicateKeyError

from app.core.config import settings
from app.core.permissions import PERMISSION_REGISTRY
from app.schemas.constants import NANOBOT_BUILTIN_WORKSPACE_ID
from app.service.analyst.skill_frontmatter import infer_file_type, parse_frontmatter, split_promoted_fields, validate_skill_name
from app.service.analyst.skill_upload import MAX_ZIP_BYTES, SkillUploadService
from app.service.nanobot.bootstrap.builtin_agent_prompts import _BUILTIN_CONTENT_BY_NAME, effective_seed
from app.utils.id_lib import generate_id


_SEEDS = {"workspace_id": NANOBOT_BUILTIN_WORKSPACE_ID, "type": "agent", "name": {"$in": list(_BUILTIN_CONTENT_BY_NAME)}}
_LEGACY = r"(?i)(?:\bspawn\b|\bmy\b|/(?:new|help|status|dream)\b|\.nanobot[/\\]|config\.json|file://)"
_BINDINGS = {
    "agent_prompt_templates": ["name", "system_prompt", "user_prompt", "updated_at"],
    "nanobot_agents": ["workspace_id", "prompt_template_id", "agent_builtin_prompt_ids", "skills", "tools", "mcp_servers"],
    "nanobot_workspaces": ["prompt_template_ids", "enabled_skills", "enabled_tools"],
    "nanobot_sessions": ["last_consolidated_seq", "workspace_id", "agent_id"],
}
_PERMISSIONS = [
    "approval:execute", "cancel:execute", "auto-approval:execute", "entity-fields:update", "external:execute",
    "report:read", "report:create", "report:update", "report:execute", "workspace-members:update", "pricing:update",
]


def fingerprint(value) -> str:
    """生成稳定的盘点或校验摘要，输出不含正文。"""
    serialized = json.dumps(value, default=str, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serialized.encode()).hexdigest()


async def duplicates(collection, fields, match=None) -> int:
    """按真实唯一索引及其部分条件统计冲突组数。"""
    pipeline = [
        {"$match": match or {}},
        {"$group": {"_id": {key: "$" + key for key in fields}, "n": {"$sum": 1}}},
        {"$match": {"n": {"$gt": 1}}}, {"$count": "groups"},
    ]
    rows = await collection.aggregate(pipeline, allowDiskUse=True).to_list(1)
    return rows[0]["groups"] if rows else 0


async def unmatched(collection, field, target, match=None) -> int:
    """检查已声明的关联是否缺失，历史问答允许没有任务。"""
    rows = await collection.aggregate([
        {"$match": {field: {"$nin": [None, ""]}, **(match or {})}},
        {"$lookup": {"from": target, "localField": field, "foreignField": "_id",
                     "pipeline": [{"$project": {"_id": 1}}], "as": "reference"}},
        {"$match": {"reference": []}}, {"$count": "total"},
    ]).to_list(1)
    return rows[0]["total"] if rows else 0


async def inventory(db) -> dict:
    """只读盘点 M0 至 M4，按真实身份授权计算权限变化。

    Args:
        db: 待核对的独立数据库连接，不触发建表或索引更新。
    Returns:
        仅包含计数和去标识化分组的数据，便于迁移前后比较。
    """
    active = {"enabled": True, "is_deleted": False}
    codes = {row["perm_key"] async for row in db.auth_permission_codes.find(active, {"perm_key": 1, "source": 1})
             if row.get("source") == "placeholder" or row.get("perm_key") in PERMISSION_REGISTRY}
    groups = {row["_id"]: set(row.get("permissions", [])) & codes
              async for row in db.auth_groups.find(active, {"permissions": 1})}
    roles, missing = Counter(), Counter()
    async for user in db.auth_users.find(active, {"groups": 1, "is_system": 1}):
        if user.get("is_system"):
            roles["system"] += 1
            continue
        rights = set().union(*(groups.get(key, set()) for key in user.get("groups", [])))
        if "operation:agent:agent:execute" in rights:
            roles["execute"] += 1
            missing.update(key for key in _PERMISSIONS if "operation:agent:" + key not in rights)
        elif "operation:agent:session:read" in rights:
            roles["read_only"] += 1
        else:
            roles["other"] += 1
        if "operation:agent:approval:execute" in rights:
            roles["approve"] += 1
    runs, approvals = db.nanobot_runs, db.nanobot_approvals
    tools, reports = db.nanobot_tool_executions, db.analysis_reports
    events = db.nanobot_agent_sse_events
    pending = {"status": "pending"}
    orphan_pending = await approvals.aggregate([
        {"$match": pending},
        {"$lookup": {"from": "nanobot_runs", "localField": "run_id", "foreignField": "_id",
                     "pipeline": [{"$match": {"active": True}}, {"$project": {"_id": 1}}], "as": "live"}},
        {"$match": {"live": []}}, {"$count": "total"},
    ]).to_list(1)
    partitions = []
    async for row in runs.aggregate([
        {"$group": {"_id": {"space": "$workspace_id", "agent": "$agent_id", "status": "$status"},
                    "count": {"$sum": 1}, "active": {"$sum": {"$cond": ["$active", 1, 0]}}}}
    ]):
        group = row.pop("_id")
        partitions.append({"group": fingerprint([group.get("space"), group.get("agent")])[:16],
                           "status": group.get("status"), **row})
    refs = {}
    for collection, fields in {
        "nanobot_memory_docs": ["content"], "agent_prompt_templates": ["system_prompt", "user_prompt"],
        "nanobot_skill_files": ["content"], "nanobot_agents": ["tools"], "nanobot_workspaces": ["enabled_tools"],
    }.items():
        refs[collection] = await db[collection].count_documents({"$or": [{key: {"$regex": _LEGACY}} for key in fields]})
    conflicts = {
        "generation": await duplicates(runs, ["session_id", "generation"]),
        "active_session": await duplicates(runs, ["session_id"], {"active": True}),
        "parallel_slot": await duplicates(runs, ["agent_id", "parallel_slot"], {"active": True, "parallel_slot": {"$gte": 0}}),
        "tool_call": await duplicates(tools, ["run_id", "tool_call_id"]),
        "operation": await duplicates(tools, ["operation_id"], {"operation_id": {"$type": "string"}}),
        "revision": await duplicates(reports, ["task_id", "revision"]),
        "submission": await duplicates(reports, ["run_id", "submission_id"]),
        "event": await duplicates(events, ["event_id"], {"event_id": {"$type": "string"}}),
        "pending_per_run": await duplicates(approvals, ["run_id"], pending),
    }
    return {
        "M0": {
            "roles": dict(roles), "not_granted_to_executors": dict(missing),
            "unowned": await db.nanobot_sessions.count_documents({"owner_user_id": {"$in": [None, ""]}}),
            "missing_user": await unmatched(runs, "initiator_user_id", "auth_users"),
            "missing_actor": await runs.count_documents({"active": True, "initiator_user_id": {"$in": [None, ""]}}),
            "missing_safe_mode": await runs.count_documents({"active": True, "safe_mode": None}),
            "runs": sorted(partitions, key=lambda x: (x["group"], str(x["status"]))),
        },
        "M1": {
            "legacy_references": refs,
            "legacy_commands": await db.nanobot_session_messages.count_documents(
                {"role": "user", "content": {"$regex": r"^/(new|help|status|dream)(?:\s|$)"}}),
            "workspaces_with_mcp": await db.nanobot_workspaces.count_documents({"enabled_mcp_servers": {"$nin": [None, [], {}]}}),
            "unlinked_agents": await unmatched(db.nanobot_agents, "workspace_id", "nanobot_workspaces"),
            "unlinked_templates": await unmatched(db.nanobot_agents, "prompt_template_id", "agent_prompt_templates"),
        },
        "M2": {
            "duplicates": conflicts,
            "legacy_active": await runs.count_documents({"active": True, "protocol_version": {"$ne": 2}}),
            "pending": await approvals.count_documents(pending),
            "orphan_pending": orphan_pending[0]["total"] if orphan_pending else 0,
            "resuming": await approvals.count_documents({"resume_pending": True}),
            "unfinished_checkpoints": await runs.count_documents({"active": True, "checkpoint": {"$nin": [None, {}]}}),
            "unknown": await tools.count_documents({"status": "unknown"}),
            "unconfirmed": await tools.count_documents({"status": "claimed"}),
        },
        "M3": {
            "totals": {key: await db[key].count_documents({}) for key in (
                "analysis_tasks", "analysis_reports", "analysis_run_snapshots", "analysis_artifacts", "nanobot_sessions",
                "nanobot_agents", "nanobot_memory_docs", "nanobot_skills", "nanobot_skill_files")},
            "unlinked_sessions": await unmatched(db.nanobot_sessions, "task_id", "analysis_tasks"),
            "unlinked_tasks": await unmatched(reports, "task_id", "analysis_tasks"),
            "unlinked_runs": await unmatched(reports, "run_id", "nanobot_runs"),
            "unversioned": await reports.count_documents({"revision": None}),
            "unsourced": await db.analysis_tasks.count_documents({"$or": [
                {"source.verified": {"$ne": True}},
                {"source.kind": {"$ne": "manual"}, "source.id": {"$in": [None, ""]}},
            ]}),
        },
        "M4": {
            "legacy": await events.count_documents({"event_id": None}),
            "expired": await events.count_documents({"created_at": {"$lte": datetime.now() - timedelta(hours=24)}}),
        },
    }

def approved_packages(raw: bytes, expected_sha256: str) -> list[dict]:
    """仅解析逐包核准的压缩包，全程不解压到本地、不加载脚本。

    Args:
        raw: 调用方选择的技能包内容。
        expected_sha256: 独立确认的完整压缩包摘要。
    Returns:
        复用上传服务格式解析的技能及完整子文件集合。
    """
    if not raw or len(raw) > MAX_ZIP_BYTES or hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("技能包大小或摘要不符")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        names = [item.filename.replace("\\", "/") for item in archive.infolist() if not item.is_dir()]
        if (sum(entry.file_size for entry in archive.infolist()) > MAX_ZIP_BYTES or len(names) > 512
                or len(set(names)) != len(names) or any(
                    name.startswith("/") or ":" in name or set(name.split("/")) & {"", ".", ".."} for name in names)):
            raise ValueError("技能包展开后过大、文件重名或路径不合法")
        files = SkillUploadService._collect_zip_entries(archive)
    packages = []
    seen = set()
    for entries in SkillUploadService._split_into_skill_packages(files):
        name, description, always, meta = split_promoted_fields(parse_frontmatter(entries["SKILL.md"]) or {})
        if validate_skill_name(name) or name in seen or not description:
            raise ValueError("技能名称无效、重复或缺少说明")
        seen.add(name)
        packages.append({"_id": generate_id(f"skill:{name}"), "name": name, "description": description,
                         "always": always, "meta": meta, "files": entries})
    return packages


async def verify_package(db, package: dict, batch: str, *, apply: bool) -> str:
    """校验同名技能，先写子文件，最后发布未绑定的元数据。

    Args:
        db: 目标数据库。
        package: 已校验的文件及元数据。
        batch: 仅可续写本批次中断的未发布文件。
        apply: 只读预演时为假。
    Returns:
        计数器键。同名、已绑定或已被人工编辑的对象绝不覆盖。
    """
    skill_id = package["_id"]
    meta = {k: v for k, v in package.items() if k != "files"}
    files = package["files"]
    current = await db.nanobot_skills.find_one({"$or": [{"_id": skill_id}, {"name": package["name"]}]})
    saved = {row["path"]: row async for row in db.nanobot_skill_files.find({"skill_id": skill_id})}
    if current:
        return "skipped" if all(current.get(k) == v for k, v in meta.items()) and (
            {k: v["content"] for k, v in saved.items()} == files
        ) else "conflicts"
    if (any(row.get("migration_batch") != batch or row.get("content") != files.get(path) for path, row in saved.items())
            or await db.nanobot_agents.find_one({"skills": skill_id}, {"_id": 1})
            or await db.nanobot_workspaces.find_one({"enabled_skills": skill_id}, {"_id": 1})):
        return "conflicts"
    if not apply:
        return "planned"
    now = datetime.now()
    fields = {"created_at": now, "updated_at": now, "migration_batch": batch}
    try:
        for path, content in sorted(files.items()):
            if path not in saved:
                await db.nanobot_skill_files.insert_one({
                    **fields, "skill_id": skill_id, "path": path, "content": content, "file_type": infer_file_type(path),
                })
        await db.nanobot_skills.insert_one({**meta, **fields})
    except DuplicateKeyError:
        return "conflicts"
    return "changed"


async def execute_migration(db, batch: str, mode: str = "dry-run", packages: list[dict] | None = None) -> dict:
    """执行预检、按版本迁移或精确恢复。

    Args:
        db: 已明确选择的数据库，调用前不执行自动初始化。
        batch: 可重入的批次编号。
        mode: dry-run、apply 或 restore。
        packages: 经摘要确认的技能，不改变工作区或引擎白名单。
    Returns:
        脱敏的盘点、执行计数、最后处理主键及停止原因。
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", batch) or mode not in {"dry-run", "apply", "restore"}:
        raise ValueError("迁移批次或模式无效")
    if mode == "restore" and packages:
        raise ValueError("恢复时不可附带技能包")
    audit = await inventory(db)
    result = {"batch": batch, "mode": mode, "from_version": 1, "to_version": 2, "last_id": None,
              "planned": 0, "changed": 0, "skipped": 0, "conflicts": 0, "failures": [], "inventory": audit,
              "unowned": audit["M0"]["unowned"], "packages": [fingerprint(item) for item in packages or []]}
    if any(audit["M2"]["duplicates"].values()):
        result["failures"].append("重复值阻止唯一索引生效")
    if audit["M2"]["legacy_active"] or audit["M2"]["orphan_pending"]:
        result["failures"].append("须先排空旧协议和核对孤立审批")
    if mode == "apply" and result["failures"]:
        return result
    backups, docs = db.analysis_migration_backups, db.nanobot_memory_docs
    if mode == "restore":
        result.update(from_version=2, to_version=1)
        # 只恢复内容和修改时间。新增技能未自动授权，保留供独立审查。
        result["retained_skills"] = await db.nanobot_skills.count_documents({"migration_batch": batch})
        if not await backups.find_one({"batch": batch, "kind": "batch"}):
            result["failures"].append("找不到迁移批次")
            return result
        cursor = backups.find({"batch": batch, "kind": "seed"}).sort("_id").batch_size(50)
    else:
        if mode == "apply":
            for item in packages or []:
                if await verify_package(db, item, batch, apply=False) == "conflicts":
                    result["conflicts"] += 1
            if result["conflicts"]:
                return result
            marker = {"_id": batch, "kind": "batch", "batch": batch, "packages": result["packages"]}
            await backups.update_one({"_id": batch}, {"$setOnInsert": {**marker, "at": datetime.now()}}, upsert=True)
            if not await backups.find_one(marker):
                raise ValueError("同批次技能清单发生变化")
            for collection, fields in _BINDINGS.items():
                async for row in db[collection].find({}, fields).batch_size(100):
                    key = f"{batch}:{collection}:{row['_id']}"
                    await backups.update_one({"_id": key}, {"$setOnInsert": {
                        "batch": batch, "kind": collection, "before": row, "hash": fingerprint(row),
                    }}, upsert=True)
        cursor = docs.find(_SEEDS).sort("_id").batch_size(50)
    async for row in cursor:
        if mode == "restore":
            original, expected = row.get("before"), row.get("after")
            if (not isinstance(original, dict) or not isinstance(expected, dict)
                    or row.get("before_hash") != fingerprint(original)
                    or row.get("after_hash") != fingerprint(expected)
                    or row["_id"] != f"{batch}:seed:{original.get('_id')}"
                    or original["_id"] != expected.get("_id")):
                result["conflicts"] += 1
                continue
            target = original
        else:
            original = {k: row.get(k) for k in ("_id", "name", "workspace_id", "type", "content", "updated_at")}
            new_content = effective_seed(row["name"], row.get("content") or "")
            if not new_content or new_content == row.get("content"):
                result["skipped"] += 1
                continue
            if mode == "dry-run":
                result["planned"] += 1
                continue
            key = f"{batch}:seed:{row['_id']}"
            # 与 MongoDB 的毫秒时间精度对齐，保证读回后的摘要一致。
            now = datetime.now()
            after = {**original, "content": new_content, "updated_at": now.replace(microsecond=now.microsecond // 1000 * 1000)}
            backup = await backups.find_one_and_update({"_id": key}, {"$setOnInsert": {
                "batch": batch, "kind": "seed", "before": original, "before_hash": fingerprint(original),
                "after": after, "after_hash": fingerprint(after),
            }}, upsert=True, return_document=True)
            if (backup.get("before") != original or backup.get("before_hash") != fingerprint(original)
                    or backup.get("after_hash") != fingerprint(backup.get("after"))
                    or backup["after"]["content"] != new_content):
                result["conflicts"] += 1
                continue
            expected, target = original, backup["after"]
        result["last_id"] = str(original["_id"])
        updated = await docs.update_one(expected, {"$set": {k: target[k] for k in ("content", "updated_at")}})
        if updated.modified_count:
            result["changed"] += 1
        elif await docs.find_one(target, {"_id": 1}):
            result["skipped"] += 1
        else:
            result["conflicts"] += 1
    for item in packages or []:
        outcome = await verify_package(db, item, batch, apply=mode == "apply")
        result[outcome] += 1
    if mode != "dry-run":
        await backups.update_one({"_id": batch}, {"$set": {
            "last_result": {k: v for k, v in result.items() if k != "inventory"}, "finished_at": datetime.now()
        }})
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True)
    parser.add_argument("--batch", required=True)
    parser.add_argument("--mode", choices=("dry-run", "apply", "restore"), default="dry-run")
    parser.add_argument("--skill-package", type=Path)
    parser.add_argument("--sha256", help="已核准的技能包 SHA-256")
    args = parser.parse_args()
    if args.database != settings.MONGODB_DB_NAME or not args.database:
        parser.error("目标数据库与当前环境配置不一致")
    if bool(args.skill_package) != bool(args.sha256):
        parser.error("技能包和核准摘要必须同时指定")
    options = {"serverSelectionTimeoutMS": 5000}
    if settings.MONGODB_USERNAME and settings.MONGODB_PASSWORD:
        options.update(username=settings.MONGODB_USERNAME, password=settings.MONGODB_PASSWORD)
    with asyncio.Runner() as runner:
        client = AsyncIOMotorClient(settings.MONGODB_URL, io_loop=runner.get_loop(), **options)
        try:
            approved = []
            if args.skill_package:
                with args.skill_package.open("rb") as stream:
                    approved = approved_packages(stream.read(MAX_ZIP_BYTES + 1), args.sha256)
            report = runner.run(execute_migration(client[args.database], args.batch, args.mode, approved))
            print(json.dumps(report, ensure_ascii=False))
            raise SystemExit(2 if report["conflicts"] or report["failures"] else 0)
        except Exception as exc:
            # 不将数据库异常中的连接串、正文和键值带入终端或流水线日志。
            print(json.dumps({"batch": args.batch, "mode": args.mode, "failures": [type(exc).__name__]}))
            raise SystemExit(1) from None
        finally:
            client.close()
