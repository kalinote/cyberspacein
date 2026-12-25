"""本机受信任组件的离线打包、静态校验和版本切换。"""

import ast
import getpass
import hashlib
import io
import json
import os
import platform
import re
import stat
import tempfile
import zipfile
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path

MAX_BYTES = 8 * 1024 * 1024


def digest(data: bytes) -> str:
    """计算制品和环境锁使用的摘要。"""
    return hashlib.sha256(data).hexdigest()


def environment() -> dict:
    """记录共享环境解释器和安装包的精确版本。"""
    packages = {}
    for dist in metadata.distributions():
        name = re.sub(r"[-_.]+", "-", dist.name.lower())
        packages.setdefault(name, dist.version)
    return {
        "python": platform.python_version(),
        "platform": platform.system(),
        "machine": platform.machine(),
        "packages": packages,
    }


def encode(value: dict) -> bytes:
    """按稳定顺序生成目录和环境锁的 JSON。"""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2).encode()


def packages(manifest: dict) -> set[str]:
    """只允许清单显式声明一层 Python 子包，排除保留名和大小写冲突。"""
    names = manifest.get("packages", []) if isinstance(manifest, dict) else []
    if (
        not isinstance(names, list)
        or any(
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", name)
            or re.fullmatch(
                r"(?i)main|tests?|__pycache__|config|settings|credentials|secrets|con|prn|aux|nul|com[1-9]|lpt[1-9]",
                name,
            )
            for name in names
        )
        or len({name.lower() for name in names}) != len(names)
    ):
        raise ValueError("组件子包声明无效")
    return set(names)


def pack(source: Path) -> bytes:
    """只打包根目录清单、Python 模块和显式声明的子包。"""
    stream = io.BytesIO()
    manifest = source / "manifest.json"
    if manifest.is_symlink() or not manifest.is_file() or manifest.stat().st_size > MAX_BYTES:
        raise ValueError("组件清单无效")
    paths = [manifest, *source.glob("rules.json"), *sorted(source.glob("*.py"))]
    for name in sorted(packages(json.loads(manifest.read_bytes()))):
        folder = source / name
        if folder.is_symlink() or folder.is_junction() or not folder.is_dir():
            raise ValueError("组件子包目录无效")
        paths.extend(sorted(folder.glob("*.py")))
    with zipfile.ZipFile(stream, "w") as archive:
        for path in paths:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
                raise ValueError("组件源文件无效")
            archive.writestr(zipfile.ZipInfo(path.relative_to(source).as_posix()), path.read_bytes())
            if stream.tell() > MAX_BYTES:
                raise ValueError("制品过大")
    return stream.getvalue()


