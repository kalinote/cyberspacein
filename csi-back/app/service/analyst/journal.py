"""持久化模型响应、按调用去重的工具回执及本轮预算。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import time
from dataclasses import asdict
from datetime import datetime
from uuid import uuid4

from app.db.mongodb import get_mongodb
from app.service.analyst.execution import AnalysisExecutionError
from app.service.analyst import context
from app.service.analyst.access import authorize_run
from app.service.analyst.snapshot import digest
from app.service.nanobot.providers.base import LLMResponse, ProviderRequestStopped, ToolCallRequest
from app.service.nanobot.utils.helpers import estimate_prompt_tokens


LIMITS = {"tokens", "seconds", "model_calls", "tool_calls", "external_calls", "failures", "cost_micros"}


def combine_limits(*policies: dict | None) -> dict:
    """各层上限取最小正整数，缺省仅计量。"""
    merged = {}
    for policy in policies:
        for key, value in (policy or {}).items():
            if key not in LIMITS or type(value) is not int or value <= 0:
                raise ValueError("分析预算必须是支持的正整数上限")
            merged[key] = min(value, merged.get(key, value))
    return merged


class BudgetExceeded(ProviderRequestStopped):
    """本轮剩余预算不足以启动新调用。"""


class RunJournal:
    """每个租约独立的执行记录，只有 Run 上已确认的引用参与恢复。"""

    def __init__(self, run, workspace, executor):
        self.run = run
        self.run_id = run.id
        self.lease = run.lease_token
        self.executor = executor
        self.db = get_mongodb()
        self.state = run.checkpoint
        self.budget = run.budget or {}
        self.limits = combine_limits(workspace.budget_limits, self.budget.get("limits"))
        self.budget["limits"] = self.limits
        self.used = self.budget.setdefault("used", {})
        self.reserved = self.budget.setdefault("reserved", {})
        self.lock = asyncio.Lock()
        self.start = time.monotonic()
        self.prior = self.used.get("seconds", 0)
        if run.last_claimed_at:
            self.prior += max(0, (datetime.now() - run.last_claimed_at).total_seconds())
        self.executor.write_outcome = self.state.get("write_outcome")
        self.executor.rejected_targets.update(self.state.get("rejected_targets", []))
        self.model_key = ""
        self.price = self.budget.get("price")

    async def persist(self, phase: str) -> None:
        """在当前租约与取消意图下原子提交检查点和预算。"""
        self.used["seconds"] = self.prior + time.monotonic() - self.start
        self.state.update(phase=phase, seq=self.state.get("seq", 0) + 1,
                          completion=context.get_current_task_completion(),
                          write_outcome=self.executor.write_outcome,
                          rejected_targets=sorted(self.executor.rejected_targets))
        now = datetime.now()
        self.state["budget_at"] = now
        changes = {"checkpoint": self.state, "budget": self.budget, "updated_at": now}
        if self.state.get("effective_tools_hash"):
            changes["snapshot.effective_tools_hash"] = self.state["effective_tools_hash"]
        changed = await self.db.nanobot_runs.update_one(
            {"_id": self.run_id, "active": True, "lease_token": self.lease, "status": "running",
             "desired_state": "running", "lease_expires_at": {"$gt": now}},
            {"$set": changes},
        )
        if not changed.matched_count:
            raise AnalysisExecutionError("运行已停止或当前租约失效，拒绝提交检查点")

    async def _store(self, kind: str, key: str, data: dict) -> None:
        """先写入不可变步骤，只有后续租约校验成功才对恢复可见。"""
        step_id = uuid4().hex
        await self.db.nanobot_run_steps.insert_one({
            "_id": step_id, "run_id": self.run_id, "created_at": datetime.now(),
            "generation": self.run.generation, "kind": kind, "key": key, "data": data,
        })
        self.state[kind][key] = step_id

    async def _load(self, kind: str, key: str):
        """只读取属于当前运行和同一代次的确切步骤。"""
        ref = self.state[kind].get(key)
        if not ref:
            return None
        row = await self.db.nanobot_run_steps.find_one({
            "_id": ref, "run_id": self.run_id, "generation": self.run.generation, "kind": kind, "key": key,
        })
        if not row:
            raise AnalysisExecutionError("已确认的运行步骤缺失，停止自动重试")
        return row["data"]

    def _reserve(self, key: str, amounts: dict) -> None:
        """保留未知费用的历史预留量，重试仍需足够的新额度。"""
        if key.startswith("m") and key in self.reserved:
            self.budget["billing_uncertain"] = True
        self.used["seconds"] = self.prior + time.monotonic() - self.start
        for resource, maximum in self.limits.items():
            used = self.used.get(resource, 0)
            if ((resource in {"seconds", "failures"} and used >= maximum)
                    or used + amounts.get(resource, 0) > maximum):
                label = {"seconds": "执行时间", "model_calls": "模型请求", "tool_calls": "工具调用",
                         "external_calls": "外部请求", "tokens": "Token", "failures": "连续失败",
                         "cost_micros": "费用"}[resource]
                raise BudgetExceeded(f"本轮{label}预算不足")
        self.reserved[key] = amounts
        for resource, amount in amounts.items():
            self.used[resource] = self.used.get(resource, 0) + amount

    async def model(self, key: str, spec, messages: list, max_tokens: int, *, tools: bool):
        """复用已确认响应，缺失时重新复核授权并预留费用。"""
        self.model_key = key
        definitions = spec.tools.get_definitions() if tools else None
        if tools:
            # MCP 在首次推理前才完成发现，恢复时须校验实际暴露给模型的接口。
            actual = digest(definitions)
            if self.state.setdefault("effective_tools_hash", actual) != actual:
                raise AnalysisExecutionError("可调用工具定义已变化，请显式重新分析")
        cached = await self._load("responses", key)
        if cached is not None:
            cached["tool_calls"] = [ToolCallRequest(**item) for item in cached.get("tool_calls", [])]
            return LLMResponse(**cached)
        actor = await authorize_run(self.run.initiator_user_id, self.run.session_id, self.run.workspace_id)
        if self.run.knowledge_refs:
            from app.service.analyst.reports import inspect_report

            for ref in self.run.knowledge_refs:
                report = await inspect_report(ref, actor=actor)
                if report["status"] != "published" or report["checks"]:
                    raise AnalysisExecutionError("调查引用的目标知识已变化，请重新核对")
        if self.price is None:
            price = await self.db.studio_config.find_one({"_id": f"price:{spec.model}"})
            self.price = {k: float(price.get(k, 0)) for k in ("input", "output", "cached")} if price else {}
            self.budget["price"] = self.price
        if not self.price and "cost_micros" in self.limits:
            raise BudgetExceeded("当前模型未设置单价，不能执行设有费用上限的任务")
        estimate = await asyncio.to_thread(
            estimate_prompt_tokens, messages, definitions
        )
        amounts = {"model_calls": 1, "tokens": max(1, estimate) + max_tokens}
        if self.price:
            amounts["cost_micros"] = math.ceil(
                estimate * max(self.price["input"], self.price["cached"]) + max_tokens * self.price["output"]
            )
        self._reserve(key, amounts)
        self.state["model_key"] = key
        await self.persist("requesting_model")
        return None

    async def retry_model(self) -> None:
        """供应商重试单独计费，原请求消耗不明时保守保留原预留。"""
        await authorize_run(self.run.initiator_user_id, self.run.session_id, self.run.workspace_id)
        self.used["failures"] = self.used.get("failures", 0) + 1
        amounts = dict(self.reserved[self.model_key])
        self._reserve(self.model_key, amounts)
        await self.persist("requesting_model")

    async def summarize(self, provider, model: str, prompts: list) -> LLMResponse:
        """同一段会话压缩复用已计量的模型响应。"""
        from types import SimpleNamespace

        from app.service.studio_metrics import record_call

        key = "ms" + hashlib.sha256(json.dumps(prompts, sort_keys=True).encode()).hexdigest()
        spec = SimpleNamespace(model=model, session_key=self.run.session_id)
        cached = await self.model(key, spec, prompts, provider.generation.max_tokens, tools=False)
        if cached:
            return cached
        response = await provider.chat_with_retry(model=model, messages=prompts, tools=None, tool_choice=None)
        await self.record_model(response)
        await record_call(spec, response)
        return response

    async def record_model(self, response: LLMResponse) -> None:
        """保存结构化响应，不将系统提示词或推理内容写入执行检查点。"""
        usage = response.usage or {}
        prompt = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
        output = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
        reserved = self.reserved.pop(self.model_key)
        if ((prompt or output) and {"prompt_tokens", "input_tokens"}.intersection(usage)
                and {"completion_tokens", "output_tokens"}.intersection(usage)):
            self.used["tokens"] += prompt + output - reserved["tokens"]
            if self.price:
                cached = min(prompt, int(usage.get("cached_tokens") or usage.get("cache_read_input_tokens") or 0))
                actual = math.ceil((prompt - cached) * self.price["input"] + cached * self.price["cached"]
                                   + output * self.price["output"])
                self.used["cost_micros"] += actual - reserved["cost_micros"]
        else:
            self.budget["billing_uncertain"] = True
        if response.finish_reason == "error":
            response.content = response.public_error()
            response.tool_calls = []
            response.error_type = response.error_code = None
        saved = asdict(response)
        saved.pop("reasoning_content", None)
        saved.pop("thinking_blocks", None)
        await self._store("responses", self.model_key, saved)
        self.state["pending"] = [tc.id for tc in response.tool_calls]
        if response.finish_reason == "error" or (not response.tool_calls and not response.content):
            self.used["failures"] = self.used.get("failures", 0) + 1
        elif not response.tool_calls:
            self.used["failures"] = 0
        await self.persist("awaiting_tools" if response.tool_calls else "model_returned")

    async def tool(self, call) -> tuple[str, tuple | None]:
        """复用已完成工具。挂起期间仅保留一次调用预算。"""
        digest = hashlib.sha256(json.dumps(
            [self.model_key, call.id, call.name, call.arguments], sort_keys=True, ensure_ascii=False
        ).encode()).hexdigest()
        key = f"t{digest}"
        cached = await self._load("tools", key)
        if cached:
            return key, (cached["data"], cached["event"],
                         RuntimeError(cached["error"]) if cached.get("error") else None)
        external = call.name.startswith("mcp_") or call.name in {"web_fetch", "web_search"}
        async with self.lock:
            if key in self.reserved and not external:
                # 待审工具已预留一次调用，恢复时仍检查当前时间与收紧后的限额。
                amounts = self.reserved[key]
                self._reserve(key, {})
                self.reserved[key] = amounts
            else:
                self._reserve(key, {"tool_calls": 1, "external_calls": int(external)})
            await self.persist("executing_tool")
        return key, None

    async def record_tool(self, key: str, call, result: tuple) -> None:
        """工具完成即分别提交，恢复不受同批其他调用失败影响。"""
        data, event, error = result
        async with self.lock:
            await self._store("tools", key, {
                "data": data, "event": event, "error": str(error) if error else None,
            })
            self.reserved.pop(key, None)
            failed = event.get("status") != "ok"
            self.used["failures"] = self.used.get("failures", 0) + 1 if failed else 0
            if call.id in self.state["pending"]:
                self.state["pending"].remove(call.id)
            await self.persist("awaiting_tools" if self.state["pending"] else "tools_completed")
