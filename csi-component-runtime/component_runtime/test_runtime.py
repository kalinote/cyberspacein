"""使用共享组件环境、本机回环测试服务及真实 SDK 子进程回归。"""

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests

from .artifacts import digest, encode, environment, pack, publish, read_catalog, validate, verified_release
from . import component_entry
from .runtime import Worker, collector_environment, launch, terminate, service_bindings
from .review import process_upload

SOURCE = Path(__file__).resolve().parents[2] / "base_components" / "str_list_constructor"
COMPONENT = "694628946d9534925bd9f6ff"
VERSION = json.loads((SOURCE / "manifest.json").read_bytes())["version"]


class TestRuntime(unittest.TestCase):
    def setUp(self):
        """使用隔离目录及共享环境中的实际锁定版本。"""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.lock = environment()
        self.raw = pack(SOURCE)
        publish(self.root, "import", COMPONENT, VERSION, self.lock, self.raw)
        self.release = read_catalog(self.root)["versions"][COMPONENT][VERSION]["release"]

    def test_reject_archive(self):
        """未审核的代码仅做静态分析，拒绝链接、越界、重复及配置文件。"""
        for name in ("../escape.py", "a/b.py", "MAIN.py", ".env", "config.py", "aux.py", "link.py"):
            with self.subTest(name=name):
                data = io.BytesIO(self.raw)
                with zipfile.ZipFile(data, "a") as package:
                    info = zipfile.ZipInfo(name)
                    if name == "link.py":
                        info.external_attr = 0o120777 << 16
                    package.writestr(info, b"raise RuntimeError()")
                with self.assertRaises(ValueError):
                    validate(data.getvalue(), self.lock)
        with self.assertRaises(ValueError):
            validate(self.raw, {"packages": {}})

    def test_package_boundary(self):
        """只接受已声明子包，目录条目可选，拒绝嵌套、冲突和发布后漂移。"""
        source = SOURCE.parent / "data_verify_storage"
        raw = pack(source)
        manifest, files = validate(raw, self.lock)
        self.assertIn("validator/article.py", files)
        self.assertFalse(any(name.startswith("tests/") for name in files))
        for name in (
            "validator/../x.py",
            "validator/config.py",
            "validator/AUX.py",
            "validator/x/y.py",
            "validator/ARTICLE.py",
            "Validator/new.py",
            "validator.py",
            "other/",
            "tests/a.py",
        ):
            with self.subTest(path=name):
                data = io.BytesIO(raw)
                with zipfile.ZipFile(data, "a") as archive:
                    archive.writestr(name, b"")
                with self.assertRaises(ValueError):
                    validate(data.getvalue(), self.lock)
        data = io.BytesIO(raw)
        with zipfile.ZipFile(data, "a") as archive:
            archive.writestr("validator/", b"")
        key = manifest["component_id"]
        publish(self.root, "import", key, manifest["version"], self.lock, data.getvalue())
        release = read_catalog(self.root)["versions"][key][manifest["version"]]["release"]
        folder = verified_release(self.root, release, self.lock) / "validator"
        (folder / "article.py").write_bytes(b"")
        with self.assertRaises(ValueError):
            verified_release(self.root, release, self.lock)
        (folder / "article.py").write_bytes(files["validator/article.py"])
        (folder / "extra.py").touch()
        with self.assertRaises(ValueError):
            verified_release(self.root, release, self.lock)

    def test_storage_scope(self):
        """校验服务授权和文件目录，在调用业务入口前拒绝未配置的数据库和越界路径。"""
        queue = {
            "RABBITMQ_HOST": "localhost",
            "RABBITMQ_PORT": "5672",
            "RABBITMQ_VHOST": "/",
            "RABBITMQ_USERNAME": "test",
            "RABBITMQ_PASSWORD": "test",
        }
        release = {"component_id": "694a1a3c6d9534925bd9f70c", "sha256": "a" * 64}
        bindings = self.root / "bindings.json"
        directory = self.root / "files"
        directory.mkdir()
        with patch.dict(os.environ, {"CSI_COMPONENT_BINDINGS": str(bindings)}):
            for extra in ({"REDIS_HOST": "localhost"}, {"CSI_STORAGE_DIRECTORY": "relative"}):
                bindings.write_bytes(encode({release["sha256"]: {**queue, **extra}}))
                with self.assertRaises(ValueError):
                    service_bindings(release)
            bindings.write_bytes(
                encode({release["sha256"]: {**queue, "CSI_STORAGE_DIRECTORY": str(directory)}})
            )
            env = service_bindings(release)
        component = Mock()
        with (
            patch.dict(os.environ, env),
            patch.dict(sys.modules, {"main": component}),
            patch.object(component_entry, "mode", "storage", create=True),
            patch.object(component_entry, "offline", False, create=True),
        ):
            for target, name in [("redis", "missing"), ("file", "../outside"), ("file", str(self.root))]:
                with self.assertRaises(ValueError):
                    component_entry.run(SimpleNamespace(config={"target": target, "target_name": name}))
            component.run.assert_not_called()
            ctx = SimpleNamespace(config={"target": "file", "target_name": "data.json"})
            component_entry.run(ctx)
            self.assertEqual(Path(ctx.config["target_name"]), directory.resolve() / "data.json")
            component.run.assert_called_once_with(ctx)

    def test_immutable(self):
        """阻止同版本覆盖、环境漂移和展开文件篡改。"""
        with self.assertRaises(ValueError):
            publish(self.root, "import", COMPONENT, VERSION, self.lock, self.raw)
        self.assertIsNone(read_catalog(self.root)["versions"][COMPONENT][VERSION]["tested"])
        with self.assertRaises(ValueError):
            verified_release(self.root, self.release, {**self.lock, "python": "0"})
        code = verified_release(self.root, self.release, self.lock)
        (code / "main.py").write_bytes(b"")
        with self.assertRaises(ValueError):
            verified_release(self.root, self.release, self.lock)

    def test_versions(self):
        """两版独立试跑，导入新版后仍能复核旧制品。"""
        for version in (VERSION, "1.0.6"):
            if version != VERSION:
                source = self.root / "source"
                source.mkdir()
                (source / "main.py").write_bytes((SOURCE / "main.py").read_bytes())
                manifest = json.loads((SOURCE / "manifest.json").read_bytes())
                (source / "manifest.json").write_bytes(encode({**manifest, "version": version}))
                publish(self.root, "import", COMPONENT, version, self.lock, pack(source))
            release = read_catalog(self.root)["versions"][COMPONENT][version]["release"]
            process = launch(self.root, release, self.lock, sample=SOURCE / "test_config.json")
            self.addCleanup(terminate, process)
            self.assertEqual(process.wait(20), 0)
            publish(self.root, "test", COMPONENT, version, self.lock)
            self.assertTrue(read_catalog(self.root)["versions"][COMPONENT][version]["tested"])
        verified_release(self.root, self.release, self.lock)

    def test_online_collector_environment(self):
        """检查执行器只注入必要的有界配置，未连接引用输出时不下发队列凭据。"""
        values = {
            "CSI_COLLECTOR_RABBITMQ_HOST": "queue",
            "CSI_COLLECTOR_RABBITMQ_PORT": "5672",
            "CSI_COLLECTOR_RABBITMQ_VHOST": "/",
            "CSI_COLLECTOR_RABBITMQ_USERNAME": "service",
            "CSI_COLLECTOR_RABBITMQ_PASSWORD": "test",
            "CSI_COLLECTOR_EXPORT_DIR": "/other",
            "CSI_COLLECTOR_CONCURRENCY": "2",
            "HTTPS_PROXY": "http://example.invalid",
        }
        with patch.dict(os.environ, values, clear=True):
            env = collector_environment(self.root, False)
            self.assertEqual(env["CSI_COLLECTOR_EXPORT_DIR"], str(self.root / "exports"))
            self.assertEqual(env["CSI_COLLECTOR_CONCURRENCY"], "2")
            self.assertEqual(env["CSI_COLLECTOR_GET_RETRIES"], "1")
            self.assertNotIn("HTTPS_PROXY", env)
            self.assertNotIn("RABBITMQ_PASSWORD", env)
            self.assertEqual(collector_environment(self.root, True)["RABBITMQ_HOST"], "queue")
            for key, invalid in [
                ("RABBITMQ_PORT", "65536"),
                ("RABBITMQ_USERNAME", " "),
                ("CONCURRENCY", "9"),
                ("GET_RETRIES", "3"),
                ("TIMEOUT_SECONDS", "0"),
                ("INTERVAL_SECONDS", "bad"),
            ]:
                with self.subTest(key=key), patch.dict(os.environ, {"CSI_COLLECTOR_" + key: invalid}):
                    with self.assertRaises(ValueError):
                        collector_environment(self.root, True)

    def test_collector_sample(self):
        """以独立站点制品和统一 SDK 入口离线验证样本，禁止样本绑定业务队列。"""
        sources = SOURCE.parents[1] / "csi-collectors"
        raw = pack(sources / "bearblog")
        with patch.dict(self.lock["packages"], {"csi-base-component-sdk": "0.0.0"}):
            with self.assertRaisesRegex(ValueError, "采集器需要 SDK"):
                validate(raw, self.lock)
        version = json.loads((sources / "bearblog/manifest.json").read_bytes())["version"]
        publish(self.root, "import", "collector_bearblog", version, self.lock, raw)
        release = read_catalog(self.root)["versions"]["collector_bearblog"][version]["release"]
        sample = sources / "samples" / "bearblog.json"
        child = launch(self.root, release, self.lock, sample=sample)
        self.addCleanup(terminate, child)
        self.assertEqual(child.wait(20), 0)
        invalid = self.root / "invalid.json"
        invalid.write_bytes(encode({"outputs": {"a": {"type": "reference"}}}))
        with self.assertRaises(ValueError):
            launch(self.root, release, self.lock, sample=invalid)
        task = {
            "run_id": "collect",
            "collector_reference_output": True,
            "component_id": "694251b96d9534925bd9f6f3",
            "collector_releases": {"bearblog": release},
        }
        with patch.dict(os.environ, {"CSI_COLLECTOR_RABBITMQ_USERNAME": ""}), self.assertRaises(ValueError):
            launch(self.root, None, self.lock, task=task)

    def test_default_samples(self):
        """从独立制品验证分页、图片替换及前三条论坛记录的父子关系。"""
        sources = SOURCE.parents[1] / "csi-collectors"
        for site, ids in (
            ("nytimes_cn_news", ["sample-id", "20260210_second"]),
            ("huanqiu_news", ["abc", "xyz"]),
            ("sdm_bbs", ["10", "11", "13"]),
        ):
            with self.subTest(site=site):
                key = "collector_" + site
                version = json.loads((sources / site / "manifest.json").read_bytes())["version"]
                publish(self.root, "import", key, version, self.lock, pack(sources / site))
                release = read_catalog(self.root)["versions"][key][version]["release"]
                preview = self.root / f"{site}.jsonl"
                process = launch(
                    self.root,
                    release,
                    self.lock,
                    sample=sources / "samples" / f"{site}.json",
                    preview=preview,
                )
                self.addCleanup(terminate, process)
                self.assertEqual(process.wait(20), 0)
                rows = [json.loads(line) for line in preview.read_text(encoding="utf8").splitlines()]
                self.assertEqual([row["source_id"] for row in rows], ids)
                if site == "sdm_bbs":
                    self.assertEqual([row["parent_id"] for row in rows], ["10", "10", "11"])
                elif site == "huanqiu_news":
                    self.assertIn("data:image/png;base64,", rows[0]["raw_content"])

    def test_keyword_collectors(self):
        """通过实际 SDK 子进程核对栏目与搜索模式的预览、来源和翻页顺序。"""
        sources = SOURCE.parents[1] / "csi-collectors"
        for site, ids, section in (
            ("ifeng_news", ["first", "second"], "资讯"),
            ("anwangxia", ["101", "102"], "独家报道"),
            ("thepaper", ["411", "412"], "要闻"),
            ("wforum", ["1", "2"], "即时新闻"),
            ("twitter", ["101", "102"], "__default__"),
            ("javbus", ["100", "101", "200"], "老司机福利讨论区"),
        ):
            key = "collector_" + site
            version = json.loads((sources / site / "manifest.json").read_bytes())["version"]
            publish(self.root, "import", key, version, self.lock, pack(sources / site))
            release = read_catalog(self.root)["versions"][key][version]["release"]
            data = json.loads((sources / "samples" / f"{site}.json").read_bytes())
            for mode in ("default", "keyword"):
                with self.subTest(site=site, mode=mode):
                    data["config"]["crawler_type"] = mode
                    sample = self.root / f"{site}-{mode}.json"
                    sample.write_bytes(encode(data))
                    preview = sample.with_suffix(".jsonl")
                    process = launch(self.root, release, self.lock, sample=sample, preview=preview)
                    self.addCleanup(terminate, process)
                    self.assertEqual(process.wait(20), 0)
                    rows = [json.loads(line) for line in preview.read_text(encoding="utf8").splitlines()]
                    self.assertEqual([row["source_id"] for row in rows], ids)
                    expected = (
                        section if mode == "default" else ("样本" if site == "ifeng_news" else "关键词搜索")
                    )
                    self.assertEqual([row["section"] for row in rows], [expected] * len(ids))

    def test_component_samples(self):
        """共享环境试跑只使用普通值，不需要业务服务或凭据。"""
        for name in (
            "conditions_constructor",
            "content_embedding",
            "media_processor",
            "html_analyze",
            "data_storage",
            "data_verify_storage",
        ):
            with self.subTest(component=name):
                source = SOURCE.parent / name
                manifest = json.loads((source / "manifest.json").read_bytes())
                key, version = manifest["component_id"], manifest["version"]
                publish(self.root, "import", key, version, self.lock, pack(source))
                release = read_catalog(self.root)["versions"][key][version]["release"]
                sample = "test_config.json" if name == "conditions_constructor" else "offline_sample.json"
                process = launch(self.root, release, self.lock, sample=source / sample)
                self.addCleanup(terminate, process)
                self.assertEqual(process.wait(20), 0)
                if name != "conditions_constructor":
                    bad = self.root / "invalid.json"
                    bad.write_bytes(encode({"inputs": {"data_in": {"type": "value", "value": "queue"}}}))
                    with self.assertRaises(ValueError):
                        launch(self.root, release, self.lock, sample=bad)
                    with (
                        patch.dict(os.environ, {"CSI_COMPONENT_BINDINGS": ""}),
                        self.assertRaises(ValueError),
                    ):
                        launch(self.root, release, self.lock, task={"component_id": key})

    def test_review_rules(self):
        """上传只校验，审核确认后再离线试跑，成功后保留去重的预览结果。"""
        sources = SOURCE.parents[1] / "csi-collectors"
        raw = pack(sources / "example_news")
        folder = self.root / "staging" / ("a" * 32)
        folder.mkdir(parents=True)
        (folder / "package.zip").write_bytes(raw)
        (folder / "upload.json").write_bytes(encode({"sha256": digest(raw)}))
        process_upload(self.root, folder, self.lock)
        self.assertEqual(json.loads((folder / "inspection.json").read_bytes())["state"], "pending")
        self.assertNotIn("collector_example_news", read_catalog(self.root)["versions"])
        sample_id = "b" * 32
        (folder / (sample_id + ".json")).write_bytes((sources / "samples/example_news.json").read_bytes())
        (folder / "review.json").write_bytes(
            encode({"state": "testing", "sha256": digest(raw), "operator": "admin", "sample": sample_id})
        )
        process_upload(self.root, folder, self.lock)
        result = json.loads((folder / "result.json").read_bytes())
        self.assertEqual(result["state"], "tested", result)
        self.assertEqual([item["title"] for item in result["preview"]], ["新闻样本"])
        self.assertEqual(result["check"]["duplicate_count"], 1)
        self.assertEqual(result["request_stats"]["listing"], 2)
        self.assertEqual(result["request_stats"]["detail"], 1)
        self.assertEqual(result["request_stats"]["sent"], 0)
        self.assertEqual(result["check"]["pages"], 2)
        self.assertEqual(result["check"]["errors"], 0)
        version = json.loads((sources / "example_news" / "manifest.json").read_bytes())["version"]
        record = read_catalog(self.root)["versions"]["collector_example_news"][version]
        self.assertEqual(record["approved"]["operator"], "admin")
        self.assertTrue(record["tested"])

    def test_invalid_trial_stats(self):
        """即使子进程正常退出，离线统计不一致也不得登记通过。"""
        sources = SOURCE.parents[1] / "csi-collectors"
        source = self.root / "invalid_stats"
        source.mkdir()
        (source / "manifest.json").write_bytes((sources / "bearblog/manifest.json").read_bytes())
        (source / "collector.py").write_text(
            "def collect(ctx):\n    ctx.request_stats['total'] = 1\n    return iter(())\n", encoding="utf8"
        )
        raw = pack(source)
        folder = self.root / ("e" * 32)
        folder.mkdir()
        (folder / "package.zip").write_bytes(raw)
        (folder / "upload.json").write_bytes(encode({"sha256": digest(raw)}))
        process_upload(self.root, folder, self.lock)
        sample_id = "b" * 32
        (folder / (sample_id + ".json")).write_bytes((sources / "samples/bearblog.json").read_bytes())
        (folder / "review.json").write_bytes(
            encode({"state": "testing", "sha256": digest(raw), "operator": "admin", "sample": sample_id})
        )
        process_upload(self.root, folder, self.lock)
        result = json.loads((folder / "result.json").read_bytes())
        self.assertEqual(result, {"state": "failed", "message": "离线请求统计异常"})
        self.assertNotIn("collector_bearblog", read_catalog(self.root)["versions"])

    def test_retry_environment(self):
        """环境与原审核不一致时阻止复测，不启动试跑进程。"""
        folder = self.root / ("d" * 32)
        folder.mkdir()
        raw = pack(SOURCE.parents[1] / "csi-collectors" / "bearblog")
        (folder / "package.zip").write_bytes(raw)
        (folder / "upload.json").write_bytes(
            encode({"sha256": digest(raw), "retry_of": "a" * 32, "retry_environment": "0" * 64})
        )
        (folder / "review.json").write_bytes(encode({"state": "testing"}))
        with patch("component_runtime.review.launch") as launch_trial:
            process_upload(self.root, folder, self.lock)
            launch_trial.assert_not_called()
        result = json.loads((folder / "result.json").read_bytes())
        self.assertEqual(result["state"], "failed")
        self.assertIn("审核环境已变化", result["message"])
        self.assertFalse((folder / "claimed").exists())

    def test_reject_tampering(self):
        """审核后改包不得进入试跑或写入候选目录。"""
        folder = self.root / ("f" * 32)
        folder.mkdir()
        raw = pack(SOURCE.parents[1] / "csi-collectors" / "bearblog")
        (folder / "package.zip").write_bytes(raw)
        (folder / "upload.json").write_bytes(encode({"sha256": digest(raw)}))
        process_upload(self.root, folder, self.lock)
        (folder / "package.zip").write_bytes(raw + b"changed")
        (folder / "review.json").write_bytes(encode({"state": "testing"}))
        process_upload(self.root, folder, self.lock)
        self.assertEqual(json.loads((folder / "result.json").read_bytes())["state"], "failed")
        self.assertFalse((folder / "claimed").exists())

    def test_compose_worker(self):
        """验证容器轮询只向指定服务发送凭证，普通启动保持回环限制。"""
        api = "http://192.168.31.51:8000/api/v1"
        token = "t" * 40
        with self.assertRaises(ValueError):
            Worker(self.root, api, token, 2)
        for other in (
            "http://127.0.0.1:8080",
            "http://csi-back-api:8000",
            "http://192.168.31.51:65536",
            "http://192.168.31.51:0",
            "http://192.168.31.51:8000@other",
            "http://169.254.169.254:80",
            "http://8.8.8.8:8000",
            "http://192.168.31.51",
            "http://csi-back-api.example:8080",
            "http://csi-back-api:8080@other",
            api + "/../other",
            api + "?x=1",
            api + "#test",
        ):
            with self.assertRaises(ValueError):
                Worker(self.root, other, token, 2, compose=True)
        worker = Worker(self.root, api, token, 2, compose=True)
        self.addCleanup(worker.session.close)
        self.assertFalse(worker.session.trust_env)
        self.assertEqual(worker.session.headers["Authorization"], "Bearer " + token)
        worker.heartbeat = self.root / "heartbeat"
        stop = threading.Event()
        reply = Mock(status_code=200)
        reply.json.return_value = {"code": 0, "data": {"task": None, "stop": []}}
        with patch.object(worker.session, "post", return_value=reply) as post:
            with patch.object(stop, "wait", side_effect=lambda _: stop.set()):
                worker.serve(stop)
            self.assertTrue(worker.heartbeat.exists())
            self.assertEqual(len(post.call_args_list), 2)
            for call in post.call_args_list:
                self.assertEqual(call.args[0], api + "/action/local/poll")
                self.assertFalse(call.kwargs["allow_redirects"])
            self.assertTrue(post.call_args.kwargs["json"]["draining"])

    def test_independent_api_restart(self):
        """后端晚启动时持续重试，成功后才产生心跳，后端先停也能关闭。"""
        worker = Worker(self.root, "http://10.0.0.5:9000/custom/v1", "t" * 40, 2, compose=True)
        worker.heartbeat = self.root / "heartbeat"
        reply = Mock(status_code=200)
        reply.json.return_value = {"code": 0, "data": {"task": None, "stop": []}}
        stop = threading.Event()
        responses = [requests.ConnectionError(), reply, requests.ConnectionError()]
        with (
            patch.object(worker.session, "post", side_effect=responses) as post,
            patch.object(stop, "wait", side_effect=[None, None]),
            patch.object(stop, "is_set", side_effect=[False, False, True]),
            patch.object(Path, "touch") as touch,
        ):
            worker.serve(stop)
            touch.assert_called_once_with()
            self.assertEqual(
                [c.kwargs["json"]["draining"] for c in post.call_args_list], [False, False, True]
            )

    def test_worker(self):
        """用真实进程验证凭证交换、日志、输出、重启后领取和强制停止。"""
        received = []
        tasks = []
        stops = []
        token = "x" * 40

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                """禁用测试 HTTP 服务访问日志。"""
                pass

            def do_POST(self):
                """模拟执行服务与 SDK 回调，记录请求以核对结果。"""
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
                endpoint = self.path.split("/")[-1]
                received.append((endpoint, body, self.headers))
                data = {}
                if endpoint == "poll":
                    data = {"task": tasks.pop(0) if tasks else None, "stop": stops}
                elif endpoint == "token":
                    data = {"component_token": "only-sdk", "attempt": 1}
                elif endpoint == "embedding":
                    data = {"vector": [0.25, 0.75]}
                elif endpoint == "sample.png":
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.end_headers()
                    self.wfile.write(b"sample-image")
                    return
                elif endpoint == "init":
                    data = {
                        "action_id": "a",
                        "node_instance_id": "n",
                        "component_id": COMPONENT,
                        "component_run_id": self.path.split("/")[-2],
                        "attempt": 1,
                        "execution_backend": "local",
                        "config": {"field": "words", "words": ["测试"]},
                        "reference_consumer_ack_timeout_seconds": 21600,
                        "reference_consumer_ack_safety_margin_seconds": 300,
                    }
                    if data["component_run_id"] == "run3":
                        data.update(
                            component_id="694251b96d9534925bd9f6f3",
                            config={"output": "测试/本机.jsonl"},
                            inputs={"platforms": {"type": "value", "value": ["demo"]}},
                        )
                    if data["component_run_id"] in ("media_processor", "content_embedding", "html_analyze"):
                        data.update(component_id=key, **sample)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(encode({"code": 0, "data": data}))

            do_GET = do_POST

            def do_HEAD(self):
                """模拟对象尚未归档。"""
                self.send_response(404)
                self.end_headers()

            def do_PUT(self):
                """记录本机模拟存储实际收到的文件。"""
                received.append(("put", self.rfile.read(int(self.headers["Content-Length"])), self.headers))
                self.send_response(200)
                self.end_headers()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        api = f"http://127.0.0.1:{server.server_port}/api/v1"
        worker = Worker(self.root, api, token, 1)
        self.addCleanup(worker.session.close)
        task = {
            "claim_id": "a" * 32,
            "run_id": "run1",
            "component_id": COMPONENT,
            "release": self.release,
            "bootstrap": "one-use",
        }
        tasks.append(task)
        with patch.dict(os.environ, {"LOCAL_EXECUTOR_TOKEN": token, "MONGODB_PASSWORD": "secret"}):
            worker.poll()
        process = worker.processes[task["claim_id"]]
        self.addCleanup(terminate, process)
        self.assertEqual(process.wait(25), 0)
        worker.poll()
        self.assertEqual(received[-1][1]["reports"][0]["exit_code"], 0)
        self.assertTrue(any(k == "log-batches" and body["entries"] for k, body, _ in received))
        self.assertEqual(
            next(body["outputs"] for k, body, _ in received if k == "result"), {"words": ["测试"]}
        )
        for key, _, headers in received:
            if key == "poll":
                self.assertEqual(headers["Authorization"], "Bearer " + token)
            elif key == "token":
                self.assertEqual(headers["X-Component-Bootstrap"], "one-use")
            else:
                self.assertEqual(headers["Authorization"], "Bearer only-sdk")

        source = self.root / "slow"
        source.mkdir()
        manifest = json.loads((SOURCE / "manifest.json").read_bytes())
        (source / "manifest.json").write_bytes(encode({**manifest, "version": "1.0.6"}))
        (source / "main.py").write_text(
            "import os, time, pathlib\ndef run(ctx):\n"
            "    assert 'LOCAL_EXECUTOR_TOKEN' not in os.environ and 'MONGODB_PASSWORD' not in os.environ\n"
            "    pathlib.Path('ready').touch()\n    time.sleep(60)\n",
            encoding="utf8",
        )
        publish(self.root, "import", COMPONENT, "1.0.6", self.lock, pack(source))
        slow = read_catalog(self.root)["versions"][COMPONENT]["1.0.6"]["release"]
        tasks.append({**task, "run_id": "run2", "claim_id": "b" * 32, "release": slow})
        worker = Worker(self.root, api, token, 1)
        self.addCleanup(worker.session.close)
        with patch.dict(os.environ, {"LOCAL_EXECUTOR_TOKEN": token, "MONGODB_PASSWORD": "secret"}):
            worker.poll()
        child = worker.processes["b" * 32]
        self.addCleanup(terminate, child)
        marker = self.root / "runs" / digest(b"run2") / "ready"
        for _ in range(150):
            if marker.exists():
                break
            time.sleep(0.1)
        self.assertTrue(marker.exists())
        stops.append("b" * 32)
        worker.poll()
        self.assertNotEqual(child.wait(5), 0)
        worker.poll()
        self.assertNotEqual(received[-1][1]["reports"][0]["exit_code"], 0)

        # 模拟后端仅下发站点快照，验证真实子进程按采集器入口启动。
        manifest = json.loads((SOURCE.parents[1] / "csi-collectors/bearblog/manifest.json").read_bytes())
        demo = self.root / "demo"
        demo.mkdir()
        (demo / "manifest.json").write_bytes(encode({**manifest, "id": "demo"}))
        (self.root / "exports").mkdir()
        (demo / "collector.py").write_text(
            "def collect(ctx):\n"
            "    assert ctx.site == 'demo' and not ctx.offline\n"
            "    yield dict(uuid='item', source_id='1', entity_type='article', data_version=1,\n"
            "               spider_name=ctx.site, platform='示例', url='https://bearblog.dev/',\n"
            "               raw_content='本机采集', crawled_at='2026-01-01 08:00:00')\n",
            encoding="utf8",
        )
        publish(self.root, "import", "collector_demo", manifest["version"], self.lock, pack(demo))
        record = read_catalog(self.root)["versions"]["collector_demo"][manifest["version"]]["release"]
        tasks.append(
            {
                **task,
                "claim_id": "c" * 32,
                "run_id": "run3",
                "component_id": "694251b96d9534925bd9f6f3",
                "release": None,
                "collector_releases": {"demo": record},
            }
        )
        worker.poll()
        collector = worker.processes["c" * 32]
        self.addCleanup(terminate, collector)
        self.assertEqual(collector.wait(20), 0)
        worker.poll()
        last = next(body for key, body, _ in reversed(received) if key == "result")
        self.assertEqual(last["outputs"]["success_spiders"], ["demo"])
        self.assertEqual(last["outputs"]["output_file"], "run3/测试/本机.jsonl")
        exported = self.root / "exports" / last["outputs"]["output_file"]
        self.assertEqual(json.loads(exported.read_bytes())["raw_content"], "本机采集")
        self.assertEqual(list((self.root / "exports").iterdir()), [self.root / "exports/run3"])
        stats = last["outputs"]["request_stats"]["demo"]
        self.assertFalse(stats["offline"])
        self.assertEqual((stats["total"], stats["sent"], stats["limit"]), (0, 0, 2000))

        bindings = self.root / "bindings.json"
        base = f"http://127.0.0.1:{server.server_port}"
        for name in ("content_embedding", "media_processor", "html_analyze"):
            source = SOURCE.parent / name
            manifest = json.loads((source / "manifest.json").read_bytes())
            key, version = manifest["component_id"], manifest["version"]
            sample = json.loads((source / "offline_sample.json").read_bytes())
            values = {
                "RABBITMQ_HOST": "127.0.0.1",
                "RABBITMQ_PORT": "1",
                "RABBITMQ_USERNAME": "test",
                "RABBITMQ_PASSWORD": "test",
                "RABBITMQ_VHOST": "/",
            }
            if name == "content_embedding":
                values.update(ML_SERVICE_BASE_URL=base)
                sample["inputs"]["dict_in"]["value"]["text"] = "测试内容"
            elif name == "html_analyze":
                # 旧入口允许部分内联脚本，使用其真实清理结果作为迁移基线。
                html = sample["inputs"]["dict_in"]["value"]["raw_content"]
                expected = (
                    subprocess.check_output(
                        [
                            sys.executable,
                            "-B",
                            "-X",
                            "utf8",
                            "-c",
                            "from analyzer.html_analyzer import clean_html;import sys;print(clean_html(sys.argv[1]))",
                            html,
                        ],
                        cwd=source,
                        timeout=20,
                    )
                    .decode()
                    .strip()
                )
            elif name == "media_processor":
                values.update(
                    COS_ENDPOINT=base, COS_BUCKET="sample", COS_ACCESS_KEY="test", COS_SECRET_KEY="test"
                )
                sample["inputs"]["dict_in"]["value"]["media_resources"] = [base + "/sample.png"]
            publish(self.root, "import", key, version, self.lock, pack(source))
            release = read_catalog(self.root)["versions"][key][version]["release"]
            job = {**task, "component_id": key, "run_id": name, "release": release}
            with patch.dict(os.environ, {"CSI_COMPONENT_BINDINGS": str(bindings)}):
                cli = [
                    sys.executable,
                    "-m",
                    "component_runtime.runtime",
                    "--root",
                    self.root,
                    "check-bindings",
                    key,
                    version,
                ]
                for invalid in ({"x": values}, {release["sha256"]: {**values, "PYTHONPATH": "invalid"}}):
                    bindings.write_bytes(encode(invalid))
                    with self.assertRaises(ValueError):
                        launch(self.root, release, self.lock, task=job, api=api)
                    self.assertEqual(subprocess.run(cli, capture_output=True, timeout=15).returncode, 2)
                bindings.write_bytes(encode({release["sha256"]: values}))
                subprocess.run(cli, check=True, timeout=15)
                child = launch(self.root, release, self.lock, task=job, api=api)
                self.addCleanup(terminate, child)
                self.assertEqual(child.wait(25), 0)
            result = next(body for endpoint, body, _ in reversed(received) if endpoint == "result")
            output = result["outputs"]["dict_out"]
            if name == "content_embedding":
                self.assertEqual(output["vector"], [0.25, 0.75])
            elif name == "html_analyze":
                self.assertEqual(output["clean_content"], "离线样本")
                self.assertIn("离线样本", expected)
                self.assertEqual(output["safe_raw_content"], expected)
            else:
                self.assertEqual(output["media_summary"]["stored"], 1)
                self.assertEqual(
                    next(body for endpoint, body, _ in received if endpoint == "put"), b"sample-image"
                )


if __name__ == "__main__":
    unittest.main()
