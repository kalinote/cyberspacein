"""仅为进程重启和本机浏览器验收提供的回环 HTTP 服务。"""

import asyncio
import os
import re
import socket
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn

from app.core.config import settings
from app.db import mongodb
from app.main import app


@asynccontextmanager
async def isolated_api():
    """在当前验收库上提供本机 API，禁用长期业务进程的初始化钩子。

    Yields:
        随机绑定的回环端口。退出时停止服务，释放监听套接字。
    """
    if not re.fullmatch(r"csi_analysis_test_[0-9a-f]{32}", mongodb.get_mongodb().name):
        raise RuntimeError("仅允许在临时验收库启动服务")
    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="warning", access_log=False))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("本机验收服务启动失败")
                    await asyncio.sleep(0.05)
            yield sock.getsockname()[1]
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, timeout=10)


async def serve_acceptance():
    """子进程仅连接临时 MongoDB，并将已绑定端口传给启动它的测试。"""
    if (os.getenv("CSI_ANALYSIS_ACCEPTANCE") != "1" or not os.getenv("AUTH_SECRET_KEY")
            or not re.fullmatch(r"csi_analysis_test_[0-9a-f]{32}", settings.MONGODB_DB_NAME)):
        raise RuntimeError("需要随机验收库和独立签名配置")
    try:
        await mongodb.init_mongodb()
        async with isolated_api() as port:
            path = Path(tempfile.gettempdir()) / "analysis-api.port"
            path.with_suffix(".tmp").write_text(str(port), encoding="ascii")
            path.with_suffix(".tmp").replace(path)
            await asyncio.Event().wait()
    finally:
        await mongodb.close_mongodb()


if __name__ == "__main__":
    asyncio.run(serve_acceptance())
