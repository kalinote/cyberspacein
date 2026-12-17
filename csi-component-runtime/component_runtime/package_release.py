"""从完整开发工作区生成自研行动平台部署包，不执行上传、审批或部署。"""

import argparse
import json
import re
import sys
import zipfile
from pathlib import Path

from csi_base_component_sdk import __version__

from .artifacts import digest, encode, environment, pack, validate
from .runtime import _BINDINGS, _QUEUE


ROOT = Path(__file__).resolve().parents[2]


def write_bundle(target: Path, files: dict[str, bytes]) -> None:
    """生成只读校验清单，按稳定次序创建新 ZIP，再校验每个成员。

    Args:
        target: 不允许覆盖的交付文件。
        files: 相对路径及已筛选的文件内容。
    """
    checks = "".join(f"{digest(data)}  {name}\n" for name, data in sorted(files.items()))
    content = {**files, "SHA256SUMS": checks.encode()}
    with zipfile.ZipFile(target, "x") as archive:
        for name, data in sorted(content.items()):
            # 交付包仅含公开构建输入，容器内的非 root 账号也需要读取。
            member = zipfile.ZipInfo(name)
            member.create_system = 3
            member.external_attr = 0o100644 << 16
            archive.writestr(member, data, compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(target) as archive:
        if any(archive.read(name) != data for name, data in content.items()):
            raise ValueError("部署包校验失败")
    print(f"已校验 {target}，共 {len(content)} 个文件，SHA-256 {digest(target.read_bytes())}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frontend", required=True, type=Path, help="本次生产构建的前端静态目录")
    parser.add_argument("--output", type=Path, default=ROOT / "dist", help="新部署包输出目录")
    args = parser.parse_args()
    if sys.prefix == sys.base_prefix or not (args.frontend / "index.html").is_file():
        parser.error("请使用基础组件共享虚拟环境并提供已构建的前端目录")
    args.output.mkdir(parents=True, exist_ok=True)
    template = (ROOT / "csi-component-runtime/.env.example").read_text(encoding="utf8")
    tags = re.findall(r"^CSI_RUNTIME_TAG=(.*)$", template, re.M)
    if len(tags) != 1 or not re.fullmatch(re.escape(__version__) + r"(?:-[0-9]+)?", tags[0]):
        parser.error("组件镜像标签应为 SDK 版本号，可附加数字构建号")
    tag = tags[0]
    full = args.output / f"csi-action-P1-P8-{tag}.zip"
    runtime = args.output / f"csi-component-runtime-{tag}.zip"
    if full.exists() or runtime.exists():
        parser.error("同名交付包已存在，请指定新的输出目录")

    # 仅纳入构建所需源码和模板，排除真实环境配置、开发缓存和服务数据。
    files = {}
    for project in ("csi-component-runtime", "csi-back"):
        folder = ROOT / project
        dockerfile = (folder / "Dockerfile").read_text(encoding="utf8")
        paths = {"Dockerfile", ".dockerignore", ".env.example", "docker-compose.yaml"}
        for source in re.findall(r"^COPY (.+) ", dockerfile, re.M):
            paths.update(source.replace("${CSI_RUNTIME_TAG}", tag).split())
        if project == "csi-component-runtime":
            wheel = folder / f"csi_base_component_sdk-{tag}-py3-none-any.whl"
            if (
                wheel.name not in paths
                or not wheel.is_file()
                or "sdk.sha256" not in paths
                or digest(wheel.read_bytes()) != (folder / "sdk.sha256").read_text(encoding="ascii").strip()
            ):
                parser.error("组件镜像声明和 SDK 版本、摘要不一致")
        else:
            paths.remove("app")
            paths.update(
                path.relative_to(folder).as_posix()
                for path in (folder / "app").rglob("*")
                if path.is_file() and path.suffix in {".py", ".yml", ".md"}
            )
        for name in paths:
            path = folder / name
            if (
                not path.resolve().is_relative_to(folder)
                or path.is_symlink()
                or path.name in {".env", "bindings.json", "executor.env"}
                or ".." in path.parts
            ):
                parser.error("构建清单包含越界路径或配置文件")
            files[f"{project}/{name}"] = path.read_bytes()
    for path in args.frontend.rglob("*"):
        if not path.is_file():
            continue
        if path.is_symlink() or path.suffix not in {
            ".html",
            ".css",
            ".js",
            ".woff",
            ".woff2",
            ".ttf",
            ".svg",
            ".png",
            ".ico",
            ".webp",
        }:
            parser.error(f"前端产物包含未确认文件 {path.name}")
        files["csi-front/dist/" + path.relative_to(args.frontend).as_posix()] = path.read_bytes()

    records = []
    bindings = {}
    lock = environment()
    for kind in ("base_components", "csi-collectors"):
        for path in sorted((ROOT / kind).glob("*/manifest.json")):
            source = path.parent
            raw = pack(source)
            manifest, _ = validate(raw, lock)
            cid = manifest["component_id"]
            sha = digest(raw)
            stem = source.name + "-" + manifest["version"]
            if kind == "csi-collectors":
                sample = ROOT / "csi-collectors/samples" / f"{source.name}.json"
            else:
                sample = source / "offline_sample.json"
                if not sample.is_file():
                    sample = source / "test_config.json"
            data = json.loads(sample.read_bytes())
            data.pop("meta", None)
            if source.name == "str_list_constructor":
                data["config"]["keywords"] = ["新闻", "科技"]
            if any(v.get("type") != "value" for k in ("inputs", "outputs") for v in data.get(k, {}).values()):
                parser.error(f"{stem} 含业务队列，不能作为试跑样本")
            if cid in _BINDINGS:
                bindings[sha] = dict.fromkeys(sorted(_BINDINGS[cid][0] | _QUEUE), "")
            files[f"uploads/{stem}.zip"] = raw
            files[f"samples/{stem}.json"] = encode(data)
            records.append(
                dict(
                    package=stem + ".zip",
                    component_id=cid,
                    version=manifest["version"],
                    sha256=sha,
                    sample=stem + ".json",
                    bindings=cid in _BINDINGS,
                )
            )
    if len(records) != 18 or len({item["component_id"] for item in records}) != 18 or len(bindings) != 5:
        parser.error("应包含 7 个普通组件、10 个生产站点、1 个示例和 5 组空白绑定")
    files["packages.json"] = json.dumps(records, indent=2, ensure_ascii=False).encode()
    files["bindings.example.json"] = encode(bindings)
    guide = (ROOT / "docs/action-runtime-refactor.md").read_text(encoding="utf8")
    files["DEPLOY.txt"] = guide[guide.index("## 16. ") :].encode()
    write_bundle(runtime, {k: v for k, v in files.items() if k.startswith("csi-component-runtime/")})
    write_bundle(full, files)
