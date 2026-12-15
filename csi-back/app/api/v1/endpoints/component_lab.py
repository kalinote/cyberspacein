"""基础组件独立运行、隔离调试和参数模板。"""

import json
from datetime import datetime
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.v1.endpoints.studio import audit
from app.core.config import settings
from app.db.mongodb import get_mongodb
from app.models.action.action import ActionConfigIOModel
from app.models.action.blueprint import ActionBlueprintModel
from app.models.action.node import ActionNodeModel
from app.schemas.constants import ActionFlowStatusEnum
from app.schemas.response import ApiResponseSchema as R
from app.service.action import ActionInstanceService
from app.service.action.log import ActionLogService
from app.utils.dict_helper import pack_dict, unpack_dict

router = APIRouter(prefix="/studio", tags=["组件工作台"])
PURE = "local:str_list_constructor"


class Launch(BaseModel):
    component: str = Field(min_length=1, max_length=150)
    node: str = ""
    mode: Literal["debug", "formal"] = "debug"
    timeout: int = Field(default=300, ge=1, le=86400)
    config: dict[str, Any] = Field(default_factory=dict)
    inputs: dict[str, Any] = Field(default_factory=dict)


class Template(Launch):
    name: str = Field(min_length=1, max_length=80)
    remove: bool = False


def validate_payload(data: Launch):
    """限制参数体积和键名，模板与重新运行使用同一约束。"""
    if len(data.model_dump_json().encode()) > 1024 * 1024:
        raise ValueError("输入和配置合计不能超过 1 MiB")
    if any(not k or "." in k or "$" in k for k in [*data.inputs, *data.config]):
        raise ValueError("请检查参数名称")


def preview(value):
    """限制独立运行历史中的可预览和下载内容大小。"""
    raw = json.dumps(value, default=str, ensure_ascii=False).encode()
    limit = min(settings.LAB_OUTPUT_BYTES, 4 * 1024 * 1024)
    if len(raw) <= limit:
        return value
    return {
        "已截断": True,
        "原始字节": len(raw),
        "预览": raw[:limit].decode(errors="ignore"),
    }


@router.get("/components")
async def components():
    """按组件展示可用的节点表单、运行实例和共享模板。"""
    db = get_mongodb()
    allowed = [s.strip() for s in settings.LAB_COMPONENT_IDS.split(",") if s.strip()]
    choices = [
        {
            "id": PURE,
            "node": "",
            "name": "字符串列表构造器 · 本地调试",
            "inputs": [
                {
                    "name": "field",
                    "type": "string",
                    "label": "输出字段",
                    "required": True,
                    "default": "items",
                }
            ],
            "ports": [],
            "mode": "debug",
        }
    ]
    handles = {
        h["_id"]: h
        async for h in db.action_nodes_handle_configs.find(
            {}, {"handle_name": 1, "type": 1}
        )
    }
    async for node in db.action_nodes.find(
        {
            "related_components": {"$in": allowed},
            "node_kind": "ordinary",
            "enabled": True,
            "is_deleted": False,
        }
    ):
        ports = []
        streaming = False
        for handle in node.get("handles", []):
            shared = handles.get(handle.get("handle_config_id") or handle["id"], {})
            if (
                shared.get("type") == "reference"
                or handle.get("data_type") == "reference"
            ):
                streaming = True
            if handle["type"] == "target":
                ports.append(
                    shared.get("handle_name")
                    or handle.get("handle_name")
                    or handle["id"]
                )
        if streaming:
            continue
        for component in node["related_components"]:
            if component not in allowed:
                continue
            choices.append(
                {
                    "id": component,
                    "node": node["_id"],
                    "name": node["name"],
                    "inputs": [
                        {
                            k: field.get(k)
                            for k in (
                                "name",
                                "type",
                                "label",
                                "required",
                                "options",
                                "description",
                            )
                        }
                        for field in node.get("inputs", [])
                    ],
                    "ports": ports,
                    "mode": "formal",
                }
            )
    history = (
        await db.lab_runs.find({}, {"config": 0, "inputs": 0, "output": 0})
        .sort("created", -1)
        .to_list(None)
    )
    ids = [item["_id"] for item in history if item["mode"] == "formal"]
    states = {
        a["_id"]: a["status"]
        async for a in db.action_instances.find({"_id": {"$in": ids}}, {"status": 1})
    }
    for item in history:
        if item["mode"] == "formal":
            item["status"] = states.get(item["_id"], "deleted")
    active = await db.component_runs.find(
        {"status": {"$in": ["running", "created", "dispatched"]}},
        {"component_id": 1, "action_id": 1, "status": 1},
    ).to_list(None)
    return R.success(
        {
            "choices": choices,
            "history": history,
            "active": active,
            "templates": await db.lab_templates.find().to_list(None),
            "days": settings.LAB_DEBUG_DAYS,
            "limit": min(settings.LAB_OUTPUT_BYTES, 4194304),
        }
    )


