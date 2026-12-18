"""本机浏览器经真实 HTTP、SSE、Worker 和临时数据库验证正式调查闭环。"""

import asyncio
import os
from pathlib import Path
from secrets import token_urlsafe

import pytest

from app.core.config import settings
from app.models.auth.user import UserModel
from app.service.analyst.runtime_worker import AnalystRuntimeWorker
from app.service.auth.session import create_user_session
from isolated_http import isolated_api
from test_investigation import submission
from test_worker import create_request


@pytest.mark.skipif(os.environ.get("CSI_ANALYSIS_BROWSER") != "1", reason="另需同源前端构建与本机浏览器")
async def test_desktop_mobile_investigation(database, runtime, sample, monkeypatch):
    """验证双端路由、审批恢复、报告签收及两轮独立的业务操作记录。

    用随机身份密钥和仅监听回环地址的服务隔离登录态，关闭应用启动钩子，
    防止连接默认业务库。每个视口都必须经过新建、等待、审批和发布。
    """
    frontend = Path(__file__).resolve().parents[4] / "csi-front"
    assert (Path(os.environ["ANALYSIS_LOCAL_DIST"]) / "index.html").is_file()
    monkeypatch.setattr(settings, "AUTH_SECRET_KEY", token_urlsafe(48))
    token, session = await create_user_session(await UserModel.get("user"), login_ip=None, user_agent="双端验收")
    responses, calls = runtime
    for n in (1, 2):
        responses.extend([create_request(n), submission(n, sample), "完成调查"])
    worker = AnalystRuntimeWorker()
    async with isolated_api() as port:
        process = None
        try:
            await worker.start()
            env = {k: v for k, v in os.environ.items() if k.upper() in {
                "PATH", "NODE_PATH", "TEMP", "TMP", "SYSTEMROOT", "HOME", "USERPROFILE", "APPDATA",
                "LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "ANALYSIS_LOCAL_DIST", "ANALYSIS_UI_DIR",
            }}
            env.update(ANALYSIS_LOCAL_PORT=str(port), ANALYSIS_LOCAL_TOKEN=token,
                       ANALYSIS_LOCAL_SESSION=session.id)
            process = await asyncio.create_subprocess_exec(
                "node", "tests/acceptance/analysis-live.mjs", cwd=frontend, env=env,
            )
            assert await asyncio.wait_for(process.wait(), timeout=160) == 0
            assert not responses and len(calls) == 6
            assert await database.analysis_tasks.count_documents({"published_revision": 1}) == 2
            assert await database.analysis_reports.count_documents({"status": "published"}) == 2
            assert await database.nanobot_runs.count_documents({"status": "completed", "resume_count": 1}) == 2
            assert await database.nanobot_approvals.count_documents({"resolver_user_id": "user"}) == 2
            assert await database.evidence_agent_requests.count_documents({}) == 2
        finally:
            if process and process.returncode is None:
                process.kill()
                await process.wait()
            await worker.stop()
