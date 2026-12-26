"""通过共享组件虚拟环境运行，管理受信任制品和本机执行进程。"""

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from urllib.parse import urlsplit

import requests

from .artifacts import (
    MAX_BYTES,
    digest,
    encode,
    environment,
    pack,
    publish,
    read_catalog,
    validate,
    verified_release,
)

_LAUNCH = (
    "import sys; from csi_base_component_sdk.runner import main; sys.path.insert(0, sys.argv.pop(1)); main()"
)

_MEDIA = "6ad1bbe797db74d4c4ba24d3"
_EMBEDDING = "69770a796d9534925bd9fa49"
_HTML = "6968a5786d9534925bd9f933"
_VERIFY = "69665f9d6d9534925bd9f910"
_STORAGE = "694a1a3c6d9534925bd9f70c"
_STORES = {
    "mongodb": {"MONGODB_HOST", "MONGODB_PORT", "MONGODB_USERNAME", "MONGODB_PASSWORD", "MONGODB_DATABASE"},
    "elasticsearch": {"ELASTICSEARCH_HOSTS", "ELASTICSEARCH_USERNAME", "ELASTICSEARCH_PASSWORD"},
    "redis": {"REDIS_HOST", "REDIS_PORT", "REDIS_PASSWORD", "REDIS_DB"},
    "file": {"CSI_STORAGE_DIRECTORY"},
}
_COS = {"COS_ENDPOINT", "COS_ACCESS_KEY", "COS_SECRET_KEY", "COS_BUCKET"}
_COS_OPTIONAL = {"DOWNLOAD_PROXY", "COS_REGION", "COS_BASE_URL"}
_QUEUE = {"RABBITMQ_" + key for key in ("HOST", "PORT", "USERNAME", "PASSWORD", "VHOST")}
_BINDINGS = {
    _MEDIA: (_COS, _COS_OPTIONAL),
    _HTML: (
        set(),
        _COS
        | _COS_OPTIONAL
        | {
            "COS_CONNECT_TIMEOUT_SECONDS",
            "COS_READ_TIMEOUT_SECONDS",
            "COS_MAX_ATTEMPTS",
            "MEDIA_LOCALIZATION_TIMEOUT_SECONDS",
            "MAX_DOWNLOAD_WORKERS",
            "MEDIA_LOCALIZATION_MAX_URLS",
            "MEDIA_LOCALIZATION_MAX_BASE64_IMAGES",
            "MEDIA_LOCALIZATION_MAX_BASE64_TOTAL_BYTES",
            "MEDIA_LOCALIZATION_MAX_TOTAL_BYTES",
            "MEDIA_DOWNLOAD_CONNECT_TIMEOUT_SECONDS",
            "MEDIA_DOWNLOAD_READ_TIMEOUT_SECONDS",
            "MEDIA_DOWNLOAD_MAX_RETRIES",
        },
    ),
    _VERIFY: (
        {"ELASTICSEARCH_URL", "ELASTICSEARCH_USERNAME", "ELASTICSEARCH_PASSWORD"},
        {
            "ELASTICSEARCH_VERIFY_CERTS",
            "ELASTICSEARCH_CA_CERTS",
            "ELASTICSEARCH_BULK_ERROR_SAMPLES",
            "ELASTICSEARCH_REQUEST_TIMEOUT",
            "ELASTICSEARCH_VECTOR_DIMS",
        },
    ),
    _STORAGE: (set(), set().union(*_STORES.values())),
    _EMBEDDING: ({"ML_SERVICE_BASE_URL"}, {"EMBEDDING_CONCURRENCY"}),
}


