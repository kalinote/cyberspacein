"""检查单机两个独立 Compose 项目的连接约定，不读取真实凭据或连接 Docker。"""

from hashlib import sha256
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[3]
CONFIG = yaml.safe_load((ROOT / "csi-back/docker-compose.yaml").read_bytes())
RUNTIME = yaml.safe_load((ROOT / "csi-component-runtime/docker-compose.yaml").read_bytes())
SERVICES = CONFIG["services"]
REVIEW = RUNTIME["services"]["csi-component-review"]
EXECUTOR = RUNTIME["services"]["csi-component-executor"]


def test_independent_projects():
    """两个项目独立构建和启停，通过宿主机发布端口连接。"""
    assert set(SERVICES) == {"csi-back-api", "csi-action-scheduler", "csi-alert-worker", "csi-analysis-worker"}
    assert "container_name" not in SERVICES["csi-analysis-worker"]
    assert set(RUNTIME["services"]) == {"csi-component-review", "csi-component-executor"}
    assert RUNTIME["name"] == "csi-component-runtime"
    for project in (CONFIG, RUNTIME):
        assert "networks" not in project
        for service in project["services"].values():
            assert "networks" not in service
            assert set(service.get("depends_on", {})) <= set(project["services"])
            if "build" in service and project is CONFIG:
                assert service["build"] == "."
    templates = []
    for folder in ("csi-back", "csi-component-runtime"):
        lines = (ROOT / folder / ".env.example").read_text(encoding="utf8").splitlines()
        templates.append(dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#")))
    backend, runtime = templates
    shared = {"CSI_COMPONENT_ROOT", "SERVER_HOST", "SERVER_PORT", "LOCAL_EXECUTOR_TOKEN", "API_V1_STR"}
    assert runtime.keys() & backend.keys() == shared
    assert all(runtime[key] == backend[key] for key in shared)
    collector = {key for key in runtime if key.startswith("CSI_COLLECTOR_")}
    assert len(collector) == 9
    assert runtime.keys() - shared - collector == {"CSI_RUNTIME_TAG", "CSI_EXECUTOR_CAPACITY"}
    for key in collector:
        assert EXECUTOR["environment"][key] == "${" + key + ":-" + runtime[key] + "}"
    assert not runtime["CSI_COLLECTOR_RABBITMQ_PASSWORD"]


def test_analysis_worker_and_migration_image():
    """独立分析进程使用同一套生效配置，镜像包含手动迁移入口。"""
    api = SERVICES["csi-back-api"]
    worker = SERVICES["csi-analysis-worker"]
    assert api["environment"]["CSI_ANALYSIS_WORKER_MODE"] == "separate"
    assert api["environment"]["NANOBOT_RUNTIME_WORKER_ENABLED"] == "false"
    assert worker["environment"]["CSI_PROCESS_ROLE"] == "analysis-worker"
    assert worker["env_file"] == api["env_file"]
    assert worker["environment"]["CSI_SYSTEM_CONFIG_FILE"] == api["environment"]["CSI_SYSTEM_CONFIG_FILE"]
    assert "./data:/app/data" in worker["volumes"] and "./data:/app/data" in api["volumes"]
    assert worker["depends_on"]["csi-back-api"]["condition"] == "service_healthy"
    assert worker["command"] == ["python", "-m", "app.analysis_worker"]
    assert worker["healthcheck"]["test"] == ["CMD", *worker["command"], "healthcheck"]
    backend = ROOT / "csi-back"
    dockerfile = (backend / "Dockerfile").read_text(encoding="utf8").splitlines()
    rules = (backend / ".dockerignore").read_text(encoding="utf8").splitlines()
    scripts = {name for line in dockerfile if line.endswith(" ./scripts/") for name in line.split()[1:-1]}
    for script in ("scripts/action_exit_audit.py", "scripts/analysis_migration.py"):
        assert script in scripts and (backend / script).is_file()
        assert rules.index("!" + script) > rules.index("scripts/**")
    assert not any("analysis_migration" in line for line in dockerfile if not line.startswith("COPY "))


def test_component_image_and_identity():
    """检查两个角色共用同一个镜像、不同身份和独立的临时目录。"""
    assert REVIEW["image"] == EXECUTOR["image"]
    tag = REVIEW["build"]["args"]["CSI_RUNTIME_TAG"]
    assert tag.startswith("${CSI_RUNTIME_TAG:?") and REVIEW["image"] == "csi-component-runtime:" + tag
    assert REVIEW["build"] == {"context": ".", "args": {"CSI_RUNTIME_TAG": tag}}
    assert REVIEW["command"][:2] == ["-m", "component_runtime.review"]
    assert EXECUTOR["command"][:2] == ["-m", "component_runtime.runtime"]
    assert "build" not in EXECUTOR
    assert REVIEW["user"] == "10001:10001" and EXECUTOR["user"] == "10002:10001"
    for role in (REVIEW, EXECUTOR):
        assert role["init"] and role["read_only"] and role["cap_drop"] == ["ALL"]
        assert "no-new-privileges:true" in role["security_opt"]
        assert role["tmpfs"][0].startswith("/tmp:") and role["healthcheck"]["test"][0] == "CMD"
        assert "ports" not in role and not role.get("privileged")


def test_component_build_context():
    """检查仅发布组件项目即可构建镜像，且不复制任何环境配置。"""
    context = ROOT / "csi-component-runtime" / REVIEW["build"]["context"]
    dockerfile = (context / "Dockerfile").read_text(encoding="utf8")
    template = (context / ".env.example").read_text(encoding="utf8").splitlines()
    version, = [line.split("=", 1)[1] for line in template if line.startswith("CSI_RUNTIME_TAG=")]
    assert version and version not in dockerfile
    assert dockerfile.index("ARG CSI_RUNTIME_TAG") < dockerfile.index("COPY sdk.sha256")
    inputs = {
        name
        for line in dockerfile.splitlines() if line.startswith("COPY ")
        for name in line.split()[1:-1]
    }
    assert (context / ".dockerignore").read_text().splitlines()[:3] == [
        "**", "!component_runtime/", "component_runtime/**"
    ]
    assert set((context / ".dockerignore").read_text().splitlines()[3:]) == {
        "!" + n.replace("${CSI_RUNTIME_TAG}", "*") for n in inputs
    }
    wheel = "csi_base_component_sdk-${CSI_RUNTIME_TAG}-py3-none-any.whl"
    assert wheel in inputs and f'wheel="{wheel}"' in dockerfile
    inputs = {name.replace("${CSI_RUNTIME_TAG}", version) for name in inputs}
    assert {n for n in inputs if n.endswith(".py")} == {
        f"component_runtime/{name}.py"
        for name in ("__init__", "artifacts", "component_entry", "review", "runtime")
    }
    for name in inputs:
        assert (context / name).resolve().is_relative_to(context) and (context / name).is_file()
    wheel_path = context / wheel.replace("${CSI_RUNTIME_TAG}", version)
    assert sha256(wheel_path.read_bytes()).hexdigest() == (context / "sdk.sha256").read_text().strip()
    assert dockerfile.index("sha256sum -c -") < dockerfile.index('pip install --no-index --no-deps "./$wheel"')
    assert ' = "$CSI_RUNTIME_TAG"' in dockerfile
    assert "csi-base-component-sdk" not in (context / "requirements.txt").read_text(encoding="utf8")
    assert "python -m pip check" in dockerfile
    assert "requirements.txt" in inputs
    assert not any(line.startswith("-r") for line in (context / "requirements.txt").read_text(encoding="utf8").splitlines())


def test_component_network_and_credentials():
    """审核完全断网，执行器按 API 的宿主机地址、发布端口和前缀访问。"""
    api = SERVICES["csi-back-api"]
    assert REVIEW["network_mode"] == "none"
    assert not {"env_file", "environment", "networks"}.intersection(REVIEW)
    assert "network_mode" not in EXECUTOR and "network_mode" not in api
    assert "env_file" not in EXECUTOR
    assert set(EXECUTOR["environment"]) == {
        "LOCAL_EXECUTOR_TOKEN", "CSI_COMPONENT_BINDINGS",
        "CSI_COLLECTOR_CONCURRENCY", "CSI_COLLECTOR_TIMEOUT_SECONDS",
        "CSI_COLLECTOR_INTERVAL_SECONDS", "CSI_COLLECTOR_GET_RETRIES",
        *("CSI_COLLECTOR_RABBITMQ_" + key for key in ("HOST", "PORT", "USERNAME", "PASSWORD", "VHOST")),
    }
    for role in (api, SERVICES["csi-action-scheduler"]):
        env = role["environment"]
        assert env["LOCAL_EXECUTOR_IP"] == "${LOCAL_EXECUTOR_IP:-docker-host}"
        assert env["LOCAL_EXECUTOR_TOKEN"] == EXECUTOR["environment"]["LOCAL_EXECUTOR_TOKEN"]
    assert "depends_on" not in EXECUTOR
    assert "--compose" in EXECUTOR["command"]
    env = api["environment"]
    assert env["SERVER_HOST"].startswith("${SERVER_HOST:?")
    assert env["SERVER_PORT"] == "${SERVER_PORT:-8000}"
    assert api["ports"] == [env["SERVER_PORT"] + ":8080"]
    url = EXECUTOR["command"][EXECUTOR["command"].index("--api") + 1]
    assert url == "http://" + env["SERVER_HOST"] + ":" + env["SERVER_PORT"] + "${API_V1_STR:-/api/v1}"


def test_component_mounts():
    """检查共享目录的挂载来源和每个角色的可写范围。"""
    for role, writable, readonly in (
        (SERVICES["csi-back-api"], {"staging"}, {"catalog"}),
        (REVIEW, {"staging", "artifacts", "catalog", "environments", "releases"}, set()),
        (EXECUTOR, {"runs", "storage", "exports"}, {"artifacts", "catalog", "environments", "releases", "bindings"}),
    ):
        mounts = [v for v in role["volumes"] if isinstance(v, dict)]
        assert len(mounts) == len(readonly | writable)
        for mount in mounts:
            assert mount["type"] == "bind" and mount["bind"]["create_host_path"] is False
            source = mount["source"].removeprefix("${CSI_COMPONENT_ROOT:-/srv/csi-components}/")
            assert source in (readonly if mount.get("read_only") else writable)
            target = {"bindings": "/etc/csi", "storage": "/srv/csi-storage"}.get(
                source, f"/srv/csi-components/{source}"
            )
            if role is SERVICES["csi-back-api"]:
                target = role["environment"][
                    "LOCAL_COMPONENT_CATALOG" if source == "catalog" else "LOCAL_COMPONENT_INBOX"
                ]
                target = target.removesuffix("/catalog.json")
            assert mount["target"] == target
