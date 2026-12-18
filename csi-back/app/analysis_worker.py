"""独立分析 Worker 入口。API 负责配置、权限、模板和定期维护。"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import tempfile
import time
from contextlib import AsyncExitStack, suppress
from pathlib import Path

_HEALTH = Path(tempfile.gettempdir()) / "csi-analysis-worker.heartbeat"


async def run_worker() -> None:
    """独立初始化分析必需的服务，先停领任务再按逆序释放连接。"""
    from loguru import logger

    from app.core.config import settings
    from app.core.system_config import system_config_manager
    from app.core.logging_config import setup_logging
    from app.db import (
        close_elasticsearch, close_mongodb, close_redis, init_elasticsearch, init_mongodb, init_redis,
    )
    from app.service.analyst.runtime_worker import AnalystRuntimeWorker
    from app.utils.cos import close_cos, init_cos
    from app.utils.embedding import close_embedding_client, init_embedding_client

    setup_logging()
    settings.validate_analyst_runtime()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        with suppress(NotImplementedError):
            loop.add_signal_handler(signum, stop.set)
    async with AsyncExitStack() as resources:
        for connect, close in (
            (init_mongodb, close_mongodb), (init_redis, close_redis), (init_elasticsearch, close_elasticsearch),
            (init_cos, close_cos), (init_embedding_client, close_embedding_client),
        ):
            resources.push_async_callback(close)
            await connect()
        worker = AnalystRuntimeWorker()
        resources.push_async_callback(worker.stop)
        await worker.start()
        try:
            while not stop.is_set():
                try:
                    await asyncio.to_thread(system_config_manager.refresh_analysis_runtime)
                except Exception:
                    logger.warning("同步已生效的运行配置失败，保留原值，下轮重试")
                if worker.last_poll and loop.time() - worker.last_poll < max(15, 2 * settings.NANOBOT_RUNTIME_POLL_SECONDS):
                    _HEALTH.write_text(worker.worker_id, encoding="utf-8")
                with suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=3)
        finally:
            _HEALTH.unlink(missing_ok=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["healthcheck"]:
        raise SystemExit(0 if _HEALTH.exists() and time.time() - _HEALTH.stat().st_mtime < 30 else 1)
    os.environ["CSI_PROCESS_ROLE"] = "analysis-worker"
    asyncio.run(run_worker())