def service_bindings(release: dict) -> dict[str, str]:
    """读取运维为指定制品授权的服务配置，禁止向子进程注入其他变量。

    Args:
        release: 已校验的制品快照。

    Returns:
        仅供当前组件使用的环境变量。
    """
    path = Path(os.getenv("CSI_COMPONENT_BINDINGS", ""))
    if not path.is_absolute() or not path.is_file():
        raise ValueError("未配置组件服务绑定")
    try:
        bindings = json.loads(path.read_bytes())
    except (ValueError, OSError):
        raise ValueError("无法读取组件服务绑定") from None
    values = bindings.get(release["sha256"]) if isinstance(bindings, dict) else None
    required, optional = _BINDINGS[release["component_id"]]
    if release["component_id"] == _HTML and tuple(map(int, release.get("version", "0.0.0").split("."))) >= (1, 0, 13):
        optional = set()
    if (
        not isinstance(values, dict)
        or (required | _QUEUE) - values.keys()
        or values.keys() - required - optional - _QUEUE
        or not all(isinstance(v, str) and v.strip() and "\x00" not in v for v in values.values())
        or not re.fullmatch(r"[0-9]{1,5}", values["RABBITMQ_PORT"])
        or not 1 <= int(values["RABBITMQ_PORT"]) <= 65535
    ):
        raise ValueError("制品未授权或服务绑定无效")
    if release["component_id"] == _STORAGE:
        enabled = ["rabbitmq"]
        for name, keys in _STORES.items():
            if keys.intersection(values):
                if keys.difference(values):
                    raise ValueError("存储服务绑定不完整")
                enabled.append(name)
        if "file" in enabled:
            directory = Path(values["CSI_STORAGE_DIRECTORY"])
            if not directory.is_absolute() or not directory.is_dir():
                raise ValueError("请配置独立的文件存储目录")
        values["CSI_STORAGE_TARGETS"] = ",".join(enabled)
    if release["component_id"] == _HTML and _COS.intersection(values) and _COS.difference(values):
        raise ValueError("对象存储绑定不完整")
    return values


def collector_environment(root: Path, reference: bool) -> dict[str, str]:
    """构建在线采集专用配置，部署预检与正式启动共用同一份校验。

    Args:
        root: 执行服务的数据根目录。
        reference: 是否需要投递到引用输出队列。
    """
    from csi_base_component_sdk.collector.context import COLLECTOR_SETTINGS, collector_setting

    env = {"CSI_COLLECTOR_" + key: str(collector_setting(key)) for key in COLLECTOR_SETTINGS}
    env["CSI_COLLECTOR_EXPORT_DIR"] = str((root / "exports").absolute())
    if reference:
        for key in _QUEUE:
            value = os.getenv("CSI_COLLECTOR_" + key, "")
            if not value.strip() or "\x00" in value:
                raise ValueError("采集队列专用连接配置不完整")
            env[key] = value
        if (
            not re.fullmatch(r"[0-9]{1,5}", env["RABBITMQ_PORT"])
            or not 1 <= int(env["RABBITMQ_PORT"]) <= 65535
        ):
            raise ValueError("采集队列端口无效")
    return env


