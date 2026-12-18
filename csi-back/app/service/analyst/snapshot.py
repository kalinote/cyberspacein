"""运行配置受控副本。公开索引只含引用、模型标识和版本摘要。"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime

from app.db.mongodb import get_mongodb
from app.service.analyst.execution import AnalysisExecutionError
from app.models.agent.nanobot import NanobotAgentModel
from app.service.analyst.skill_frontmatter import strip_frontmatter
from app.service.analyst.skill_service import SkillService

_SENSITIVE = re.compile(
    r"(?:api[_-]?key|credential|password|secret|authorization|headers?|^token$|access[_-]?token|cookie)", re.I
)


def digest(value) -> str:
    """使用无歧义的序列化顺序比较不可变输入。"""
    serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(serialized.encode()).hexdigest()


def check_parameters(value) -> None:
    """只允许可归档的生成参数，凭据须通过模型配置引用。"""
    if isinstance(value, dict):
        for key, child in value.items():
            if _SENSITIVE.search(key) or key.startswith("$") or "." in key:
                raise ValueError("生成参数包含凭据或不支持的字段，请改用模型配置")
            check_parameters(child)
    elif isinstance(value, list):
        for child in value:
            check_parameters(child)


async def restore_inputs(run, agent, workspace) -> tuple:
    """从当前 Run 指向的副本恢复，并检查配置撤销及受控内容完整性。

    Args:
        run: 当前租约下的运行。
        agent: 当前 Agent 白名单。
        workspace: 当前工作区配置。

    Returns:
        冻结的 Agent 和执行输入，首次执行时返回空输入。
    """
    if not run or run.protocol_version != 2:
        return agent, None
    body = None
    if run.snapshot:
        record = await get_mongodb().analysis_run_snapshots.find_one({
            "_id": run.snapshot.get("ref"), "run_id": run.id, "workspace_id": run.workspace_id,
        })
        if not record or digest(record["content"]) != run.snapshot["sha256"]:
            raise AnalysisExecutionError("运行快照缺失或已损坏，请显式重新分析")
        body = record["content"]
        frozen = NanobotAgentModel.model_validate(body["agent"])
        if frozen.id != agent.id or not set(frozen.skills).issubset(agent.skills):
            raise AnalysisExecutionError("运行使用的技能已撤销")
        if not set(frozen.tools).issubset(set(agent.tools).intersection(workspace.enabled_tools)):
            raise AnalysisExecutionError("运行使用的工具已撤销")
        for name, signature in body["mcp"].items():
            if name not in agent.mcp_servers or digest(workspace.enabled_mcp_servers.get(name)) != signature:
                raise AnalysisExecutionError("外部工具配置发生变化，请显式重新分析")
        agent = frozen
    if (agent.model_config_id not in workspace.model_config_ids
            or agent.prompt_template_id not in workspace.prompt_template_ids
            or not set(agent.skills).issubset(workspace.enabled_skills)):
        raise AnalysisExecutionError("工作区已撤销模型、提示词或技能")
    check_parameters(agent.llm_config)
    return agent, body


async def freeze_inputs(*, run, agent, workspace, model, template, bot, internal: dict,
                        summary: str, mcp: dict, previous: dict | None) -> dict:
    """在发送首条模型请求前保存受控副本，恢复只使用已提交版本。

    Args:
        run: 执行中的 Run。
        agent: 经授权的 Agent。
        workspace: 工作区白名单。
        model: 模型配置，仅保留标识和接入地址摘要。
        template: 首次使用的模板。
        bot: 装配好的引擎。
        internal: 内部提示词正文。
        summary: 技能目录。
        mcp: 本轮只读服务。
        previous: 已校验的旧快照。

    Returns:
        可注入技能读取工具的文件集。
    """
    db = get_mongodb()
    tools = digest(bot.loop.tools.get_definitions())
    if previous:
        if previous["tools"] != tools or previous["system"] != digest(bot.loop.context.build_system_prompt()):
            raise AnalysisExecutionError("引擎工具或提示词版本发生变化，请显式重新分析")
        return previous["files"]
    files = {}
    for skill_id in agent.skills:
        skill = await SkillService.get_by_id(skill_id)
        if not skill:
            raise AnalysisExecutionError("运行引用的技能不存在")
        if "." in skill_id or skill_id.startswith("$"):
            raise AnalysisExecutionError("技能编号无效")
        entries = []
        for file in await SkillService.list_files(skill_id):
            content = strip_frontmatter(file.content) if file.path.lower() == "skill.md" else file.content
            entries.append({"path": file.path, "content": content})
        files[skill_id] = {"name": skill.name, "entries": sorted(entries, key=lambda item: item["path"])}
    session = await db.nanobot_sessions.find_one(
        {"_id": run.session_id, "active_run_id": run.id, "active_run_lease_token": run.lease_token},
        {"last_consolidated_seq": 1, "metadata._last_summary": 1},
    )
    if session is None:
        raise AnalysisExecutionError("运行已失去会话租约")
    config = agent.model_dump(mode="json", by_alias=True, exclude={"description", "created_at", "updated_at"})
    config["tools"] = [name for name in agent.tools if name in workspace.enabled_tools]
    config["mcp_servers"] = list(mcp)
    payload = {
        "agent": config, "model": model.model, "endpoint_hash": digest(model.base_url),
        "template": {"id": template.id, "system_prompt": template.system_prompt, "user_prompt": template.user_prompt},
        "builtin": bot.loop.context.builtin_prompt_sections, "internal": internal,
        "always": bot.loop.context.always_skills_content, "summary": summary, "files": files,
        "mcp": {k: digest(workspace.enabled_mcp_servers[k]) for k in mcp},
        "tools": tools, "system": digest(bot.loop.context.build_system_prompt()),
        "generation": vars(bot.loop.runner.provider.generation),
        "memory": session, "input": digest(run.user_prompt),
    }
    serialized = json.dumps(payload, ensure_ascii=False, default=str)
    if len(serialized.encode()) > 12 * 1024 * 1024:
        raise AnalysisExecutionError("运行配置快照超过容量上限，请缩小技能范围")
    if model.api_key and len(model.api_key) >= 8 and model.api_key in serialized:
        raise AnalysisExecutionError("运行配置不得包含模型凭据")
    fingerprint = digest(payload)
    ref = f"{run.id}:{fingerprint}"
    index = {
        "version": 1, "ref": ref, "sha256": fingerprint, "model": model.model,
        "model_config_id": model.id, "provider": agent.llm_provider.value, "template_id": template.id,
        "agent_hash": digest(config), "prompt_hash": payload["system"], "skills_hash": digest(files),
        "tools_hash": tools, "memory_hash": digest(session), "input_hash": payload["input"],
        "source_hash": digest(getattr(run, "source", {})), "external_model_reproducible": False,
    }
    now = datetime.now()
    await db.analysis_run_snapshots.update_one({"_id": ref}, {"$setOnInsert": {
        "run_id": run.id, "workspace_id": agent.workspace_id, "content": payload, "created_at": now,
    }}, upsert=True)
    updated = await db.nanobot_runs.update_one(
        {"_id": run.id, "active": True, "status": "running", "lease_token": run.lease_token,
         "lease_expires_at": {"$gt": now}, "desired_state": "running", "snapshot": {"$in": [None, {}]}},
        {"$set": {"snapshot": index, "checkpoint.snapshot_ref": ref}},
    )
    if not updated.matched_count:
        raise AnalysisExecutionError("保存快照失败，执行租约或版本已变更")
    run.snapshot = index
    run.checkpoint["snapshot_ref"] = ref
    return files
