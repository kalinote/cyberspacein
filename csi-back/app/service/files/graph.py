"""编译时只向经核验的共享运行环境、制品和安全投递链冻结文件能力。"""

from collections import defaultdict
import json
from pathlib import Path

from app.core.config import settings
from app.schemas.constants import COLLECTOR_COMPONENT_ID, LOCAL_BACKEND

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
TELEGRAM_OPS = {"candidates", "resolve", "upload", "register", "status", "receipts"}


def freeze_files(nodes, edges, revision, *, debug=False):
    """按受控版本清单和完整的出边验证决定是否允许内部句柄流转。

    Args:
        nodes: 当前有效节点，执行配置只由编译器构造。
        edges: 已校验无环的实际投递边。
        revision: 持久化的蓝图版本。
        debug: 调试节点不领取在线文件权限。
    """
    configs, ids, media_nodes = {}, {}, []
    for node in nodes:
        config = node.execution.config.get("component") or {}
        components = config.get("component_ids") or []
        # 保存蓝图时没有发布目录。正式执行才读取制品并冻结文件权限。
        if (COLLECTOR_COMPONENT_ID in components and config.get("collector_catalog")
                and node.instance_config.get("telegram_mode") == "media_backfill"):
            media_nodes.append(node)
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
    if not (configs or media_nodes) or debug:
        return
    try:
        binding = policy()
    except ValueError:
        if media_nodes or FileSettings().sdk_mode == "required":
            raise
        return
    options = binding.config
    mode = options.sdk_mode
    selected = {value.strip() for value in options.sdk_revisions.split(",") if value.strip()}
    # 常规蓝图执行没有修订号。只有全量非阻塞登记允许它们领取同样经过制品核验的能力。
    if mode == "off" or not ((revision and revision in selected) or (mode == "shadow" and "*" in selected)):
        if media_nodes:
            raise ValueError("当前行动尚未启用 SDK 文件登记")
        return
    try:
        check = json.loads(Path(options.sdk_release_file).read_text(encoding="utf-8"))
        if (
            check["protocol"] != PROTOCOL or not isinstance(check["components"], dict) or not check["environment"]
            or check["binding"] != digest([settings.COS_ENDPOINT.rstrip("/"), binding.bucket])
        ):
            raise ValueError
    except (OSError, ValueError, TypeError, KeyError):
        if media_nodes or mode == "required":
            raise ValueError("文件协议缺少当前运行环境的制品验收清单") from None
        return
    for node in media_nodes:
        freeze_media(node, check, binding)
    if not configs:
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


def freeze_media(node, check, binding):
    """只对专用节点冻结单站点、私有桶和无队列文件权限。

    Args:
        node: 编译器完成账号、参数和拓扑校验后的节点。
        check: 已在运行镜像中通过验收的制品清单。
        binding: 当前部署的文件策略。
    """
    from app.service.action.telegram import TELEGRAM_NODE_ID
    from app.service.component.catalog import validate_site_release

    options = binding.config
    config = node.execution.config["component"]
    catalog = config.get("collector_catalog") or {}
    site = catalog.get("telegram")
    validate_site_release("telegram", site)
    cfg = node.instance_config
    if (
        node.definition_id != TELEGRAM_NODE_ID or config["component_ids"] != [COLLECTOR_COMPONENT_ID]
        or config["execution_backends"].get(COLLECTOR_COMPONENT_ID) != LOCAL_BACKEND or set(catalog) != {"telegram"}
        or cfg.get("account_target") != "telegram" or cfg.get("account_operation") != "use_credentials"
        or not cfg.get("media_enabled") or cfg.get("platforms") != ["telegram"]
        or site["environment"] != check["environment"] or site["sha256"] != check.get("telegram_media")
        or not options.catalog_read or not options.upload_bucket
        or not options.telegram_media and not cfg["media_dry_run"]
        or cfg["media_file_mb"] * 1048576 > options.max_upload_bytes
    ):
        raise ValueError("补采站点、SDK、私有存储或文件预算未通过验收")
    config["files"] = {
        "protocol": PROTOCOL, "mode": "required", "producer": "telegram", "node_id": node.id,
        "operations": ["candidates", "receipts"] if cfg["media_dry_run"] else sorted(TELEGRAM_OPS),
        "component_id": COLLECTOR_COMPONENT_ID, "release": {k: v for k, v in site.items() if k != "capabilities"},
        "forward": False, "storage_aliases": [options.storage_id], "create_mode": options.create_mode,
        "binding": check["binding"], "private_binding": digest([check["binding"], options.upload_bucket]),
        "config_digest": digest({k: v for k, v in cfg.items() if not k.startswith("_")}),
        "max_items": 1, "max_bytes": 8192,
    }


def capabilities(run) -> dict | None:
    """排除旧图、过期制品和不匹配的运行身份，初始化与两处发证共用。"""
    access = getattr(run, "file_access", None)
    if not access:
        return None
    media = access.get("producer") == "telegram"
    release = run.local_release
    if media:
        release = run.collector_releases.get("telegram")
        if (run.component_id != COLLECTOR_COMPONENT_ID or not release or set(run.collector_releases) != {"telegram"}
                or release.get("component_id") != "collector_telegram" or run.collector_reference_output
                or set(access["operations"]) not in (TELEGRAM_OPS, {"candidates", "receipts"})):
            raise ValueError("媒体能力与专用采集器不匹配")
    if (
        access.get("protocol") != PROTOCOL or run.execution_backend != LOCAL_BACKEND
        or access.get("component_id") != run.component_id or not release or access.get("release") != release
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
    if "candidates" in caps["operations"] and run.file_access.get("producer") == "telegram":
        scopes.add("sdk:files:telegram")
        if "register" in caps["operations"]:
            scopes.add("sdk:files:register")
    elif run.component_id in PRODUCERS:
        scopes.add("sdk:files:register")
    elif run.component_id == VERIFY:
        scopes.add("sdk:files:commit")
    else:
        return {}
    return {"file_attempt": run.attempt, "file_scopes": sorted(scopes)}
