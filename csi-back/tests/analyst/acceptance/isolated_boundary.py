"""仅在临时库验收时停在两次持久化之间，等待测试父进程强制终止。"""

import asyncio
import os
import re
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from app.core.config import settings
from app.db import mongodb
from app.service.analyst.hitl import HitlService
from app.service.analyst.runtime_store import AnalystRuntimeStore
from app.service.analyst.runtime_worker import AnalystRuntimeWorker
from app.service.analyst.service import AnalystService, OpenAICompatProvider
from app.service.analyst.tool_execution_store import AnalystToolExecutionStore
from app.service.nanobot.providers.base import LLMResponse, ToolCallRequest


async def hold(*args, **kwargs):
    """通知父进程本次写入已生效，禁止通过正常退栈触发补偿。"""
    (Path(tempfile.gettempdir()) / "reached").touch()
    await asyncio.Event().wait()


async def fixed_reply(*args, **kwargs):
    """每一段只允许发起对应的模型请求，恢复必须复用已有响应。"""
    usage = {"prompt_tokens": 5, "completion_tokens": 3}
    if stage == "suspend":
        call = ToolCallRequest("boundary", "evidence_create", {
            "title": "中断验收", "reason": "核对重复写入", "template": "blank", "request_id": "boundary-1",
        })
        return LLMResponse("", tool_calls=[call], finish_reason="tool_calls", usage=usage)
    if stage == "terminal":
        return LLMResponse("中断恢复完成", usage=usage)
    raise AssertionError("恢复过程中不应重复进行推理")


if __name__ == "__main__":
    if (os.environ.get("CSI_ANALYSIS_ACCEPTANCE") != "1"
            or not re.fullmatch(r"csi_analysis_test_[0-9a-f]{32}", settings.MONGODB_DB_NAME)):
        raise RuntimeError("仅允许使用临时验收库")
    stage, run_id = sys.argv[1:]
    cls, method = {
        "suspend": (HitlService, "project_waiting"),
        "decision": (HitlService, "requeue"),
        "write": (AnalystToolExecutionStore, "succeed"),
        "terminal": (AnalystService, "finalize_persistent_run"),
    }[stage]
    with (asyncio.Runner() as loop, patch.object(cls, method, staticmethod(hold)),
          patch.object(OpenAICompatProvider, "chat_with_retry", fixed_reply),
          patch.object(OpenAICompatProvider, "chat_stream_with_retry", fixed_reply)):
        loop.run(mongodb.init_mongodb())
        try:
            if stage == "decision":
                run = loop.run(AnalystRuntimeStore.get(run_id))
                loop.run(HitlService.submit_decisions(
                    run.agent_id, run.session_id, run.pending_approval["approval_request_id"],
                    [{"action": "approve"}], "reviewer",
                ))
            else:
                worker = AnalystRuntimeWorker()
                claimed = loop.run(AnalystRuntimeStore.claim_next(worker.worker_id))
                assert claimed and claimed.id == run_id
                loop.run(worker._execute_run(claimed))
            raise RuntimeError("没有到达指定持久化边界")
        finally:
            loop.run(mongodb.close_mongodb())
