"""文件库运维命令。仅 inspect 和试算可在关闭写入时运行。"""

import argparse
import asyncio
from contextlib import AsyncExitStack
from datetime import datetime, timezone
import json
import os
from pathlib import Path

import aioboto3
from elasticsearch import AsyncElasticsearch
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import ValidationError

if __name__ == "__main__":
    os.environ["CSI_PROCESS_ROLE"] = "file-catalog"

from app.core.config import settings
from app.service.files.catalog import ensure_indexes
from app.service.files.migration import Scanner, control, enqueue, job_view
from app.service.files.plans import COMMANDS, Plan, inspect_scope, signature
from app.service.files.policy import ES_TYPES, policy
from app.service.files.recovery import recover
from app.service.files.gaps import check_gaps
from app.service.files.previews import derive
from app.service.files.storage import private_write_options
from app.service.files.duplicates import verify_duplicates
from app.service.files.periodic import check_private, periodic


async def run(args):
    """执行明确的只读盘点、试算或已授权写入，不启动 API、Beanie 和业务调度器。

    Args:
        args: 已解析的命令行参数，写模式必须显式传入目标数据库。
    """
    binding = policy()
    cmd = args.command
    write = args.mode == "apply"
    if cmd in {"init", "pause", "cancel", "resume", "retry", "worker", "incremental", "daily"} and not write:
        raise ValueError("运行管理操作必须显式使用 --mode apply")
    if write and (binding.config.scan_mode != "apply" or args.database != settings.MONGODB_DB_NAME):
        raise ValueError("写入未启用或数据库名称未明确匹配")
    if cmd == "inspect" and write:
        raise ValueError("盘点命令只允许读取")
    if cmd not in {"inspect", "status"} and binding.config.scan_mode == "off":
        raise ValueError("目录扫描未启用，试算可设置 FILES_SCAN_MODE=dry_run")
    if args.report and args.report.exists():
        raise ValueError("报告路径已存在，请选择新文件")
    auth = {}
    if settings.MONGODB_USERNAME and settings.MONGODB_PASSWORD:
        auth = {"username": settings.MONGODB_USERNAME, "password": settings.MONGODB_PASSWORD}
    async with AsyncExitStack() as stack:
        mongo = AsyncIOMotorClient(settings.MONGODB_URL, **auth, maxPoolSize=4, serverSelectionTimeoutMS=5000)
        stack.callback(mongo.close)
        db = mongo[settings.MONGODB_DB_NAME]
        if cmd == "init":
            await ensure_indexes(db)
            return {"initialized": True}
        if cmd in {"pause", "cancel", "resume", "retry"}:
            return job_view(await control(db, args.run, cmd, "cli"))
        if cmd == "status":
            job = await db.file_jobs.find_one({"_id": args.run, "kind": "scan"})
            if not job:
                raise ValueError("任务不存在")
            return job_view(job)
        if cmd in ("recover-online", "check-gaps", "derive", "verify-duplicates", "incremental", "daily", "check-private"):
            plan = None
        elif cmd == "worker":
            query = {
                "kind": "scan",
                "$or": [
                    {"status": "queued"},
                    {"status": "running", "lease_until": {"$lte": datetime.now(timezone.utc)}},
                ],
            }
            if args.run:
                query["_id"] = args.run
            job = await db.file_jobs.find_one(query, sort=[("created_at", 1)])
            if not job:
                return {"status": "idle"}
            plan = Plan.model_validate(job["plan"])
        else:
            action = cmd if cmd != "inspect" else args.action or ("inventory" if args.prefix else "references")
            plan = Plan(
                command=action,
                scope=args.scope,
                prefix=args.prefix,
                ids=args.ids,
                start=args.start,
                end=args.end,
                page_size=args.page_size,
                max_objects=args.max_objects,
                max_bytes=args.max_bytes,
                seconds=args.seconds,
                tier=args.tier,
                parent=args.run,
                reason=args.reason,
            )
        es, client = None, None
        if (
            cmd in {"recover-online", "check-gaps", "incremental", "daily", "check-private"}
            or plan is not None and (
                plan.scope in ES_TYPES
                or plan.command in {"revert-catalog", "reconcile", "repair"}
                or plan.scope == "edit"
            )
        ):
            es = await stack.enter_async_context(
                AsyncElasticsearch(
                    hosts=[settings.ELASTICSEARCH_URL],
                    max_retries=1,
                    request_timeout=30,
                    basic_auth=(settings.ELASTICSEARCH_USER, settings.ELASTICSEARCH_PASSWORD)
                    if settings.ELASTICSEARCH_USER
                    else None,
                    verify_certs=False,
                    ssl_show_warn=False,
                )
            )
        if plan is None or plan.command in ("inventory", "verify") or cmd == "inspect" and plan.prefix:
            options = private_write_options(binding) if cmd == "derive" and write else {}
            client = await stack.enter_async_context(
                aioboto3.Session().client(
                    "s3",
                    endpoint_url=settings.COS_ENDPOINT,
                    region_name=settings.COS_REGION,
                    aws_access_key_id=settings.COS_ACCESS_KEY_ID,
                    aws_secret_access_key=settings.COS_SECRET_ACCESS_KEY,
                    **options,
                )
            )
        if cmd in {"incremental", "daily"}:
            start = datetime.fromisoformat(args.start) if args.start else None
            return await periodic(db, es, client, binding, daily=cmd == "daily", bootstrap=start)
        if cmd == "check-private":
            if args.ids or args.start or args.end or args.prefix or args.scope:
                raise ValueError("私有盘点只接受固定的采集媒体范围")
            return await check_private(db, es, client, binding, write=write, limit=args.max_objects,
                                       seconds=args.seconds, max_bytes=args.max_bytes)
        if cmd == "verify-duplicates":
            if args.ids or args.start or args.end or args.scope:
                raise ValueError("重复核验不接受来源过滤或任意位置")
            return await verify_duplicates(db, client, binding, args)
        if cmd == "derive":
            return await derive(db, client, binding, args)
        if cmd == "check-gaps":
            return await check_gaps(db, es, client, binding, args)
        if cmd == "recover-online":
            return await recover(
                db, es, client, binding, write=write, limit=args.max_objects,
                seconds=args.seconds, age=args.min_age, run=args.run,
            )
        if cmd == "inspect":
            return await inspect_scope(plan, binding, db, es, client, args.sample_limit)
        if cmd != "worker":
            expected = await signature(plan, binding, db, es)
            if (write or args.plan) and args.plan != expected:
                raise ValueError("计划指纹未提供或不一致，请用 inspect 核对当前范围")
            job = await enqueue(db, plan, expected, "cli", write=write)
            if args.queue:
                if not write:
                    raise ValueError("试算不会创建队列任务")
                return job_view(job)
        result = await Scanner(db, es, client, binding, write=write).execute(job)
        result["mode"] = args.mode
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command", choices=("inspect", "init", *COMMANDS, "status", "pause", "cancel", "resume", "retry", "worker", "recover-online", "check-gaps", "derive", "verify-duplicates", "incremental", "daily", "check-private")
    )
    parser.add_argument("--for", dest="action", choices=COMMANDS, help="盘点指定动作的范围并生成指纹")
    parser.add_argument("--scope", "--owner-type", default="", help="来源类型或对账方向 objects / references")
    parser.add_argument("--prefix", default="", help="已受管的单一键前缀，以 / 结尾")
    parser.add_argument("--id", dest="ids", action="append", default=[], help="指定 ES 实体 UUID，verify 时指定受管文件 ID，可重复")
    parser.add_argument("--start", help="增量起点，带时区，包含")
    parser.add_argument("--end", help="增量终点，带时区，不包含")
    parser.add_argument("--page-size", type=int, default=100)
    parser.add_argument("--max-objects", "--limit", type=int, default=1000)
    parser.add_argument("--max-bytes", type=int, default=0)
    parser.add_argument("--sample-limit", type=int, default=10)
    parser.add_argument("--seconds", type=int, default=300, help="每次领取后的最长运行时间")
    parser.add_argument("--tier", choices=("head", "sha256"), default="head")
    parser.add_argument("--min-age", type=int, default=300, help="补偿仅处理超过指定秒数未更新的待办，至少 60 秒")
    parser.add_argument("--mode", choices=("dry_run", "apply"), default="dry_run")
    parser.add_argument("--database", help="写入时再次指定配置中的数据库名称")
    parser.add_argument("--plan", help="同一参数范围的 inspect 计划指纹")
    parser.add_argument("--reason", default="", help="只对原批次发生指定异常的记录执行修复")
    parser.add_argument("--run", default="", help="任务编号或关联原批次")
    parser.add_argument("--queue", action="store_true", help="只登记授权任务，等待 worker 领取")
    parser.add_argument("--report", type=Path, help="将脱敏结果另存至不存在的文件")
    args = parser.parse_args()
    try:
        report = asyncio.run(run(args))
        rendered = json.dumps(report, ensure_ascii=False, default=str, indent=2)
        if args.report:
            with args.report.open("x", encoding="utf-8") as output:
                output.write(rendered + "\n")
        print(rendered)
        if report.get("status") in {"failed", "partial"}:
            raise SystemExit(2)
    except ValidationError:
        parser.error("计划参数不合法，请核对采样数量、时间范围与来源类型")
    except ValueError as exc:
        parser.error(str(exc)[:150])
    except Exception as exc:
        parser.error(f"文件任务失败（{type(exc).__name__}），请检查连接、授权与计划范围")
