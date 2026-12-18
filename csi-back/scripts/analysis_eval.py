"""分析报告的离线确定性回放。只读本地样本或候选报告，不发出模型请求。"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from pydantic import ValidationError

from app.schemas.agent.investigation import ReportPayload
from app.service.analyst.sources import check_quote

FIXTURE = Path(__file__).resolve().parents[1] / "tests/analyst/fixtures/analysis_quality_v1.json"
DIMENSIONS = ("entities", "facts", "timeline", "counterevidence", "uncertainty", "citations", "unsupported")


def coverage(expected: list[str], actual: set[str]) -> float:
    """按固定样本逐项匹配，避免同一事实被重复加分。"""
    return round(len(set(expected) & actual) / len(set(expected)), 4) if expected else 1.0


def score_sample(sample: dict, payload: dict) -> dict:
    """按固定断言评分，不用模型评价模型，无法证明语义等价的改写转人工复核。

    Args:
        sample: 独立标注的事实、来源、时间顺序、反证和未知项。
        payload: 候选报告或从数据库读回的已审核版本。
    Returns:
        各项覆盖率、无法核对的事实数和结构校验结果，不输出正文。
    """
    try:
        report = ReportPayload.model_validate(payload)
    except ValidationError:
        return {**dict.fromkeys(DIMENSIONS, 0), "valid": False}
    gold = sample["expected"]
    page = {"content_tree": {"section": "main", "content": sample["source"]}}
    matched, counters, dates, gaps = set(), set(), [], set()
    locators = dict(zip(gold["facts"], gold["quotes"], strict=True))
    citations = correct = unsupported = 0
    for conclusion in report.conclusions:
        supported = False
        for ref in conclusion.evidence + conclusion.counterevidence:
            citations += 1
            if ref.kind == "wiki" and ref.id == sample["id"] and check_quote(ref, "1", page) is None:
                correct += 1
                if ref in conclusion.evidence and locators.get(conclusion.text) == ref.quote:
                    supported = True
                if ref in conclusion.counterevidence and conclusion.reasoning:
                    counters.add(ref.quote)
        if conclusion.kind == "fact":
            if supported:
                if conclusion.text not in matched:
                    dates.extend(date for date in gold["timeline"] if date in conclusion.text)
                matched.add(conclusion.text)
            else:
                unsupported += 1
        if conclusion.kind == "hypothesis" and conclusion.next_action and conclusion.gap in report.uncertainties:
            gaps.add(conclusion.gap)
    return {
        "valid": True,
        "entities": coverage(gold["entities"], {name for name in gold["entities"] if any(name in s for s in matched)}),
        "facts": coverage(gold["facts"], matched), "timeline": int(dates == gold["timeline"]),
        "counterevidence": coverage(gold["counterevidence"], counters),
        "uncertainty": coverage(gold["uncertainty"], gaps),
        "citations": round(correct / citations, 4) if citations else 0, "unsupported": unsupported,
    }


def evaluate(dataset: dict, candidates: dict[str, dict], version: str) -> dict:
    """将逐样本评分与固定契约基线比较，标出缺失、回退及人工复核项。

    Args:
        dataset: 带版本的脱敏样本和期望基线。
        candidates: 按样本编号索引的实际报告正文。
        version: 候选程序或运行版本。
    Returns:
        仅含计数和差值的评测记录。
    """
    rows = {}
    for sample in dataset["samples"]:
        key = sample["id"]
        score = score_sample(sample, candidates.get(key, {}))
        delta = {k: round(score[k] - dataset["baseline"][k], 4) for k in DIMENSIONS}
        rows[key] = {"score": score, "delta": delta, "pass": score["valid"] and not any(delta.values())}
    return {
        "fixture": dataset["version"], "run_version": version,
        "fixture_sha256": hashlib.sha256(json.dumps(dataset, sort_keys=True).encode()).hexdigest(),
        "pass": bool(rows) and set(rows) == set(candidates) and all(row["pass"] for row in rows.values()),
        "samples": rows, "review": [key for key, result in rows.items() if not result["pass"]],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", type=Path, help="样本编号到报告 payload 的 JSON 映射")
    parser.add_argument("--version", default="固定响应")
    args = parser.parse_args()
    samples = json.loads(FIXTURE.read_text("utf-8"))
    inputs = json.loads(args.candidate.read_text("utf-8")) if args.candidate else {
        sample["id"]: sample["response"] for sample in samples["samples"]
    }
    result = evaluate(samples, inputs, args.version)
    print(json.dumps(result, ensure_ascii=False))
    raise SystemExit(0 if result["pass"] else 1)