def validate(raw: bytes, lock: dict) -> tuple[dict, dict[str, bytes]]:
    """不导入代码，限制子包层级、固定入口和共享环境已锁定的依赖。

    Args:
        raw: 受大小限制的 ZIP 原包。
        lock: 当前共享环境的完整版本记录。
    """
    if len(raw) > MAX_BYTES:
        raise ValueError("制品过大")
    files = {}
    seen = set()
    folders = set()
    remaining = MAX_BYTES
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        if len(archive.infolist()) > 64:
            raise ValueError("文件数量超过限制")
        for info in archive.infolist():
            name = info.filename
            leaf = name.rsplit("/", 1)[-1]
            if info.is_dir():
                if (
                    info.orig_filename != name
                    or name.lower() in seen
                    or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}/", name)
                    or stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFDIR)
                    or info.file_size
                    or info.flag_bits & 1
                ):
                    raise ValueError("压缩包子目录无效")
                seen.add(name.lower())
                folders.add(name[:-1])
                continue
            if (
                info.orig_filename != name
                or name.lower() in seen
                or leaf.lower() in {"config.py", "settings.py", "credentials.py", "secrets.py"}
                or not re.fullmatch(
                    r"(?:manifest|rules)\.json|(?:[A-Za-z_][A-Za-z0-9_]{0,79}/)?[A-Za-z_][A-Za-z0-9_]{0,79}\.py",
                    name,
                )
                or re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])\.py", leaf)
                or stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG)
                or info.flag_bits & 1
                or info.file_size > remaining
                or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
            ):
                raise ValueError("压缩包内包含非法、重复或超限文件")
            seen.add(name.lower())
            files[name] = archive.read(info)
            remaining -= len(files[name])
    if "manifest.json" not in files:
        raise ValueError("缺少清单或入口")
    manifest = json.loads(files["manifest.json"])
    declared = packages(manifest)
    if not folders <= declared:
        raise ValueError("压缩包存在未声明的子目录")
    if isinstance(manifest, dict) and manifest.get("type") == "collector":
        rule_mode = manifest.get("runtime") == "rules"
        if set(files) != {"manifest.json", "rules.json" if rule_mode else "collector.py"}:
            raise ValueError("采集器只允许清单和对应的实现文件")
        from csi_base_component_sdk import __version__ as sdk_version

        if lock["packages"].get("csi-base-component-sdk") != sdk_version or not lock["packages"].get(
            "beautifulsoup4"
        ):
            raise ValueError(f"采集器需要 SDK {sdk_version} 和共享环境中的 beautifulsoup4")
        from csi_base_component_sdk.collector import validate_manifest

        validate_manifest(manifest)
        if manifest["id"] == "telegram":
            private = Path("/opt/csi/telegram-libs")
            packages_installed = lock["packages"]
            if private.is_dir():
                packages_installed = {
                    re.sub(r"[-_.]+", "-", dist.name.lower()): dist.version
                    for dist in metadata.distributions(path=[str(private)])
                }
            required = {"telethon": "1.46.0", "python-socks": "2.8.2", "pyaes": "1.6.1", "rsa": "4.9.1", "pyasn1": "0.6.5"}
            if any(packages_installed.get(key) != value for key, value in required.items()):
                raise ValueError("Telegram 采集依赖与锁定版本不一致")
        if rule_mode:
            from csi_base_component_sdk.collector.rules import validate_rules

            validate_rules(json.loads(files["rules.json"]), manifest["domains"])
            return {**manifest, "component_id": "collector_" + manifest["id"]}, files
        tree = ast.parse(files["collector.py"], filename="collector.py")
        entries = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "collect"]
        if (
            len(entries) != 1
            or len(entries[0].args.args) != 1
            or entries[0].args.kwonlyargs
            or entries[0].args.posonlyargs
        ):
            raise ValueError("采集器需要同步 collect(ctx) 入口")
        return {**manifest, "component_id": "collector_" + manifest["id"]}, files
    if (
        not isinstance(manifest, dict)
        or "main.py" not in files
        or "rules.json" in files
        or set(manifest) - {"packages"} != {"component_id", "version", "name", "entrypoint", "dependencies"}
        or declared != {name.split("/")[0] for name in files if "/" in name}
        or any(f"{name}/__init__.py" not in files or f"{name}.py".lower() in seen for name in declared)
        or not all(isinstance(manifest[k], str) for k in ("component_id", "version", "name"))
        or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", manifest["component_id"])
        or manifest["component_id"].startswith("collector_")
        or manifest["component_id"] == "694251b96d9534925bd9f6f3"
        or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", manifest["version"])
        or not 1 <= len(manifest["name"].strip()) <= 100
        or manifest["entrypoint"] != "main:run"
        or not isinstance(manifest["dependencies"], dict)
        or not manifest["dependencies"].get("csi-base-component-sdk")
    ):
        raise ValueError("清单格式或入口无效")
    for name, version in manifest["dependencies"].items():
        if not isinstance(version, str) or lock["packages"].get(name) != version:
            raise ValueError(f"共享环境依赖不匹配 {name}")
    for name, data in files.items():
        if name.endswith(".py"):
            tree = ast.parse(data, filename=name)
            if name == "main.py" and not any(
                isinstance(node, ast.FunctionDef)
                and node.name == "run"
                and len(node.args.posonlyargs + node.args.args) == 1
                and not node.args.kwonlyargs
                for node in tree.body
            ):
                raise ValueError("缺少 run(ctx) 入口")
    return manifest, files


def read_catalog(root: Path) -> dict:
    """读取本机发布目录。"""
    path = root / "catalog" / "catalog.json"
    return json.loads(path.read_bytes()) if path.exists() else {"versions": {}, "history": []}


