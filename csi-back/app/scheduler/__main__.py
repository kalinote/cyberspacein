import asyncio
import signal
import sys
from contextlib import AsyncExitStack, suppress

from loguru import logger

from app.core.logging_config import setup_logging
from app.db.mongodb import close_mongodb, init_mongodb
from app.db.redis import close_redis, init_redis
from app.service.action.schedule import ActionScheduleService

logger = logger.bind(name=__name__)


async def run_scheduler() -> None:
    """统一管理行动运行时的外部连接、后台消费者和调度循环。"""
    from app.db.elasticsearch import close_elasticsearch, init_elasticsearch
    from app.db.rabbitmq import close_rabbitmq, init_rabbitmq
    from app.scheduler.runtime import run_action_runtime
    from app.service.action.log import ActionLogService
    from app.service.alert_source_bootstrap import register_builtin_alert_sources
    from app.service.debug_output_runtime import DebugOutputRuntimeWorker
    from app.service.entity_content_analysis_runtime import EntityContentAnalysisRuntimeWorker
    from app.service.native_nodes import register_builtin_native_nodes

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):
            loop.add_signal_handler(signum, stop_event.set)
    async with AsyncExitStack() as stack:
        for initialize, close in (
            (init_mongodb, close_mongodb),
            (init_redis, close_redis),
            (init_elasticsearch, close_elasticsearch),
            (init_rabbitmq, close_rabbitmq),
        ):
            stack.push_async_callback(close)
            await initialize()
        register_builtin_alert_sources()
        register_builtin_native_nodes()
        await ActionLogService.ensure_storage()
        for worker in (EntityContentAnalysisRuntimeWorker(), DebugOutputRuntimeWorker()):
            stack.push_async_callback(worker.stop)
            await worker.start()
        logger.info("行动调度器已启动")
        await run_action_runtime(stop_event)
    logger.info("行动调度器已停止")


async def healthcheck() -> int:
    """通过 Redis 心跳检查行动调度器是否在线。"""
    try:
        await init_redis()
        online, _, _ = await ActionScheduleService.scheduler_status()
        return 0 if online else 1
    except Exception:
        return 1
    finally:
        await close_redis()


def main() -> None:
    """解析命令并启动调度器或执行健康检查。"""
    setup_logging()
    if len(sys.argv) > 1 and sys.argv[1] == "healthcheck":
        raise SystemExit(asyncio.run(healthcheck()))
    asyncio.run(run_scheduler())


if __name__ == "__main__":
    main()
