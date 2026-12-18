"""独立 Worker 启动与部署角色验收。"""

import asyncio
import json
import os
import sys
from hashlib import sha256
from pathlib import Path
from secrets import token_urlsafe

import httpx
import yaml
from aiohttp import web
from aiohttp.test_utils import TestServer
from redis.asyncio import Redis

from app.core.config import settings
from app.service.analyst.event_bus import AnalystEventBus
from app.service.analyst.hitl import HitlService
from app.service.analyst.runtime_worker import AnalystRuntimeWorker
from app.service.analyst.service import AnalystService
from app.models.auth.user import UserModel
from app.schemas.agent.agent import AnalysisInvocationRef
from app.service.auth.session import create_user_session
from app.service.nanobot.providers.base import LLMResponse, ToolCallRequest
from app.utils import cos
from isolated_http import isolated_api
from test_worker import create_request, execute_next


def test_compose_process_roles():
    """配置中仅有独立分析进程默认领取任务。"""
    services = yaml.safe_load((Path(__file__).parents[3] / "docker-compose.yaml").read_text("utf-8"))["services"]
    api = services["csi-back-api"]["environment"]
    worker = services["csi-analysis-worker"]
    assert api["CSI_ANALYSIS_WORKER_MODE"] == "separate" and api["NANOBOT_RUNTIME_WORKER_ENABLED"] == "false"
    assert worker["command"] == ["python", "-m", "app.analysis_worker"]
    assert worker["healthcheck"]["test"] == ["CMD", *worker["command"], "healthcheck"]
    assert worker["environment"]["CSI_SYSTEM_CONFIG_FILE"] == api["CSI_SYSTEM_CONFIG_FILE"]
    assert "csi-action-scheduler" in services


def stream_reply(delta, n):
    """按本项目适配器格式返回固定模型片段和用量。"""
    stream = []
    for index, part in enumerate([delta, {}]):
        reason = ("tool_calls" if "tool_calls" in delta else "stop") if index else None
        data = {"id": f"model-{n}", "created": 1, "model": "fixture", "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": part, "finish_reason": reason}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8}}
        stream.append("data: " + json.dumps(data))
    return web.Response(text="\n\n".join(stream + ["data: [DONE]", ""]), content_type="text/event-stream")


def worker_options(database, tmp_path):
    """为每个分析进程隔离配置、心跳文件及临时目录。"""
    assert database.name.startswith("csi_analysis_test_")
    environment = dict(os.environ, MONGODB_DB_NAME=database.name, TEMP=str(tmp_path), TMP=str(tmp_path),
                       TMPDIR=str(tmp_path), CSI_SYSTEM_CONFIG_FILE=str(tmp_path / "system-config.json"),
                       COS_ACCESS_KEY_ID="", COS_SECRET_ACCESS_KEY="", EMBEDDING_MODEL_URL="http://127.0.0.1:1",
                       EMBEDDING_MODEL_API_KEY="invalid", NANOBOT_RUNTIME_WORKER_CONCURRENCY="2")
    environment.update(TIKTOKEN_CACHE_DIR="", NANOBOT_RUNTIME_POLL_SECONDS="0.2",
                       NANOBOT_RUNTIME_HEARTBEAT_SECONDS="1", NANOBOT_RUNTIME_LEASE_SECONDS="5",
                       NANOBOT_RUNTIME_MAX_ATTEMPTS="1", NO_PROXY="localhost,127.0.0.1")
    return dict(env=environment, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)


async def test_process_health(database, tmp_path):
    """只在验收库启动独立进程并验证心跳和就绪状态。"""
    command = [sys.executable, "-B", "-m", "app.analysis_worker"]
    options = worker_options(database, tmp_path)
    check = await asyncio.create_subprocess_exec(*command, "healthcheck", **options)
    assert await check.wait() == 1
    child = await asyncio.create_subprocess_exec(*command, **options)
    try:
        async with asyncio.timeout(65):
            while not (tmp_path / "csi-analysis-worker.heartbeat").exists():
                assert child.returncode is None, "独立 Worker 意外退出"
                await asyncio.sleep(0.25)
        heartbeat = await database.analysis_workers.find_one({})
        assert heartbeat and heartbeat["capacity"] == 2 and heartbeat["protocol_version"] == 2
        assert heartbeat["_id"] == (tmp_path / "csi-analysis-worker.heartbeat").read_text("utf-8")
        check = await asyncio.create_subprocess_exec(*command, "healthcheck", **options)
        assert await check.wait() == 0
        assert not (tmp_path / "system-config.json").exists()
    finally:
        if child.returncode is None:
            child.terminate()
        await child.wait()