def verified_release(root: Path, release: dict, lock: dict) -> Path:
    """复核运行快照、压缩包、环境及展开后的每个文件，拒绝版本漂移。"""
    sha = release["sha256"]
    if not re.fullmatch("[a-f0-9]{64}", sha) or digest(encode(lock)) != release["environment"]:
        raise ValueError("运行环境或制品摘要无效")
    package = root / "artifacts" / sha / "package.zip"
    if package.stat().st_size > MAX_BYTES:
        raise ValueError("制品过大")
    raw = package.read_bytes()
    if digest(raw) != sha:
        raise ValueError("原包摘要不匹配")
    manifest, files = validate(raw, lock)
    if any(release[key] != manifest[key] for key in ("component_id", "version")):
        raise ValueError("组件或版本不匹配")
    code = root / "releases" / sha
    expected = {name.split("/")[0] for name in files}
    if code.is_symlink() or code.is_junction() or {p.name for p in code.iterdir()} != expected:
        raise ValueError("发布目录异常")
    for package in packages(manifest):
        folder = code / package
        contents = {name.split("/")[1] for name in files if name.startswith(package + "/")}
        if (
            folder.is_symlink()
            or folder.is_junction()
            or not folder.is_dir()
            or {p.name for p in folder.iterdir()} != contents
        ):
            raise ValueError("发布子包异常")
    for name, data in files.items():
        path = code / name
        if (
            path.is_symlink()
            or not path.is_file()
            or path.stat().st_size != len(data)
            or path.read_bytes() != data
        ):
            raise ValueError("发布文件被修改")
    return code


def publish(
    root: Path,
    operation: str,
    component_id: str,
    version: str,
    lock: dict,
    raw: bytes | None = None,
    *,
    reviewer: str | None = None,
):
    """串行更新发布目录，导入只登记版本，试跑成功后才允许切换。

    Args:
        root: 执行数据根目录。
        operation: 导入或确认试跑，生效版本由 CSI 管理接口切换。
        component_id: 原蓝图使用的稳定标识。
        version: 要操作的版本。
        lock: 共享环境快照。
        raw: 管理员已审核的原包。
        reviewer: 平台审核人标识，离线导入保留本地账户。
    """
    directory = root / "catalog"
    directory.mkdir(parents=True, exist_ok=True)
    guard = directory / "publish.lock"
    with guard.open("x"):
        pass
    try:
        catalog = read_catalog(root)
        versions = catalog["versions"].setdefault(component_id, {})
        audit = {"operator": getpass.getuser(), "time": datetime.now(timezone.utc).isoformat()}
        if operation == "import":
            manifest, files = validate(raw, lock)
            if (
                component_id != manifest["component_id"]
                or version != manifest["version"]
                or version in versions
            ):
                raise ValueError("清单不匹配或版本已存在")
            sha = digest(raw)
            revision = digest(encode(lock))
            for folder, name, data in [
                (root / "artifacts" / sha, "package.zip", raw),
                (root / "environments" / revision, "lock.json", encode(lock)),
                *((root / "releases" / sha, name, data) for name, data in files.items()),
            ]:
                folder.mkdir(parents=True, exist_ok=True)
                if folder.is_symlink() or folder.is_junction():
                    raise ValueError("制品目录不允许链接")
                target = folder / name
                if target.parent != folder:
                    if target.parent.is_symlink() or target.parent.is_junction():
                        raise ValueError("子包目录不允许链接")
                    target.parent.mkdir(exist_ok=True)
                if target.is_symlink():
                    raise ValueError("制品文件不允许链接")
                if target.exists():
                    if target.read_bytes() != data:
                        raise ValueError("已有制品内容冲突")
                else:
                    with target.open("xb") as output:
                        output.write(data)
            release = {
                "component_id": component_id,
                "version": version,
                "sha256": sha,
                "environment": revision,
            }
            verified_release(root, release, lock)
            versions[version] = {"release": release, "manifest": manifest, "approved": audit, "tested": None}
        elif operation == "test":
            record = versions[version]
            verified_release(root, record["release"], lock)
            record["tested"] = audit
            if reviewer:
                record["approved"]["operator"] = reviewer
        else:
            raise ValueError("未登记的组件或操作")
        catalog["history"].append(
            {**audit, "operation": operation, "component_id": component_id, "version": version}
        )
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as temp:
            temp.write(encode(catalog))
            temp.flush()
            os.fsync(temp.fileno())
        os.chmod(temp.name, 0o644)
        os.replace(temp.name, directory / "catalog.json")
    finally:
        guard.unlink()
