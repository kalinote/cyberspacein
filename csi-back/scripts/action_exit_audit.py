"""只读核对行动、制品和执行器，切换前可要求自研平台就绪。"""

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from pymongo import MongoClient
from pymongo.errors import PyMongoError
from redis import Redis
from redis.exceptions import RedisError


def verified(release, cid, versions, environment=None):
    """核对历史或生效指针与当前可用的审核目录记录。"""
    if not isinstance(release, dict) or release.get("component_id") != cid:
        return False
    if environment and release.get("environment") != environment:
        return False
    item = versions.get(cid, {}).get(release.get("version"))
    return bool(item and item.get("release") == release and item.get("approved") and item.get("tested"))


def inventory(db, versions, baseline, *, expected=None, worker=None):
    """分开统计旧平台在途任务、历史依赖、目录覆盖和待人工核查项。

    Args:
        db: 只读 CSI 数据库，不初始化 ODM 或创建索引。
        versions: 已校验的本机候选目录。
        baseline: 原普通组件标识集合。
        expected: 首次切换时需要核对的部署清单，按组件标识索引。
        worker: 执行服务在 Redis 的有效心跳。
    Returns:
        返回阻断原因及历史统计，不读取业务输入或推断外部平台已排空。
    """
    from app.core.config import settings
    from app.schemas.constants import COLLECTOR_COMPONENT_ID
    from app.service.component.catalog import LEGACY_DEFAULT, _LEGACY_KEYWORD, require_local_components

    ordinary = set(baseline)
    ordinary.update(db.action_nodes.distinct("related_components", {"is_deleted": {"$ne": True}}))
    ordinary.discard(COLLECTOR_COMPONENT_ID)
    active = {}
    invalid = []
    blockers = []
    unresolved_runs = []
    unresolved_actions = []
    environments = set()
    for row in db.local_components.find({"mode": "activate"}, {"release": 1, "capabilities": 1}):
        cid = row["_id"]
        if verified(row.get("release"), cid, versions):
            active[cid] = row
            environments.add(row["release"]["environment"])
        else:
            invalid.append(cid)
    gaps = {}
    for site in sorted(LEGACY_DEFAULT):
        cid = "collector_" + site
        required = {"default", "keyword"} if site in _LEGACY_KEYWORD else {"default"}
        row = active.get(cid)
        modes = set()
        if row:
            manifest = versions[cid][row["release"]["version"]]["manifest"]
            if manifest.get("type") == "collector" and manifest.get("id") == site:
                modes = set(manifest["capabilities"]).intersection(row.get("capabilities", []))
        if required - modes:
            gaps[site] = sorted(required - modes)

    runtime_lock = (worker or {}).get("environment")
    counts = {"Crawlab": Counter(), "Scrapy": Counter()}
    historical = Counter()
    fields = {
        "component_id": 1,
        "execution_backend": 1,
        "status": 1,
        "local_release": 1,
        "collector_releases": 1,
    }
    for run in db.component_runs.find({}, fields):
        cid = run.get("component_id")
        group = cid == COLLECTOR_COMPONENT_ID
        local = run.get("execution_backend") == "local"
        if not local:
            historical[cid or "未知组件"] += 1
        sites = run.get("collector_releases") or {}
        if group:
            valid = bool(sites) and all(
                verified(rel, "collector_" + site, versions, runtime_lock) for site, rel in sites.items()
            )
        else:
            valid = verified(run.get("local_release"), cid, versions, runtime_lock)
        unfinished = run.get("status") not in {"succeeded", "failed", "cancelled", "timed_out"}
        if unfinished and (not local or not valid):
            unresolved_runs.append(str(run.get("_id", "未知")))
        for target in ("Crawlab", "Scrapy") if group else ("Crawlab",):
            report = counts[target]
            if not local:
                report["旧平台运行"] += 1
                if unfinished:
                    report["旧平台未确认结束"] += 1
            elif not valid:
                report["本机运行制品待核对"] += 1

    prefix = "execution_plan_snapshot.nodes.execution"
    projection = {prefix + ".driver": 1, "status": 1}
    for key in ("component_ids", "execution_backends", "local_releases", "collector_catalog"):
        projection[prefix + ".config.component." + key] = 1
    for action in db.action_instances.find({"is_deleted": {"$ne": True}}, projection):
        nodes = (action.get("execution_plan_snapshot") or {}).get("nodes")
        unfinished = action.get("status") not in {
            "completed",
            "partially_completed",
            "failed",
            "cancelled",
            "timeout",
            "stopped",
        }
        issue = None
        if nodes is None:
            for report in counts.values():
                report["执行计划缺失"] += 1
            issue = "执行计划缺失"
        for node in nodes or []:
            execution = node.get("execution") or {}
            if execution.get("driver") not in {"component", "backend_native", "subflow"}:
                issue = "节点驱动缺失或无效"
                for report in counts.values():
                    report["组件快照缺失"] += 1
            if execution.get("driver") != "component":
                continue
            config = (execution.get("config") or {}).get("component") or {}
            if unfinished:
                try:
                    require_local_components(config)
                except ValueError as exc:
                    issue = str(exc)
            if not config.get("component_ids"):
                for report in counts.values():
                    report["组件快照缺失"] += 1
            for cid in config.get("component_ids") or []:
                group = cid == COLLECTOR_COMPONENT_ID
                if group:
                    # 选中站点在运行时才确定，允许冻结目录保留未选中的停用记录。
                    sites = config.get("collector_catalog") or {}
                    missing = (
                        (config.get("execution_backends") or {}).get(cid) != "local"
                        or not any(sites.values())
                        or any(
                            rel is not None
                            and not verified(
                                {k: v for k, v in rel.items() if k != "capabilities"},
                                "collector_" + site,
                                versions,
                                runtime_lock,
                            )
                            for site, rel in sites.items()
                        )
                    )
                else:
                    missing = (config.get("execution_backends") or {}).get(cid) != "local" or not verified(
                        (config.get("local_releases") or {}).get(cid), cid, versions, runtime_lock
                    )
                if missing and not issue:
                    issue = "原执行平台或制品已不可用"
                for target in ("Crawlab", "Scrapy") if group else ("Crawlab",):
                    if missing:
                        counts[target]["依赖旧平台或缺少制品的节点快照"] += 1
                    if unfinished and (missing or group):
                        counts[target]["未结束行动中需复核路由的节点"] += 1

        if issue and unfinished:
            unresolved_actions.append({"行动": str(action.get("_id", "未知")), "原因": issue})

    if settings.CRAWLAB_ENABLED:
        blockers.append("未关闭旧平台开关")
    if invalid:
        blockers.append("部分生效版本缺少匹配的审核和试跑记录")
    if len(environments) != 1:
        blockers.append("生效制品必须使用同一个执行环境")
    if baseline - active.keys():
        blockers.append("基础组件尚未全部发布")
    if gaps:
        blockers.append("采集站点或模式尚未全部覆盖")
    if unresolved_runs or unresolved_actions:
        blockers.append("仍有未结束且无法在新平台继续的运行或行动")
    mismatches = []
    schedules = []
    if expected is not None:
        for cid, record in expected.items():
            release = active.get(cid, {}).get("release", {})
            if any(release.get(key) != record[key] for key in ("version", "sha256")):
                mismatches.append(cid)
        if mismatches:
            blockers.append("已发布组件与本次部署清单不一致")
        if not worker or worker.get("draining") or worker.get("environment") not in environments:
            blockers.append("执行器离线、排空中或与生效环境不匹配")
        # 仅启用中的计划阻止首次放行，未引用的旧组件定义单独列出。
        definitions = {
            row["_id"]: set(row.get("related_components") or []) - {COLLECTOR_COMPONENT_ID}
            for row in db.action_nodes.find({"is_deleted": {"$ne": True}}, {"related_components": 1})
        }
        enabled = list(
            db.action_schedules.find({"enabled": True, "is_deleted": {"$ne": True}}, {"blueprint_id": 1})
        )
        blueprints = {
            row["_id"]: row.get("graph", {}).get("nodes", [])
            for row in db.action_blueprints.find(
                {
                    "_id": {"$in": list({item["blueprint_id"] for item in enabled})},
                    "is_deleted": {"$ne": True},
                },
                {"graph.nodes.data.definition_id": 1},
            )
        }
        for schedule in enabled:
            nodes = blueprints.get(schedule["blueprint_id"])
            if not nodes or any(
                (key := node.get("data", {}).get("definition_id")) not in definitions
                or definitions[key] - active.keys()
                for node in nodes
            ):
                schedules.append(str(schedule["_id"]))
        if schedules:
            blockers.append("启用中的计划引用缺失的蓝图、节点或未发布组件")

    return {
        "结论": "只读检查，仅统计 CSI 数据。上线前仍需确认旧平台已排空并完成业务验收",
        "阻断项": blockers,
        "生效记录异常": sorted(invalid),
        "与清单不符": sorted(mismatches),
        "未结束的异常运行": {"总数": len(unresolved_runs), "示例": unresolved_runs[:20]},
        "未结束的异常行动": {"总数": len(unresolved_actions), "示例": unresolved_actions[:20]},
        "需处理的计划": {"总数": len(schedules), "示例": schedules[:20]},
        "生效环境数": len(environments),
        "Crawlab": {
            "资源目录仍使用旧平台": settings.CRAWLAB_ENABLED and not settings.LOCAL_COMPONENT_RESOURCES,
            "普通组件未覆盖": sorted(ordinary - active.keys()),
            "历史运行按组件": dict(historical),
            "计数": dict(counts["Crawlab"]),
            "另行核对": [
                "平台实际在途任务",
                "不可重放的旧记录已保留",
                "执行环境、绑定和回滚演练",
            ],
        },
        "Scrapy": {
            "站点缺少模式": gaps,
            "计数": dict(counts["Scrapy"]),
            "另行核对": ["真实站点和登录态", "混选、固定代理和文件导出", "隔离队列投递与入库"],
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, help="核对当前部署配置中的数据库名")
    parser.add_argument("--packages", help="本次部署的 packages.json，使用 - 从标准输入读取")
    parser.add_argument("--require-ready", action="store_true", help="存在阻断项时以退出码 1 结束")
    args = parser.parse_args()
    if args.require_ready and not args.packages:
        parser.error("上线检查必须提供本次部署的 packages.json")
    # 仅取部署环境的只读配置，不让脚本触发服务待重启配置的应用或回滚。
    with TemporaryDirectory() as temp:
        os.environ["CSI_SYSTEM_CONFIG_FILE"] = str(Path(temp) / "audit.json")
        from app.core.config import settings
        from app.service.component.catalog import read_catalog
    if not args.database or args.database != settings.MONGODB_DB_NAME:
        parser.error("目标数据库与当前配置不一致")
    options = {}
    if settings.MONGODB_USERNAME and settings.MONGODB_PASSWORD:
        options.update(username=settings.MONGODB_USERNAME, password=settings.MONGODB_PASSWORD)
    try:
        expected = worker = None
        if args.packages:
            from app.api.v1.endpoints.action.local import _HEARTBEAT
            from app.service.component.catalog import LEGACY_DEFAULT

            raw = sys.stdin.buffer.read() if args.packages == "-" else Path(args.packages).read_bytes()
            rows = json.loads(raw.decode("utf-8-sig"))
            records = {row["component_id"]: row for row in rows}
            baseline = {cid for cid in records if not cid.startswith("collector_")}
            required = baseline | {"collector_" + site for site in LEGACY_DEFAULT}
            if len(records) != len(rows) or len(baseline) != 7 or required - records.keys():
                parser.error("清单必须包含 7 个基础组件和 10 个生产站点，不能有重复标识")
            expected = {cid: records[cid] for cid in required}
            credentials = {"password": settings.REDIS_PASSWORD} if settings.REDIS_PASSWORD else {}
            with Redis.from_url(
                settings.REDIS_URL, socket_timeout=5, socket_connect_timeout=5, **credentials
            ) as cache:
                worker = json.loads(cache.get(_HEARTBEAT) or "{}")
        else:
            manifests = (Path(__file__).resolve().parents[2] / "base_components").glob("*/manifest.json")
            baseline = {json.loads(path.read_bytes())["component_id"] for path in manifests}
            if len(baseline) < 7:
                parser.error("请通过 --packages 提供部署清单或在完整工作区执行")
        path = Path(settings.LOCAL_COMPONENT_CATALOG)
        versions = read_catalog() if settings.LOCAL_COMPONENT_CATALOG and path.is_file() else {}
        with MongoClient(settings.MONGODB_URL, serverSelectionTimeoutMS=5000, **options) as client:
            result = inventory(client[args.database], versions, baseline, expected=expected, worker=worker)
    except (PyMongoError, RedisError, OSError, ValueError, KeyError, TypeError, AttributeError):
        parser.error("无法核对数据库、心跳或制品目录，请检查只读权限、清单和数据格式")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.require_ready and result["阻断项"]:
        raise SystemExit(1)