@router.post("/templates")
async def template(data: Template):
    """按组件和模板名称保存或移除运行参数。"""
    try:
        validate_payload(data)
    except ValueError as exc:
        return R.error(240409, str(exc))
    key = data.component + ":" + data.name
    store = get_mongodb().lab_templates
    if data.remove:
        await store.delete_one({"_id": key})
    else:
        await store.replace_one(
            {"_id": key}, data.model_dump(exclude={"remove"}), upsert=True
        )
    await audit("template", key, "删除参数模板" if data.remove else "保存参数模板")
    return R.success()


@router.post("/runs")
async def launch(data: Launch):
    """执行受限的本地纯计算或创建独立的临时单节点行动。

    Args:
        data: 已选择的组件、参数、值输入和运行模式。

    Returns:
        独立运行编号。拒绝使用未启用的组件、命令覆盖或外部队列。
    """
    try:
        validate_payload(data)
    except ValueError as exc:
        return R.error(240409, str(exc))
    db = get_mongodb()
    key = uuid4().hex
    record = {**data.model_dump(), "created": datetime.now()}
    if data.mode == "debug":
        if data.component != PURE:
            return R.error(240423, "该组件尚未声明隔离调试能力")
        # 与字符串列表构造器保持相同的纯值契约，不加载远程代码、凭证或存储驱动。
        field = data.config.get("field")
        if not isinstance(field, str) or not field or "." in field or "$" in field:
            return R.error(240409, "请填写有效的输出字段")
        value = data.config.get(field, data.inputs.get(field))
        if value is None:
            return R.error(240409, f"请提供字段 {field} 的值")
        record.update(
            status="completed",
            output=preview({field: value}),
            logs=["已验证输入", "纯值构造完成，未派发业务任务"],
        )
    else:
        if data.component not in [
            s.strip() for s in settings.LAB_COMPONENT_IDS.split(",")
        ]:
            return R.error(240423, "该组件未在系统配置中启用独立运行")
        node = await ActionNodeModel.find_one(
            {
                "_id": data.node,
                "is_deleted": False,
                "enabled": True,
                "node_kind": "ordinary",
                "related_components": data.component,
            }
        )
        if not node or node.execution.driver != "component":
            return R.error(240409, "未找到可用的组件节点定义")
        if any(h.data_type == "reference" for h in node.handles):
            return R.error(240423, "流式组件需要上下游队列，请使用行动蓝图运行")
        values = unpack_dict(node.default_configs) or {}
        if set(data.config) - {field.name for field in node.inputs}:
            return R.error(240409, "配置含未声明的字段")
        for field in node.inputs:
            value = data.config.get(field.name, values.get(field.name, field.default))
            if field.required and value in ("", None):
                return R.error(240409, f"缺少必填参数 {field.label}")
            values[field.name] = value
        inputs = {}
        for handle in node.handles:
            _, definition = await ActionInstanceService.resolve_node_handle_definition(
                node, handle.id
            )
            if getattr(definition, "type", None) == "reference":
                return R.error(240423, "引用端口需要使用行动蓝图")
            if handle.type == "target":
                name = (
                    getattr(definition, "handle_name", None)
                    or handle.handle_name
                    or handle.id
                )
                if name not in data.inputs and handle.id not in data.inputs:
                    return R.error(240409, f"缺少输入 {name}")
                inputs[handle.id] = ActionConfigIOModel(
                    type="value",
                    key=name,
                    value=data.inputs.get(name, data.inputs.get(handle.id)),
                )
        node = node.model_copy(deep=True)
        node.related_components = [data.component]
        node.component_timeouts = {data.component: data.timeout}
        node.default_configs = []
        blueprint = ActionBlueprintModel(
            id="lab-" + key,
            name="独立运行 · " + node.name,
            version="1",
            description="组件工作台",
            target="",
            implementation_period=data.timeout,
            graph={
                "nodes": [
                    {
                        "id": key,
                        "type": node.type,
                        "position": {"x": 0, "y": 0},
                        "data": {
                            "definition_id": node.id,
                            "version": node.version,
                            "node_definition_version": node.definition_version,
                            "form_data": pack_dict(values),
                        },
                    }
                ],
                "edges": [],
                "viewport": {"x": 0, "y": 0, "zoom": 1},
            },
        )
        ok, key = await ActionInstanceService.init(
            blueprint.id,
            _lab_blueprint=blueprint,
            _lab_definition=node,
            _lab_inputs=inputs,
            trigger_key="component-lab:" + key,
        )
        if not ok:
            return R.error(250004, key)
    await db.lab_runs.insert_one({"_id": key, **record})
    await audit(
        "component",
        key,
        "调试组件" if data.mode == "debug" else "执行组件",
        data.component,
    )
    if data.mode == "formal":
        # 保持工作台先写入运行记录和审计，再允许正式任务启动的顺序。
        requested = await db.action_instances.update_one(
            {
                "_id": key,
                "status": ActionFlowStatusEnum.READY,
                "reference_queue_lifecycle": "active",
                "is_deleted": False,
                "start_requested": False,
            },
            {"$set": {"start_requested": True, "updated_at": datetime.now()}},
        )
        if requested.modified_count != 1:
            return R.error(250004, "组件运行状态已变化，未提交启动请求")
    return R.success(key)