async def test_multi_process_restart_and_two_decisions(database, runtime, tmp_path, monkeypatch):
    """两个真实 Worker 竞争并跨退出恢复，只调用本机固定响应端点。

    在第一次审批挂起后强制退出两个子进程。间隔超过两倍租约后，通过
    新 API 实例提交决定。末次模型生成时单独重启 API，验证租约及计量不变。
    再投递一项待审任务，停止独立进程并由同版本内嵌 Worker 接管。
    """
    calls = []
    generating, release = asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(settings, "AUTH_SECRET_KEY", token_urlsafe(48))
    headers = {}
    for uid in ("user", "reviewer"):
        token, _ = await create_user_session(await UserModel.get(uid), login_ip=None, user_agent="进程验收")
        headers[uid] = {"Authorization": "Bearer " + token}

    async def complete(request):
        """在环回地址提供符合本项目适配器格式的固定流。"""
        payload = await request.json()
        n = len(calls) + 1
        calls.append([item["role"] for item in payload["messages"]])
        if n in {1, 2, 4}:
            args = {"title": f"进程验收{n}", "request_id": f"process-{n}", "reason": "验收", "template": "trace"}
            delta = {"role": "assistant", "tool_calls": [{
                "index": 0, "type": "function", "id": f"tc{n}",
                "function": {"name": "evidence_create", "arguments": json.dumps(args)},
            }]}
        else:
            generating.set()
            await asyncio.wait_for(release.wait(), timeout=65)
            delta = {"role": "assistant", "content": "跨进程验收完成"}
        return stream_reply(delta, n)

    server = web.Application()
    server.router.add_post("/v1/chat/completions", complete)
    redis = Redis.from_url(settings.REDIS_URL, password=settings.REDIS_PASSWORD or None, socket_connect_timeout=3)
    processes = []
    command = [sys.executable, "-B", "-m", "app.analysis_worker"]

    api_processes = []

    async def restart_api():
        """复用随机签名配置，重启独立 API 并等待新端口可用。"""
        if api_processes:
            api_processes[-1].terminate()
            await api_processes[-1].wait()
        path = tmp_path / f"api-{len(api_processes)}"
        path.mkdir()
        options = worker_options(database, path)
        options["env"].update(AUTH_SECRET_KEY=settings.AUTH_SECRET_KEY, CSI_ANALYSIS_WORKER_MODE="separate",
                              NANOBOT_RUNTIME_WORKER_ENABLED="false")
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-B", "-m", "tests.analyst.acceptance.isolated_http", **options
        )
        api_processes.append(child)
        marker = path / "analysis-api.port"
        async with asyncio.timeout(60):
            while not marker.exists():
                assert child.returncode is None, "独立 API 启动失败"
                await asyncio.sleep(0.2)
        return "http://127.0.0.1:" + marker.read_text(encoding="ascii") + settings.API_V1_STR + "/agent"

    async def start_process():
        """启动独立实例，每次使用新的临时心跳目录。"""
        path = tmp_path / str(len(processes))
        path.mkdir()
        child = await asyncio.create_subprocess_exec(*command, **worker_options(database, path))
        processes.append(child)
        async with asyncio.timeout(75):
            while not (path / "csi-analysis-worker.heartbeat").exists():
                assert child.returncode is None, "独立进程启动失败"
                await asyncio.sleep(0.2)

    async def wait_run(status, resumed):
        """先等状态与投影一并完成，再模拟进程中断。"""
        async with asyncio.timeout(40):
            while True:
                run = await database.nanobot_runs.find_one({"_id": ref.run_id})
                if run["status"] == status and run["resume_count"] == resumed and not run["projection_pending"]:
                    return run
                assert run["active"] or run["status"] == status, (run["status"], run.get("error_message"))
                await asyncio.sleep(0.1)

    async with (TestServer(server, host="127.0.0.1") as local,
                httpx.AsyncClient(trust_env=False, timeout=15) as api):
        await database.agent_models.update_one({"_id": "model"}, {"$set": {"base_url": str(local.make_url("/v1"))}})
        keys = []
        try:
            url, _ = await asyncio.gather(restart_api(), start_process())
            await start_process()
            initial = await api.post(url + "/start", json={"agent_id": "agent", "user_prompt": "跨进程调查"},
                                     headers=headers["user"])
            assert initial.json()["code"] == 0
            ref = AnalysisInvocationRef.model_validate(initial.json()["data"])
            keys.append(AnalystEventBus.stream_key("agent", ref.session_id))
            for turn in range(2):
                run = await wait_run("awaiting_approval", turn)
                assert run["generation"] == 1 and not run["lease_token"] and not run["worker_id"]
                if turn == 0:
                    for child in processes:
                        child.terminate()
                        await child.wait()
                    url, _ = await asyncio.gather(restart_api(), asyncio.sleep(10.2))
                    assert await database.nanobot_runs.count_documents({"status": "awaiting_approval"}) == 1
                decision = {"agent_id": "agent", "session_id": ref.session_id, "decisions": [{"action": "approve"}],
                            "approval_request_id": run["pending_approval"]["approval_request_id"]}
                for _ in range(2):
                    result = await api.post(url + "/approve", json=decision, headers=headers["reviewer"])
                    assert result.json()["code"] == 0
                if turn == 0:
                    # 审批已持久化但尚无可执行进程，必须保留在原代次上等待恢复。
                    assert await database.nanobot_runs.count_documents({"status": "queued", "resume_count": 1}) == 1
                    await start_process()
            await asyncio.wait_for(generating.wait(), timeout=30)
            active = await database.nanobot_runs.find_one({"_id": ref.run_id})
            url = await restart_api()
            same = await database.nanobot_runs.find_one({"_id": ref.run_id})
            assert active["lease_token"] and active["lease_token"] == same["lease_token"]
            assert active["worker_id"] == same["worker_id"] and same["resume_count"] == 2
            release.set()
            final = await wait_run("completed", 2)
            current = await api.get(url + "/runs/" + ref.run_id, params={
                "session_id": ref.session_id, "agent_id": "agent",
            }, headers=headers["user"])
            assert current.json()["data"]["result"]["task_outcome"] == "succeeded"
            assert final["budget"]["used"]["model_calls"] == len(calls) == 3
            assert final["budget"]["used"]["tokens"] == 24
            assert final["waiting_seconds"] > 10 and final["failure_count"] == 0
            assert final["result"]["user_markdown"] == "跨进程验收完成"
            assert await database.nanobot_session_messages.count_documents({"role": "user"}) == 1
            assert await database.nanobot_tool_executions.count_documents({"status": "succeeded"}) == 2
            assert await database.nanobot_approvals.count_documents({"status": "approved"}) == 2
            assert await database.nanobot_runs.count_documents({"active": True}) == 0

            # 回退部署方式时，已有的审批和检查点仍归属于同一个 Run。
            pending = await api.post(url + "/start", json={"agent_id": "agent", "user_prompt": "回退接管"},
                                     headers=headers["user"])
            ref = AnalysisInvocationRef.model_validate(pending.json()["data"])
            keys.append(AnalystEventBus.stream_key("agent", ref.session_id))
            before = await wait_run("awaiting_approval", 0)
            for child in (processes[-1], api_processes[-1]):
                child.terminate()
                await child.wait()
            responses, embedded_calls = runtime
            responses.append("内嵌进程已接管")
            embedded = AnalystRuntimeWorker()
            async with isolated_api() as port:
                url = f"http://127.0.0.1:{port}{settings.API_V1_STR}/agent"
                decision = {"agent_id": "agent", "session_id": ref.session_id, "decisions": [{"action": "approve"}],
                            "approval_request_id": before["pending_approval"]["approval_request_id"]}
                result = await api.post(url + "/approve", json=decision, headers=headers["reviewer"])
                assert result.json()["code"] == 0
                assert await database.nanobot_runs.count_documents({"status": "queued"}) == 1
                try:
                    await embedded.start()
                    after = await wait_run("completed", 1)
                    assert after["generation"] == before["generation"] and after["failure_count"] == 0
                    assert after["result"]["user_markdown"] == "内嵌进程已接管"
                    assert after["budget"]["used"]["model_calls"] == 2
                    assert len(embedded_calls) == 1 and len(calls) == 4
                    assert await database.nanobot_approvals.count_documents({"status": "pending"}) == 0
                    assert await database.nanobot_runs.count_documents({"active": True}) == 0
                    assert await database.evidence_agent_requests.count_documents({"run_id": ref.run_id}) == 1
                finally:
                    await embedded.stop()
        finally:
            release.set()
            for child in processes + api_processes:
                if child.returncode is None:
                    child.terminate()
                    await child.wait()
            if keys:
                await redis.delete(*keys)
            await redis.aclose()


