"""编译时只向经核验的共享运行环境、制品和安全投递链冻结文件能力。"""

from collections import defaultdict
import json
from pathlib import Path

from app.core.config import settings
from app.schemas.constants import LOCAL_BACKEND

from .policy import FileSettings, digest, policy

PROTOCOL = "csi.files.v1"
HTML = "6968a5786d9534925bd9f933"
MEDIA = "6ad1bbe797db74d4c4ba24d3"
EMBED = "69770a796d9534925bd9fa49"
VERIFY = "69665f9d6d9534925bd9f910"
STORAGE = "694a1a3c6d9534925bd9f70c"
PRODUCERS = {HTML: "collected_html", MEDIA: "attachments"}
MEDIA_SCOPES = {"process_html": "collected_html", "process_cover": "cover", "process_attachments": "attachments"}
REGISTER = {"resolve", "register", "status"}
COMMIT = {"prepare", "commit"}
PROTECTED = {"files", "file_references", "file_sync_heads", "file_jobs"}


def freeze_files(nodes, edges, revision, *, debug=False):
    """按受控版本清单和完整的出边验证决定是否允许内部句柄流转。

    Args:
        nodes: 当前有效节点，执行配置只由编译器构造。
        edges: 已校验无环的实际投递边。
        revision: 持久化的蓝图版本。
        debug: 调试节点不领取在线文件权限。
    """
    configs, ids = {}, {}
    for node in nodes:
        config = node.execution.config.get("component") or {}
        components = config.get("component_ids") or []
        if STORAGE in components:
            storage = node.instance_config.get("target")
            if isinstance(storage, dict):
                storage = storage.get("value")
            target = node.instance_config.get("target_name")
            if isinstance(target, dict):
                target = target.get("value")
            if storage == "mongodb" and isinstance(target, str) and target.strip().lower().split(".")[-1] in PROTECTED:
                raise ValueError("通用存储节点不能访问文件库内部集合")
        if len(components) == 1 and components[0] in {*PRODUCERS, EMBED, VERIFY}:
            configs[node.id], ids[node.id] = config, components[0]
    if not configs or debug:
        return
    try:
        binding = policy()
    except ValueError:
        if FileSettings().sdk_mode == "required":
            raise
        return
    options = binding.config
    mode = options.sdk_mode
    selected = {value.strip() for value in options.sdk_revisions.split(",") if value.strip()}
    # 常规蓝图执行没有修订号。只有全量非阻塞登记允许它们领取同样经过制品核验的能力。
    if mode == "off" or not ((revision and revision in selected) or (mode == "shadow" and "*" in selected)):
        return
    try:
        check = json.loads(Path(options.sdk_release_file).read_text(encoding="utf-8"))
        if (
            check["protocol"] != PROTOCOL or not isinstance(check["components"], dict) or not check["environment"]
            or check["binding"] != digest([settings.COS_ENDPOINT.rstrip("/"), binding.bucket])
        ):
            raise ValueError
    except (OSError, ValueError, TypeError, KeyError):
        if mode == "required":
            raise ValueError("文件协议缺少当前运行环境的制品验收清单") from None
        return
    # 历史清单和已冻结的行动仍按原来的单层权限运行。
    unified = check.get("media_layers") == sorted(MEDIA_SCOPES.values())
    layers = {}
    for node in nodes:
        cid = ids.get(node.id)
        if cid == MEDIA and unified:
            enabled = []
            for option, layer in MEDIA_SCOPES.items():
                flag = node.instance_config.get(option, True)
                if isinstance(flag, dict):
                    flag = flag.get("value", True)
                if flag is True:
                    enabled.append(layer)
            if enabled:
                layers[node.id] = enabled
        elif cid in PRODUCERS and not unified:
            layers[node.id] = [PRODUCERS[cid]]
    accepted = {}
    for key, config in configs.items():
        cid = ids[key]
        if cid in PRODUCERS and key not in layers:
            continue
        release = config.get("local_releases", {}).get(cid) or {}
        if (
            release.get("component_id") == cid and release.get("sha256")
            and release.get("environment") == check["environment"]
            and release["sha256"] == check["components"].get(cid)
            and config.get("execution_backends", {}).get(cid) == LOCAL_BACKEND
        ):
            accepted[key] = release
        elif mode == "required":
            raise ValueError(f"节点 {key} 的制品或执行环境未通过文件协议验收")
    outgoing, upstream = defaultdict(list), defaultdict(set)
    for edge in edges:
        outgoing[edge.source].append(edge)
    # 从终点向前归并。任何一条出边不能接收内部字段时，整个该分支禁止透传。
    terminals = {key: {key} for key in accepted if ids[key] == VERIFY}
    for _ in range(len(accepted)):
        changed = False
        for key in accepted.keys() - terminals.keys():
            links = outgoing[key]
            if links and all(e.data_type == "reference" and e.target in terminals for e in links):
                terminals[key] = set().union(*(terminals[e.target] for e in links))
                changed = True
        if not changed:
            break
    for key, cid in ids.items():
        if key not in layers or key not in accepted:
            continue
        if key not in terminals and mode == "required":
            raise ValueError(f"文件生产节点 {key} 存在未接入回执的输出或混合导出支路")
        for target in terminals.get(key, ()):
            upstream[target].add(key)
    if mode == "required" and not upstream:
        raise ValueError("强制登记需要已核验的文件生产与最终存储链路")
    # 透传节点必须同时位于已验收的生产端下游和存储端上游。
    forwarding = set()
    stack = [key for key in terminals if key in layers]
    while stack:
        for edge in outgoing[stack.pop()]:
            if ids[edge.target] == EMBED and edge.target not in forwarding:
                forwarding.add(edge.target)
                stack.append(edge.target)
    for key, release in accepted.items():
        cid = ids[key]
        if cid == VERIFY and not upstream[key]:
            continue
        if cid == EMBED and key not in forwarding:
            continue
        ops = (REGISTER if cid in PRODUCERS else COMMIT) | {"receipts"} if cid != EMBED else set()
        configs[key]["files"] = {
            "protocol": PROTOCOL, "mode": mode, "operations": sorted(ops),
            "component_id": cid, "node_id": key, "release": dict(release),
            "layer": PRODUCERS.get(cid, "") if not unified else "",
            "layers": layers.get(key, []), "upstream": sorted(upstream[key]),
            "upstream_layers": sorted({layer for source in upstream[key] for layer in layers[source]}),
            "terminals": sorted(terminals.get(key, ())), "forward": key in terminals and cid != VERIFY,
            "storage_aliases": [options.storage_id],
            "create_mode": options.create_mode if mode == "required" else "conditional",
            "binding": digest([settings.COS_ENDPOINT.rstrip("/"), binding.bucket]),
            "max_items": 100, "max_bytes": 524288,
        }


def capabilities(run) -> dict | None:
    """排除旧图、过期制品和不匹配的运行身份，初始化与两处发证共用。"""
    access = getattr(run, "file_access", None)
    if not access:
        return None
    if (
        access.get("protocol") != PROTOCOL or run.execution_backend != LOCAL_BACKEND
        or access.get("component_id") != run.component_id or access.get("release") != run.local_release
        or access.get("mode") not in {"shadow", "required"}
    ):
        raise ValueError("文件执行快照与已登记制品不一致")
    result = {k: access[k] for k in (
        "protocol", "mode", "operations", "storage_aliases", "max_items", "max_bytes", "forward", "binding",
    )}
    result["create_mode"] = access.get("create_mode", "conditional")
    return result


def file_token_options(run) -> dict:
    """文件权限不依赖账号与消息权限，续签仍固定本次尝试。"""
    caps = capabilities(run)
    if not caps or not caps["operations"]:
        return {}
    scopes = {"sdk:files:receipts"}
    if run.component_id in PRODUCERS:
        scopes.add("sdk:files:register")
    elif run.component_id == VERIFY:
        scopes.add("sdk:files:commit")
    else:
        return {}
    return {"file_attempt": run.attempt, "file_scopes": sorted(scopes)}