@router.get("/runs/{run_id}")
async def run_detail(run_id: str):
    """独立运行详情仅暴露自身输入、输出、状态和近期日志。"""
    db = get_mongodb()
    run = await db.lab_runs.find_one({"_id": run_id})
    if not run:
        return R.error(240409, "记录不存在或已过期")
    if run["mode"] == "formal":
        action = await db.action_instances.find_one({"_id": run_id}, {"status": 1})
        if not action:
            return R.error(240409, "该历史行动已删除")
        run.update(status=action["status"], logs=[])
        comp = await db.component_runs.find_one(
            {"action_id": run_id}, sort=[("created_at", -1)]
        )
        if comp:
            run.update(
                output=preview(comp.get("outputs")), error=comp.get("error_message")
            )
            try:
                logs = await ActionLogService.query(
                    comp["node_instance_id"],
                    cursor=None,
                    before_cursor=None,
                    limit=100,
                    levels=None,
                    sources=None,
                    component_run_id=comp["_id"],
                    keyword=None,
                )
                run["logs"] = [
                    f"{r.occurred_at} {r.level} {r.message[:1000]}" for r in logs.items
                ]
            except Exception:
                run["logs"] = ["日志服务暂不可用"]
    return R.success(run)


@router.post("/runs/{run_id}/stop")
async def stop(run_id: str):
    """只能按独立运行 ID 停止正式实例，普通行动从原入口控制。"""
    db = get_mongodb()
    if not await db.lab_runs.find_one({"_id": run_id, "mode": "formal"}):
        return R.error(240423, "只能停止独立运行的组件")
    ok, message = await ActionInstanceService.stop(run_id)
    if not ok:
        return R.error(240423, message)
    await audit("component", run_id, "停止独立组件")
    return R.success()
