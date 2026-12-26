"""为统一媒体处理生成可复核的节点和蓝图变更，仅返回差异，不操作运行快照和计划。"""

from copy import deepcopy
from uuid import NAMESPACE_URL, uuid5

from app.service.files.graph import HTML, MEDIA, VERIFY


REMOVED = {"media_localization", "base_url_field", "download_size_limit", "media_localization_timeout_seconds"}
OPTIONS = (
    ("process_html", "处理正文媒体", "归档 safe_raw_content 中的图片、视频、音频和下载链接，保留原始正文。"),
    ("process_cover", "处理独立封面", "归档文章和贴文的 cover_image，下载失败时保留原地址。"),
    ("process_attachments", "处理附件清单", "归档贴文和论坛的媒体清单，优先使用 media_resources，兼容 files_urls。"),
    ("base_url_field", "来源页地址字段", "用于补全相对地址并提供默认 Referer，通常为 url。"),
)


def plan_changes(definitions, blueprints):
    """只调整使用两种标准组件的定义和直接相连的旧流程，可重复执行。

    Args:
        definitions: 按数据库主键索引的可用行动节点定义。
        blueprints: 可编辑的未删除蓝图和模板，保留表单与实例两种旧格式。

    Returns:
        按集合与主键索引的字段级更新。未知分支、参数绑定或不完整的链路会中止整批计划。
    """
    selected = {}
    for cid in (HTML, MEDIA):
        matches = [d for d in definitions.values() if d.get("related_components") == [cid]
                   and d.get("enabled", True) and d.get("is_latest", True) and not d.get("is_deleted")]
        if len(matches) != 1:
            raise ValueError("需要唯一启用的 HTML 分析和媒体处理定义")
        selected[cid] = matches[0]
    html, media = selected[HTML], selected[MEDIA]
    handles = {h.get("handle_name"): h["id"] for h in media["handles"]}
    incoming, outgoing = handles["data_in"], handles["data_out"]
    html_inputs = [i for i in html["inputs"] if i["name"] not in REMOVED]
    media_inputs = list(media["inputs"])
    enabled = {i["name"] for i in media_inputs}
    extra = []
    for name, label, help_text in OPTIONS:
        if name in enabled:
            continue
        boolean = name != "base_url_field"
        extra.append({
            "id": uuid5(NAMESPACE_URL, f"csi/{media['_id']}/{name}").hex,
            "name": name, "type": "boolean" if boolean else "string", "position": "center",
            "label": label, "description": help_text, "required": False, "default": True if boolean else "url",
            "options": None, "custom_style": [], "custom_props": [],
        })
    fields = extra + media_inputs
    changes = {"action_nodes": {}, "action_blueprints": {}}
    for definition, inputs, description in (
        (html, html_inputs, "分析指定正文，提取 clean_content 并净化生成 safe_raw_content。需要归档文件时请在下游连接媒体资源处理器。"),
        (media, fields, "统一归档净化正文中的媒体、独立封面和附件。相同资源共用下载和存储，成功后按位置替换链接，经 SDK 登记文件。"),
    ):
        if inputs != definition["inputs"] or description != definition.get("description"):
            changes["action_nodes"][definition["_id"]] = {"description": description, "inputs": inputs}

    for bp in blueprints:
        if bp.get("is_deleted"):
            continue
        graph = deepcopy(bp["graph"])
        nodes = {node["id"]: node for node in graph["nodes"]}
        for source in nodes.values():
            data = source["data"]
            if data["definition_id"] != html["_id"]:
                continue
            config = {item["key"]: item.get("value") for item in data["form_data"]}
            config.update(data.get("instance_config") or {})
            if not REMOVED.intersection(config):
                continue
            if any(name in str(bp.get("template") or {}) for name in REMOVED):
                raise ValueError(f"{bp['name']} 存在旧媒体参数绑定，需先核对")
            data["form_data"] = [item for item in data["form_data"] if item["key"] not in REMOVED]
            for name in REMOVED:
                data.get("instance_config", {}).pop(name, None)
            flag = config.get("media_localization", False)
            safe = config.get("safe_raw_content", False)
            if not isinstance(flag, bool) or not isinstance(safe, bool):
                raise ValueError(f"{bp['name']} 的旧媒体开关类型不明")
            if not flag or not safe:
                continue
            links = [edge for edge in graph["edges"] if edge["source"] == source["id"]]
            if len(links) != 1 or links[0]["sourceHandle"] != outgoing or links[0]["targetHandle"] != incoming:
                raise ValueError(f"{bp['name']} 的 HTML 下游不是单一标准队列")
            link = links[0]
            target = nodes[link["target"]]
            if target["data"]["definition_id"] == media["_id"]:
                continue
            if definitions[target["data"]["definition_id"]].get("related_components") != [VERIFY]:
                raise ValueError(f"{bp['name']} 的目标需要单独核对")
            nid = "node-" + uuid5(NAMESPACE_URL, f"csi/{bp['_id']}/{source['id']}/media").hex
            if nid in nodes:
                raise ValueError("新媒体节点标识冲突")
            params = {f["name"]: f["default"] for f in fields if f["name"] not in {"download_headers", "proxy_url"}}
            params.update(
                process_html=True, process_cover=True, process_attachments=True,
                base_url_field=config.get("base_url_field") or "url",
                download_size_limit=config.get("download_size_limit") or "50M",
                media_timeout_seconds=config.get("media_localization_timeout_seconds") or 600,
                max_resources=200, read_timeout_seconds=30,
            )
            x, y = source["position"]["x"], source["position"]["y"]
            shift = max(0, x + 960 - target["position"]["x"])
            for node in nodes.values():
                if node["position"]["x"] > x:
                    node["position"]["x"] += shift
            graph["nodes"].append({
                "id": nid, "type": media["type"], "position": {"x": x + 480, "y": y},
                "data": {"definition_id": media["_id"], "version": media["version"],
                         "node_definition_version": media.get("definition_version", 1),
                         "form_data": [{"key": key, "value": value} for key, value in params.items()],
                         "instance_config": params, "interface_port_id": None, "boundary_binding": None},
            })
            # 保留已有上下游节点标识，模板的参数路径和计划引用不发生变化。
            graph["edges"].remove(link)
            for start, end in ((source["id"], nid), (nid, target["id"])):
                graph["edges"].append({
                    "id": f"vueflow__edge-{start}{outgoing}-{end}{incoming}",
                    "source": start, "sourceHandle": outgoing, "source_port_id": outgoing,
                    "target": end, "targetHandle": incoming, "target_port_id": incoming,
                })
        if graph != bp["graph"]:
            changes["action_blueprints"][bp["_id"]] = {"graph": graph}
    return changes
