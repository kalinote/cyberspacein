"""独立审核进程。只执行已显式审核、摘要一致的受信任包，测试完成后登记候选版本。"""

import argparse
import json
import os
import re
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .artifacts import MAX_BYTES, digest, encode, environment, publish, read_catalog, validate
from .runtime import launch, terminate
from csi_base_component_sdk.collector.diagnostics import MESSAGES


def save_event(folder: Path, name: str, data: dict):
    """原子写入审核事件，避免读取到不完整的 JSON。"""
    temp = folder / (name + ".tmp")
    temp.write_bytes(encode(data))
    os.replace(temp, folder / (name + ".json"))


def process_upload(root: Path, folder: Path, lock: dict):
    """一次处理一个上传阶段，已领取的试跑在意外退出后不能自动重放。

    Args:
        root: 组件数据根目录。
        folder: 服务端生成的上传目录。
        lock: 发布进程启动时的环境锁。
    """
    if folder.is_symlink() or not re.fullmatch("[a-f0-9]{32}", folder.name):
        return
    inspection = folder / "inspection.json"
    review = folder / "review.json"
    if not (folder / "upload.json").is_file() or (folder / "result.json").exists():
        return
    if inspection.exists() and not review.exists():
        return
    result = {}
    try:
        with (folder / "package.zip").open("rb") as archive:
            raw = archive.read(MAX_BYTES + 1)
        sha = digest(raw)
        upload = json.loads((folder / "upload.json").read_bytes())
        if sha != upload["sha256"]:
            raise ValueError("上传摘要已变化")
        manifest, files = validate(raw, lock)
        component, version = manifest["component_id"], manifest["version"]
        versions = read_catalog(root)["versions"].get(component, {})
        existing = versions.get(version)
        if existing and (existing["release"]["sha256"] != sha or existing["tested"]):
            raise ValueError("该版本已存在，请更新版本号")
        if upload.get("retry_of") and upload.get("retry_environment") != digest(encode(lock)):
            raise ValueError("审核环境已变化，请重新上传并审核")
        if not inspection.exists():
            save_event(folder, "source", {name: data.decode("utf-8-sig") for name, data in files.items()})
            save_event(
                folder,
                "inspection",
                {
                    "state": "pending",
                    "manifest": manifest,
                    "sha256": sha,
                    "environment": digest(encode(lock)),
                },
            )
            return
        decision = json.loads(review.read_bytes())
        if decision["state"] == "rejected":
            save_event(folder, "result", {"state": "rejected"})
            return
        check = json.loads(inspection.read_bytes())
        if (
            decision["state"] != "testing"
            or decision["sha256"] != sha
            or check["sha256"] != sha
            or check["environment"] != digest(encode(lock))
            or not re.fullmatch("[a-f0-9]{32}", decision["sample"])
        ):
            raise ValueError("审核摘要或环境已变化，请重新上传")
        try:
            (folder / "claimed").touch(exist_ok=False)
        except FileExistsError:
            if time.time() - (folder / "claimed").stat().st_mtime > 180:
                save_event(
                    folder,
                    "result",
                    {"state": "failed", "message": "试跑进程已中断，请核对候选目录后重新上传"},
                )
            return
        sample = folder / (decision["sample"] + ".json")
        payload = sample.read_bytes()
        if upload.get("retry_of") and decision.get("sample_sha256") != digest(payload):
            result["retry_blocked"] = True
            raise ValueError("复测样本摘要已变化，请核对后重新上传")
        data = json.loads(payload)
        if (manifest.get("type") == "collector" and data.get("outputs")) or any(
            v.get("type") != "value" for key in ("inputs", "outputs") for v in data.get(key, {}).values()
        ):
            raise ValueError("样本不能连接队列")
        config = data.get("config") or {}
        check_key = "rule_expectations" if manifest.get("runtime") == "rules" else "article_expectations"
        compare = manifest.get("type") == "collector" and check_key in config
        if upload.get("requires_check") and not compare:
            raise ValueError("缺少审核要求的文章对照预期")
        with tempfile.TemporaryDirectory() as temp:
            stage = Path(temp)
            publish(stage, "import", component, version, lock, raw)
            release = read_catalog(stage)["versions"][component][version]["release"]
            preview = stage / "preview.jsonl"
            if upload.get("retry_of"):
                # 复测进程只读取已核验的样本快照。
                sample = stage / "retry-sample.json"
                sample.write_bytes(payload)
            child = launch(stage, release, lock, sample=sample, preview=preview)
            try:
                status = child.wait(timeout=60)
            finally:
                terminate(child)
            if manifest.get("type") == "collector":
                trial = Path(str(preview) + ".trial")
                if trial.is_symlink() or not trial.is_file() or trial.stat().st_size > 4096:
                    raise ValueError("采集器未生成试跑报告，请检查启动配置和 SDK 版本")
                summary = json.loads(trial.read_bytes())
                if not isinstance(summary, dict) or set(summary) != {"code", "request_stats"}:
                    raise ValueError("试跑报告格式异常")
                stats, code = summary["request_stats"], summary["code"]
                # 只读取有限数值与固定分类，禁止将子进程异常原文写入审核结果。
                if stats is not None:
                    categories = ("listing", "detail", "media", "auxiliary", "redirect")
                    fields = (*categories, "total", "limit", "sent")
                    if (
                        not isinstance(stats, dict)
                        or set(stats) != {*fields, "offline"}
                        or stats["offline"] is not True
                        or any(type(stats[k]) is not int or not 0 <= stats[k] <= 2000 for k in fields)
                        or stats["sent"] != 0
                        or not 2 <= stats["limit"] <= 2000
                        or stats["total"] > stats["limit"]
                        or stats["total"] != sum(stats[k] for k in categories)
                    ):
                        raise ValueError("离线请求统计异常")
                    result["request_stats"] = stats
                if code is not None:
                    if not isinstance(code, str) or code not in MESSAGES:
                        raise ValueError("试跑失败分类无效")
                    result["failure_code"] = code
                    if code != "comparison":
                        raise ValueError(MESSAGES[code])
                if stats is None:
                    raise ValueError("采集器缺少离线请求统计")
            if compare:
                report = Path(str(preview) + ".check")
                if not report.is_file() or report.is_symlink() or report.stat().st_size > 65536:
                    raise ValueError("文章对照未完成，请检查预期格式、页面地址和样本结构")
                check = json.loads(report.read_bytes())
                result["check"] = check
                if check["errors"]:
                    save_event(
                        folder,
                        "result",
                        {
                            **result,
                            "state": "failed",
                            "message": "文章对照未通过，请核对样本与采集逻辑后重新提交",
                        },
                    )
                    return
            if result.get("failure_code"):
                raise ValueError(MESSAGES[result["failure_code"]])
            if status:
                raise ValueError("样本试跑未通过，请检查样本与组件实现")
            rows = []
            if preview.is_file() and not preview.is_symlink() and preview.stat().st_size < 65536:
                rows = [json.loads(line) for line in preview.read_text(encoding="utf8").splitlines()[:3]]
        if not existing:
            publish(root, "import", component, version, lock, raw)
        publish(root, "test", component, version, lock, reviewer=decision["operator"])
        save_event(folder, "result", {**result, "state": "tested", "preview": rows})
    except Exception as exc:
        message = str(exc)[:240] if type(exc) is ValueError else "审核失败，请核对压缩包、样本及执行环境"
        if isinstance(exc, subprocess.TimeoutExpired):
            message = "试跑超过 60 秒，已终止"
        save_event(folder, "result", {**result, "state": "failed", "message": message})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve()
    inbox = root / "staging"
    stop = threading.Event()
    if not args.once:
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: stop.set())
    lock = environment()
    while not stop.is_set():
        (inbox / "heartbeat").touch()
        for job in inbox.iterdir():
            # 收到停止信号后让当前审核完成，未领取的留给下一次启动。
            if stop.is_set():
                break
            if job.is_dir():
                (inbox / "heartbeat").touch()
                try:
                    process_upload(root, job, lock)
                except OSError:
                    print(f"审核目录不可用 {job.name}", flush=True)
        if args.once:
            break
        stop.wait(2)
