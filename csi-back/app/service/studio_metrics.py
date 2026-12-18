"""分析运行采样，不保存提示词或生成内容。"""

import asyncio
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from loguru import logger

from app.core.config import settings
from app.db.mongodb import get_mongodb
from app.service.analyst.context import get_current_run_id


async def record_call(spec, response, first=None, *, action_run=None):
    """按实际返回的模型调用记录用量，子任务保留所属 Run 和独立标识。"""
    run = action_run or get_current_run_id()
    db = get_mongodb()
    if not run or db is None:
        return
    try:
        usage = response.usage or {}
        session = "" if action_run else str(spec.session_key or "")
        model = spec.get_default_model() if action_run else spec.model
        await asyncio.wait_for(
            db.studio_calls.insert_one(
                {
                    "_id": uuid4().hex,
                    "run": run,
                    "model": model,
                    "at": datetime.now(),
                    "child": session if session.startswith("sub:") else "",
                    "first": first,
                    "calls": 1,
                    "tools": len(response.tool_calls or []),
                    "input": int(
                        usage.get("prompt_tokens") or usage.get("input_tokens") or 0
                    ),
                    "output": int(
                        usage.get("completion_tokens")
                        or usage.get("output_tokens")
                        or 0
                    ),
                    "cached": int(
                        usage.get("cached_tokens")
                        or usage.get("cache_read_input_tokens")
                        or 0
                    ),
                    "metered": int(bool(usage)),
                }
            ),
            timeout=1,
        )
    except Exception:
        logger.warning("模型用量采集失败，运行编号 {}", run)


async def analysis_queue_status(session_filter: dict | None = None) -> dict:
    """按可见会话统计当前排队情况，无执行端时只报告脱敏的队列告警。"""
    db = get_mongodb()
    now = datetime.now()
    match = {"active": True, "status": "queued", "dispatch_ready": True, **(session_filter or {})}
    counts = await db.nanobot_runs.aggregate([
        {"$match": match},
        {"$group": {"_id": None, "queued": {"$sum": 1}, "oldest": {"$min": "$queued_at"}}},
    ]).to_list(1)
    if not counts:
        return {"queued": 0, "oldest_seconds": 0, "offline": False}
    cutoff = max(settings.NANOBOT_RUNTIME_LEASE_SECONDS, 3 * settings.NANOBOT_RUNTIME_HEARTBEAT_SECONDS)
    alive = await db.analysis_workers.find_one(
        {"heartbeat": {"$gt": now - timedelta(seconds=cutoff)}, "protocol_version": 2}, {"_id": 1}
    )
    seconds = max(0, int((now - (counts[0]["oldest"] or now)).total_seconds()))
    return {"queued": counts[0]["queued"], "oldest_seconds": seconds, "offline": not alive and seconds >= cutoff}


async def sample_process(key: str):
    """按进程 CPU 时间增量采样单核占用率及常驻内存。"""
    db = get_mongodb()
    if db is None:
        return
    try:
        rss = None
        if sys.platform.startswith("linux"):
            rss = int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf(
                "SC_PAGE_SIZE"
            )
        elif sys.platform == "win32":
            import ctypes

            counters = (ctypes.c_size_t * 12)()
            size = ctypes.sizeof(counters)
            if ctypes.windll.psapi.GetProcessMemoryInfo(
                ctypes.c_void_p(-1), counters, size
            ):
                rss = counters[2 if ctypes.sizeof(ctypes.c_size_t) == 8 else 3]
        now, cpu = time.monotonic(), time.process_time()
        old = await asyncio.wait_for(
            db.studio_processes.find_one({"_id": key}), timeout=1
        )
        percent = None
        if old and now > old["clock"] and cpu >= old["cpu"]:
            percent = round(100 * (cpu - old["cpu"]) / (now - old["clock"]), 2)
        await asyncio.wait_for(
            db.studio_processes.replace_one(
                {"_id": key},
                {
                    "cpu": cpu,
                    "clock": now,
                    "percent": percent,
                    "rss": rss,
                    "at": datetime.now(),
                },
                upsert=True,
            ),
            timeout=1,
        )
    except Exception:
        logger.warning("进程资源采样失败")