async def test_hard_exit_at_commit_boundaries(database, runtime, tmp_path):
    """在同一次调查的四个边界强制退出子进程，核对恢复及业务写入。

    调用方在每段仅运行一次。新进程必须依据数据库中的状态恢复，
    不允许从先前的进程对象、异常清理或父进程的模型响应取得进度。
    """
    ref = await AnalystService.start_agent("agent", "突然退出", initiator_user_id="user")
    for stage in ("suspend", "decision", "write", "terminal"):
        path = tmp_path / stage
        path.mkdir()
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-B", "-m", "tests.analyst.acceptance.isolated_boundary", stage, ref.run_id,
            **worker_options(database, path),
        )
        try:
            async with asyncio.timeout(60):
                while not (path / "reached").exists():
                    assert child.returncode is None, f"未抵达中断点 {stage}"
                    await asyncio.sleep(0.1)
        finally:
            if child.returncode is None:
                child.kill()
            await child.wait()
        run = await database.nanobot_runs.find_one({"_id": ref.run_id})
        assert run["generation"] == 1
        if stage == "suspend":
            assert run["status"] == "awaiting_approval" and run["projection_pending"] and not run["lease_token"]
            assert await database.nanobot_approvals.count_documents({}) == 0
        elif stage == "decision":
            assert run["status"] == "awaiting_approval"
            assert await database.nanobot_approvals.count_documents({"resume_pending": True}) == 1
        elif stage == "write":
            assert run["status"] == "running"
            assert await database.evidence_chains.count_documents({}) == 1
            assert await database.nanobot_tool_executions.count_documents({"status": "claimed"}) == 1
            await asyncio.sleep(5.2)
        else:
            assert run["status"] == "completed" and run["projection_pending"]
            assert await database.nanobot_agent_sse_events.count_documents({"event": "result"}) == 0
        await AnalystRuntimeWorker()._reap_expired_runs()
        if stage == "suspend":
            assert await database.nanobot_approvals.count_documents({"status": "pending"}) == 1
        elif stage in {"decision", "write"}:
            assert await database.nanobot_runs.count_documents({"status": "queued", "active": True}) == 1
    await AnalystRuntimeWorker()._reap_expired_runs()
    final = await database.nanobot_runs.find_one({"_id": ref.run_id})
    assert not final["projection_pending"] and not final["active"] and final["failure_count"] == 1
    assert final["result"]["user_markdown"] == "中断恢复完成"
    assert final["budget"]["used"]["model_calls"] == 2 and final["budget"]["used"]["tool_calls"] == 1
    assert await database.nanobot_sessions.count_documents({"active_run_id": None, "status": "completed"}) == 1
    assert await database.nanobot_session_messages.count_documents({"role": "user"}) == 1
    assert await database.nanobot_approvals.count_documents({"status": "approved"}) == 1
    assert await database.nanobot_approvals.count_documents({"status": "pending"}) == 0
    assert await database.nanobot_agent_sse_events.count_documents({"event": "result"}) == 1
    assert await database.nanobot_tool_executions.count_documents({"status": "succeeded"}) == 1
    assert await database.evidence_chains.count_documents({}) == 1


