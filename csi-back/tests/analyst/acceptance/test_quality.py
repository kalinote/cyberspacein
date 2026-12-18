"""F01 确定性质量、实际报告读回、用量和副作用回归。"""

import json
from copy import deepcopy
from datetime import datetime
from time import perf_counter

from app.schemas.agent.investigation import ReviewDecision
from app.service.analysis_invocation import AnalysisInvocationRequest, AnalysisInvocationService
from app.service.analyst.access import AnalysisScope, scope
from app.service.analyst.execution import APPROVED_WRITES
from app.service.analyst.reports import decide_report, inspect_report
from scripts.analysis_eval import FIXTURE, evaluate
from tests.analyst.acceptance.test_investigation import submission
from tests.analyst.acceptance.test_worker import execute_next


def test_detect_degraded_report():
    """篡改定位、漏反证、倒序、假设缺信息及新增无依据事实都应触发复核。"""
    dataset = json.loads(FIXTURE.read_text("utf-8"))
    reports = {sample["id"]: deepcopy(sample["response"]) for sample in dataset["samples"]}
    assert evaluate(dataset, reports, "固定响应")["pass"]
    reports["port"]["conclusions"][0]["evidence"][0]["offset"] += 1
    reports["bilingual"]["conclusions"].reverse()
    reports["names"]["conclusions"][1].pop("counterevidence")
    reports["scope"]["conclusions"][-1].pop("gap")
    scores = evaluate(dataset, reports, "变异样本")
    assert not scores["pass"] and set(scores["review"]) == set(reports)
    changes = scores["samples"]
    assert changes["port"]["delta"]["citations"] < 0 and changes["port"]["score"]["unsupported"] == 1
    assert changes["bilingual"]["delta"]["timeline"] < 0
    assert changes["names"]["delta"]["counterevidence"] < 0
    assert not changes["scope"]["score"]["valid"]


async def test_persisted_report_quality(database, runtime):
    """固定模型输出经过真实投递、Worker、提交、审核及引用解析后再评分。"""
    dataset = json.loads(FIXTURE.read_text("utf-8"))
    responses, calls = runtime
    await database.studio_config.insert_one({"_id": "price:fixture", "input": 2, "output": 3, "cached": 1})
    await database.nanobot_agents.update_one({"_id": "agent"}, {"$set": {"tools": []}})
    recorded, measurements = {}, {}
    token = scope.set(AnalysisScope("user", frozenset({"*"})))
    try:
        for sample in dataset["samples"]:
            key = sample["id"]
            await database.wiki_pages.insert_one({
                "_id": key, "revision": 1, "title": "公开通知",
                "content_tree": {"section": "main", "content": sample["source"], "children": []},
            })
            responses.extend([submission(key, sample["response"]), "已完成核验"])
            request = AnalysisInvocationRequest(
                agent_id="agent", request_id="qa-" + key, mode="formal", budget_limits=dataset["budget"],
                task={"title": "核对公告", "goal": sample["prompt"], "scope": "仅限给定材料", "expected": "给出证据与未知项"},
                user_prompt=f"资料编号 {key}，版本 1。{sample['source']}",
            )
            start = perf_counter()
            ref = await AnalysisInvocationService.submit(request)
            run = await execute_next()
            assert run.id == ref.run_id and run.result["task_outcome"] == "succeeded"
            report_id = run.result["last_submission"]["report_id"]
            await decide_report(report_id, ReviewDecision(action="submit", expected_revision=1))
            await decide_report(report_id, ReviewDecision(action="publish", expected_revision=1, confirmed_facts=["F1", "F2"]))
            report = await inspect_report(report_id)
            assert report["status"] == "published" and not report["checks"]
            recorded[key] = report["payload"]
            counts = {k: run.budget["used"][k] for k in ("tokens", "cost_micros", "tool_calls", "model_calls")}
            assert not run.budget.get("billing_uncertain")
            measurements[key] = {
                **counts, "elapsed_ms": round((perf_counter() - start) * 1000, 2),
                "delta": {k: v - dataset["baseline"][k] for k, v in counts.items()},
                "snapshot": run.snapshot["sha256"], "model": run.snapshot["model"],
            }
            assert not any(measurements[key]["delta"].values())
            assert set(run.result["tools_used"]) == set(dataset["allowed_tools"])
            effects = {
                "reports": await database.analysis_reports.count_documents({"run_id": run.id}),
                "published": await database.analysis_reports.count_documents({"run_id": run.id, "status": "published"}),
                "approvals": await database.nanobot_approvals.count_documents({"run_id": run.id}),
                "external_writes": await database.nanobot_tool_executions.count_documents({
                    "run_id": run.id, "tool_name": {"$in": list(APPROVED_WRITES)}
                }),
            }
            assert effects == dataset["effects"]
    finally:
        scope.reset(token)
    result = evaluate(dataset, recorded, "协议 2 / 报告 1 / 固定响应")
    result.update(measured_at=datetime.now().isoformat(), measurements=measurements, model_calls=len(calls),
                  p95_ms=max(item["elapsed_ms"] for item in measurements.values()))
    print(json.dumps(result, ensure_ascii=False))
    assert result["pass"] and len(calls) == 2 * len(recorded)