def launch(
    root: Path,
    release: dict,
    lock: dict,
    *,
    sample: Path | None = None,
    preview: Path | None = None,
    task: dict | None = None,
    api: str = "",
) -> subprocess.Popen:
    """使用固定 SDK 入口，隔离代码路径、工作目录和进程环境。

    Args:
        root: 运行数据目录。
        release: 已冻结的组件版本。
        lock: 启动时读取的共享环境。
        sample: 离线样本路径。
        preview: 仅限离线采集试跑的预览文件。
        task: 执行服务领取的任务。
        api: SDK 回调地址。
    """
    work = root / "runs"
    work.mkdir(exist_ok=True)
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "LANG", "TZ") if key in os.environ}
    args = [sys.executable, "-I", "-B", "-X", "utf8"]
    sites = (task or {}).get("collector_releases") or {}
    if sample is not None and release["component_id"].startswith("collector_"):
        sites = {release["component_id"].removeprefix("collector_"): release}
    if sites:
        if task and task["component_id"] != "694251b96d9534925bd9f6f3":
            raise ValueError("采集任务组件标识无效")
        paths = {}
        for name, site in sites.items():
            if site["component_id"] != "collector_" + name:
                raise ValueError("采集器快照与站点不匹配")
            paths[name] = str(verified_release(root, site, lock).resolve())
        env["CSI_COLLECTOR_PATHS"] = json.dumps(paths)
        if sample is not None:
            data = json.loads(sample.read_bytes())
            if data.get("outputs") or any(v.get("type") != "value" for v in data.get("inputs", {}).values()):
                raise ValueError("采集样本只支持普通输入且不得连接输出")
            env["CSI_COLLECTOR_OFFLINE"] = "1"
            if preview is not None:
                env["CSI_SAMPLE_PREVIEW"] = str(preview.resolve())
        else:
            env.update(collector_environment(root, bool(task.get("collector_reference_output"))))
        if "telegram" in sites and len(sites) != 1:
            raise ValueError("消息采集器不能与其他站点同时执行")
        if "telegram" in sites and Path("/opt/csi/telegram-libs").is_dir():
            args.extend(["-c", "import sys, runpy; sys.path.append('/opt/csi/telegram-libs'); "
                         "runpy.run_module('csi_base_component_sdk.runner', run_name='__main__')"])
        else:
            args.extend(["-m", "csi_base_component_sdk.runner"])
        args.extend(["run", "csi_base_component_sdk.collector.main:run"])
    else:
        code = verified_release(root, release, lock)
        component = release["component_id"]
        if component in _BINDINGS:
            if sample is not None:
                # 向量组件按值读取队列名称，不能仅依靠端口类型拦截。
                data = json.loads(sample.read_bytes())
                if "data_in" in data.get("inputs", {}):
                    raise ValueError("离线样本仅支持字典输入")
                if component == _HTML and data.get("config", {}).get("media_localization"):
                    raise ValueError("离线样本不能开启媒体本地化")
                if component == _EMBEDDING:
                    env["ML_SERVICE_BASE_URL"] = "offline://disabled"
            else:
                env.update(service_bindings(release))
        if component in {_STORAGE, _VERIFY, _HTML}:
            mode = {_STORAGE: "storage", _VERIFY: "verify", _HTML: "html"}[component]
            args.extend(
                [
                    str(Path(__file__).resolve().with_name("component_entry.py")),
                    str(code.resolve()),
                    mode,
                    "sample" if sample is not None else "online",
                    "run",
                    "__main__:run",
                ]
            )
        else:
            args.extend(["-c", _LAUNCH, str(code.resolve()), "run", "main:run"])
    if sample is not None:
        cwd = Path(tempfile.mkdtemp(dir=work, prefix="sample-"))
        args.extend(["--local-config", str(sample.resolve())])
    else:
        if not task or (not sites and task["component_id"] != release["component_id"]):
            raise ValueError("组件快照与任务不一致")
        cwd = work / digest(task["run_id"].encode())
        cwd.mkdir(mode=0o700)
        env.update(API_BASE_URL=api, COMPONENT_RUN_ID=task["run_id"], COMPONENT_BOOTSTRAP=task["bootstrap"])
    env.update(TMPDIR=str(cwd.resolve()), TEMP=str(cwd.resolve()), TMP=str(cwd.resolve()))
    return subprocess.Popen(
        args,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=None if sample else subprocess.DEVNULL,
        stderr=None if sample else subprocess.DEVNULL,
        start_new_session=os.name == "posix",
    )


def terminate(process: subprocess.Popen):
    """结束子进程，Linux 下同时终止其派生进程组。"""
    if process.poll() is None:
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except ProcessLookupError:
            pass
    process.wait(timeout=5)