async def test_cross_process_artifact_paging(database, runtime, tmp_path, monkeypatch):
    """通过本机 S3 兼容端点验证真实 SDK 的私有附件传输。

    长结果由第一个实例生成。停在审批后换用独立进程，后者仅凭运行上下文
    和附件编号分段取回全文。HTTP 服务只接受本次的测试桶与随机对象键。
    """
    uploads, parts, prompts = {}, [], []
    bucket = "analysis-local"

    async def storage(request):
        """实现本次验收需要的私有对象上传、元数据及分段下载。"""
        name = request.match_info.get("name")
        if not name:
            return web.Response(status=200)
        assert request.headers.get("Authorization", "").startswith("AWS")
        if request.method == "PUT":
            assert request.headers["x-amz-acl"] == "private"
            assert name not in uploads
            uploads[name] = await request.read()
            return web.Response(status=200)
        data = uploads[name]
        if request.method == "GET" and request.headers.get("Range"):
            start, end, _ = request.http_range.indices(len(data))
            return web.Response(body=data[start:end], status=206,
                                headers={"Content-Range": f"bytes {start}-{end - 1}/{len(data)}"})
        return web.Response(body=data)

    async def read_next(request):
        """从模型实际收到的工具结果获取下一段起点，禁止把对象路径带入提示词。"""
        messages = (await request.json())["messages"]
        prompts.append(str(messages))
        n = len(prompts)
        offset = 0
        if n > 1:
            page = json.loads([row for row in messages if row["role"] == "tool"][-1]["content"])
            assert page["artifact_id"] == artifact["_id"] and page["sha256"] == artifact["sha256"]
            assert page["offset"] == sum(len(text) for text in parts)
            parts.append(page["content"])
            offset = page["next_offset"]
        if offset is None:
            return stream_reply({"role": "assistant", "content": "分段读取完成"}, n)
        args = {"artifact_id": artifact["_id"], "offset": offset, "limit": 8192}
        return stream_reply({"role": "assistant", "tool_calls": [{
            "index": 0, "type": "function", "id": f"page-{n}",
            "function": {"name": "read_artifact", "arguments": json.dumps(args)},
        }]}, n)

    server = web.Application()
    server.router.add_head(f"/{bucket}", storage)
    path = f"/{bucket}/analysis/private/{{name}}"
    server.router.add_put(path, storage)
    server.router.add_get(path, storage)
    server.router.add_post("/v1/chat/completions", read_next)
    responses, calls = runtime
    source = "业务长结果📝" * 3300
    await database.nanobot_skills.insert_one({"_id": "verify", "name": "核对", "always": False})
    await database.nanobot_skill_files.insert_many([
        {"skill_id": "verify", "path": file, "file_type": "reference", "content": text}
        for file, text in [("SKILL.md", "资料"), ("references/long.txt", source)]
    ])
    await database.nanobot_agents.update_one({}, {"$set": {"skills": ["verify"]}, "$push": {"tools": "use_skill"}})
    await database.nanobot_workspaces.update_one({}, {
        "$set": {"enabled_skills": ["verify"]}, "$push": {"enabled_tools": "use_skill"}
    })
    responses.extend([LLMResponse("", tool_calls=[ToolCallRequest(
        "long-input", "use_skill", {"skill_id": "verify", "path": "references/long.txt"},
    )], finish_reason="tool_calls"), create_request(1)])
    async with TestServer(server, host="127.0.0.1") as local:
        config = dict(COS_ENDPOINT=str(local.make_url("/")).rstrip("/"), COS_BUCKET_NAME=bucket,
                      COS_ACCESS_KEY_ID="local", COS_SECRET_ACCESS_KEY="local", COS_REGION="us-east-1")
        for field, value in config.items():
            monkeypatch.setattr(settings, field, value)
        await database.agent_models.update_one({"_id": "model"}, {"$set": {"base_url": str(local.make_url("/v1"))}})
        await cos.init_cos()
        try:
            ref = await AnalystService.start_agent("agent", "长附件验收", initiator_user_id="user")
            run = await execute_next()
        finally:
            await cos.close_cos()
        assert run.status.value == "awaiting_approval" and len(uploads) == 1
        artifact = await database.analysis_artifacts.find_one({"run_id": ref.run_id, "state": "ready"})
        assert artifact and artifact["_id"] in str(calls[-1]) and "analysis/private/" not in str(calls)
        assert artifact["bytes"] == len(uploads[artifact["_id"]]) and source in uploads[artifact["_id"]].decode()
        await HitlService.submit_decisions(
            "agent", ref.session_id, run.pending_approval["approval_request_id"], [{"action": "approve"}], "reviewer",
        )
        options = worker_options(database, tmp_path)
        options["env"].update(config)
        redis = Redis.from_url(settings.REDIS_URL, password=settings.REDIS_PASSWORD or None, socket_connect_timeout=3)
        child = await asyncio.create_subprocess_exec(sys.executable, "-B", "-m", "app.analysis_worker", **options)
        try:
            async with asyncio.timeout(90):
                while True:
                    assert child.returncode is None
                    current = await database.nanobot_runs.find_one({"_id": ref.run_id})
                    if not current["active"] and not current["projection_pending"]:
                        break
                    await asyncio.sleep(0.2)
            assert current["status"] == "completed" and current["result"]["user_markdown"] == "分段读取完成"
            assert current["resume_count"] == 1 and len(parts) >= 3 and len(uploads) == 1
            assert sha256("".join(parts).encode()).hexdigest() == artifact["sha256"]
            assert not any("analysis/private/" in prompt for prompt in prompts)
        finally:
            if child.returncode is None:
                child.terminate()
            await child.wait()
            await redis.delete(AnalystEventBus.stream_key("agent", ref.session_id))
            await redis.aclose()