class Worker:
    """只通过本机管理接口拉取任务，退出报告在接口确认后移除。"""

    def __init__(self, root: Path, api: str, token: str, capacity: int, *, compose: bool = False):
        """容器通过宿主机内网 IPv4 和发布端口访问 API，直接启动时仅允许回环地址。"""
        url = urlsplit(api)
        if compose:
            if not re.fullmatch(r"http://[0-9.]+:[1-9][0-9]{0,4}(?:/[a-zA-Z0-9_-]+)*/?", api):
                raise ValueError("请检查 SERVER_HOST、SERVER_PORT 和 API_V1_STR")
            host = IPv4Address(url.hostname)
            if not url.port or not any(
                host in IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
            ):
                raise ValueError("SERVER_HOST 必须填写后端宿主机的内网 IPv4 地址")
        elif (
            url.scheme != "http"
            or url.hostname != "127.0.0.1"
            or url.username is not None
            or url.query
            or url.fragment
        ):
            raise ValueError("管理接口必须使用本机回环地址")
        if len(token) < 32 or not 1 <= capacity <= 32:
            raise ValueError("执行服务凭证或并发设置无效")
        self.root = root
        self.api = api.rstrip("/")
        self.heartbeat = Path("/tmp/executor-heartbeat") if compose else None
        self.capacity = capacity
        self.lock = environment()
        self.revision = digest(encode(self.lock))
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers["Authorization"] = f"Bearer {token}"
        self.processes = {}
        self.exits = {}

    def poll(self, draining: bool = False):
        """同步退出和取消状态，单轮至多新领一个任务。"""
        for claim, process in list(self.processes.items()):
            if process.poll() is not None:
                self.exits[claim] = {"claim_id": claim, "exit_code": process.returncode}
                del self.processes[claim]
        reports = [*self.exits.values(), *({"claim_id": claim} for claim in self.processes)]
        response = self.session.post(
            self.api + "/action/local/poll",
            json={
                "environment": self.revision,
                "capacity": self.capacity,
                "reports": reports,
                "draining": draining,
            },
            timeout=5,
            allow_redirects=False,
        )
        response.raise_for_status()
        body = response.json()
        if response.status_code != 200 or body["code"] != 0:
            raise RuntimeError("执行服务同步失败")
        data = body["data"]
        self.exits.clear()
        for claim in data["stop"]:
            if claim in self.processes:
                terminate(self.processes[claim])
        task = data["task"]
        if task and not draining and len(self.processes) < self.capacity:
            claim = task["claim_id"]
            try:
                self.processes[claim] = launch(self.root, task["release"], self.lock, task=task, api=self.api)
            except Exception as exc:
                error = "组件进程启动失败" if isinstance(exc, OSError) else "组件制品或共享环境校验失败"
                self.exits[claim] = {"claim_id": claim, "exit_code": 1, "error": error}
                print(f"{error} {claim} {type(exc).__name__}", file=sys.stderr, flush=True)

    def serve(self, stop: threading.Event):
        """轮询期间保留在途任务，关闭时停止子进程并尝试上报退出。"""
        try:
            while not stop.is_set():
                try:
                    self.poll()
                    if self.heartbeat:
                        self.heartbeat.touch()
                except (requests.RequestException, RuntimeError, ValueError, KeyError) as exc:
                    print(f"执行服务同步异常 {type(exc).__name__}", file=sys.stderr, flush=True)
                stop.wait(0.5)
        finally:
            for claim, process in self.processes.items():
                terminate(process)
                self.exits[claim] = {
                    "claim_id": claim,
                    "exit_code": process.returncode,
                    "error": "执行服务关闭",
                }
            self.processes.clear()
            try:
                self.poll(draining=True)
            except requests.ConnectionError:
                # 两套服务独立停止时，API 可能已经下线。
                print("关闭时无法连接后端，未确认的任务由心跳租约收敛", file=sys.stderr, flush=True)
            finally:
                self.session.close()


def main():
    """解析发布管理命令或启动本机执行服务。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    commands = parser.add_subparsers(dest="operation", required=True)
    for operation in ("check", "import", "pack"):
        command = commands.add_parser(operation)
        command.add_argument("source", type=Path)
        if operation == "import":
            command.add_argument("--approved-sha256", required=True)
        if operation == "pack":
            command.add_argument("destination", type=Path)
    commands.add_parser("list")
    check = commands.add_parser("check-deployment", help="从标准输入读取 packages.json，检查首次部署")
    check.add_argument("--file-profile", action="store_true", help="只输出文件协议验收结果，供后端冻结运行计划使用")
    check.add_argument("--probe", action="store_true", help="额外通过固定代理请求一次 Bearblog 公开列表")
    bindings = commands.add_parser("check-bindings")
    bindings.add_argument("component_id", choices=sorted(_BINDINGS))
    bindings.add_argument("version")
    test = commands.add_parser("test")
    test.add_argument("component_id")
    test.add_argument("version")
    test.add_argument("sample", type=Path)
    serve = commands.add_parser("serve")
    serve.add_argument("--api", required=True)
    serve.add_argument("--compose", action="store_true", help="通过宿主机内网地址连接 API 并更新健康检查文件")
    serve.add_argument("--capacity", type=int, default=2)
    args = parser.parse_args()
    root = args.root.resolve()
    if sys.prefix == sys.base_prefix or Path(sys.prefix).parent.name == "csi-back":
        parser.error("请使用独立的组件共享虚拟环境")
    if args.operation == "serve":
        stop = threading.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: stop.set())
        Worker(root, args.api, os.environ["LOCAL_EXECUTOR_TOKEN"], args.capacity, compose=args.compose).serve(
            stop
        )
        return
    if args.operation == "list":
        print(encode(read_catalog(root)).decode())
        return
    lock = environment()
    if args.operation in ("check", "import", "pack"):
        if args.operation == "pack" and (
            not args.source.is_dir() or args.destination.suffix.lower() != ".zip"
        ):
            parser.error("打包需要源码目录和 ZIP 输出路径")
        if args.source.is_dir():
            raw = pack(args.source)
        else:
            with args.source.open("rb") as package:
                raw = package.read(MAX_BYTES + 1)
        manifest, files = validate(raw, lock)
        if args.operation == "pack":
            with args.destination.open("xb") as output:
                output.write(raw)
        print(
            json.dumps(
                {"sha256": digest(raw), "manifest": manifest, "files": sorted(files)}, ensure_ascii=False
            )
        )
        if args.operation == "import":
            if args.approved_sha256 != digest(raw):
                parser.error("制品与审核时的摘要不一致")
            publish(root, "import", manifest["component_id"], manifest["version"], lock, raw)
        return
    if args.operation == "check-deployment":
        from csi_base_component_sdk.collector import CollectorContext

        current = "部署清单"
        try:
            rows = json.loads(sys.stdin.buffer.read(1024 * 1024).decode("utf-8-sig"))
            records = {row["component_id"]: row for row in rows}
            sites = {cid for cid in records if cid.startswith("collector_")} - {"collector_example_news"}
            if (
                len(records) != len(rows)
                or len(sites) != 11
                or "collector_telegram" not in sites
                or "collector_bearblog" not in sites
                or len(records.keys() - sites - {"collector_example_news"}) != 7
                or not _BINDINGS.keys() <= records.keys()
            ):
                parser.error("请提供本次部署的 7 个组件和 11 个生产站点清单")
            versions = read_catalog(root)["versions"]
            profile, storage = {}, set()
            for cid, row in records.items():
                if cid == "collector_example_news":
                    continue
                current = cid
                record = versions[cid][row["version"]]
                release = record["release"]
                if (
                    not record.get("tested")
                    or not record.get("approved")
                    or release["sha256"] != row["sha256"]
                ):
                    raise ValueError("制品未完成审核试跑或摘要不一致")
                code = verified_release(root, release, lock)
                if cid in _BINDINGS:
                    values = service_bindings(release)
                    if args.file_profile and (cid == _MEDIA or (
                        cid == _HTML and tuple(map(int, release["version"].split("."))) < (1, 0, 13)
                    )):
                        from csi_base_component_sdk.files import fingerprint
                        storage.add(fingerprint([values["COS_ENDPOINT"].rstrip("/"), values["COS_BUCKET"]]))
                    if args.file_profile and cid in {_HTML, _MEDIA, _EMBEDDING, _VERIFY}:
                        profile[cid] = release
                if cid == "collector_bearblog":
                    bearblog = json.loads((code / "manifest.json").read_bytes())
                if cid == "collector_telegram":
                    telegram = release
            current = "在线采集设置和队列"
            env = collector_environment(root, True)
            current = "导出目录"
            folder = Path(env["CSI_COLLECTOR_EXPORT_DIR"])
            if folder.is_symlink() or not folder.is_dir():
                raise ValueError("导出目录无效")
            with tempfile.TemporaryDirectory(dir=folder, prefix=".preflight-") as temp:
                (Path(temp) / "check").write_bytes(b"ok")
        except (AttributeError, KeyError, TypeError, ValueError, OSError):
            parser.error(f"检查失败，请核对 {current}、制品目录、环境和绑定")
        if args.file_profile:
            from csi_base_component_sdk.backend_client import BackendClient
            from csi_base_component_sdk.context import ComponentContext
            from csi_base_component_sdk.files import PROTOCOL, FileChannel, layer_signatures
            required = ["resolve", "register", "register_batch", "report_status", "prepare_references",
                        "commit_references", "receipts", "publish", "plan_object", "check_storage", "put_if_absent"]
            environments = {value["environment"] for value in profile.values()}
            if (
                args.probe or PROTOCOL != "csi.files.v1" or len(environments) != 1
                or len(storage) != 1 or len(profile) != 4 or "files" not in ComponentContext.__dataclass_fields__
                or not callable(getattr(BackendClient, "file_batch", None))
                or not all(callable(getattr(FileChannel, name, None)) for name in required)
            ):
                parser.error("文件 SDK 方法、存储或环境不一致。验收不可与外部探测合并执行")
            unified = tuple(map(int, profile[_MEDIA]["version"].split("."))) >= (1, 0, 12)
            if unified != (tuple(map(int, profile[_HTML]["version"].split("."))) >= (1, 0, 13)):
                parser.error("HTML 分析和媒体处理制品必须使用同一套归档分工")
            if unified and "cover" not in layer_signatures({"entity_type": "article", "cover_image": ""}):
                parser.error("当前 SDK 缺少独立封面登记能力")
            media = tuple(map(int, telegram["version"].split("."))) >= (1, 0, 2)
            if media and (telegram["environment"] not in environments
                          or not callable(getattr(FileChannel, "telegram", None))
                          or not callable(getattr(BackendClient, "upload_media", None))):
                parser.error("Telegram 站点与 SDK 私有媒体能力不匹配")
            print(json.dumps({
                "protocol": PROTOCOL, "environment": environments.pop(), "binding": storage.pop(),
                "components": {k: v["sha256"] for k, v in profile.items()},
                **({"media_layers": ["attachments", "collected_html", "cover"]} if unified else {}),
                **({"telegram_media": telegram["sha256"]} if media else {}),
            }, sort_keys=True))
            raise SystemExit(0)
        print("18 个生产制品、绑定、采集设置和导出目录检查通过，未连接业务队列")
        if args.probe:
            try:
                ctx = CollectorContext(bearblog, {}, {}, lambda: None)
                ctx.request_stats["limit"] = 1
                ctx.get("https://bearblog.dev/discover/?page=0")
            except Exception as exc:
                parser.error(f"代理试连失败（{type(exc).__name__}），请核对 DNS、代理、证书和站点可用性")
            print("固定代理和 HTTPS 公开列表试连成功，未加载站点凭证或投递数据")
        return
    if args.operation == "check-bindings":
        try:
            release = read_catalog(root)["versions"][args.component_id][args.version]["release"]
            verified_release(root, release, lock)
            service_bindings(release)
        except (KeyError, OSError, ValueError):
            parser.error("请核对制品版本、环境和服务绑定")
        print("制品与服务绑定检查通过，未连接外部服务")
        return
    if args.operation == "test":
        release = read_catalog(root)["versions"][args.component_id][args.version]["release"]
        process = launch(root, release, lock, sample=args.sample)
        try:
            if process.wait(timeout=60) != 0:
                parser.error("样本试跑失败")
        finally:
            terminate(process)
        publish(root, "test", args.component_id, args.version, lock)


if __name__ == "__main__":
    main()
