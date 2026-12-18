"""在临时库中演练分析迁移、重复执行、冲突和回退。"""

import io
import json
import zipfile
from datetime import datetime
from hashlib import sha256

import pytest

from app.service.analyst.tools import use_skill
from app.service.nanobot.bootstrap.builtin_agent_prompts import effective_seed
from scripts.analysis_migration import approved_packages, execute_migration, inventory

OLD = """# 技能

以下技能可扩展你的能力。非 always 技能请调用 `use_skill` 工具（参数 skill_id，可选 path 加载子文件）。

{{ skills_summary }}
"""
SEED = {"workspace_id": "__nanobot__", "type": "agent", "name": "_skills_section",
        "content": OLD, "updated_at": datetime(2025, 1, 1)}


def skill_zip(child: str = "references/a.md") -> bytes:
    """构造带子文件的隔离技能包。"""
    contents = io.BytesIO()
    with zipfile.ZipFile(contents, "w") as archive:
        archive.writestr("sample/SKILL.md", "---\nname: sample\ndescription: 验收\n---\n仅用于测试")
        archive.writestr(f"sample/{child}", "示例子文件")
    return contents.getvalue()


def test_require_confirmed_safe_skill():
    """核准摘要、文件路径和压缩包内容都要独立校验。"""
    with pytest.raises(ValueError):
        approved_packages(skill_zip(), "0" * 64)
    invalid = skill_zip("../a.md")
    with pytest.raises(ValueError):
        approved_packages(invalid, sha256(invalid).hexdigest())


@pytest.mark.asyncio
async def test_migrate_twice_and_restore(database, runtime, monkeypatch):
    """保留自定义模板与绑定，技能在双重授权之前不可读取。"""
    docs = database.nanobot_memory_docs
    await docs.insert_many([{**SEED, "_id": "seed"}, {**SEED, "_id": "custom", "name": "identity", "content": "自定义 spawn"}])
    await database.nanobot_sessions.insert_one({"_id": "old", "agent_id": "agent", "last_consolidated_seq": 18})
    raw = skill_zip()
    packages = approved_packages(raw, sha256(raw).hexdigest())
    skill = packages[0]["_id"]
    initial = await execute_migration(database, "trial", packages=packages)
    assert initial["planned"] == 2 and not initial["failures"]
    assert initial["unowned"] == 1
    assert initial["inventory"]["M1"]["legacy_references"]["nanobot_memory_docs"] == 1
    assert "自定义" not in json.dumps(initial, ensure_ascii=False)
    assert "analysis_migration_backups" not in await database.list_collection_names()
    assert not await database.nanobot_skills.find_one({})
    assert (await docs.find_one({"_id": "seed"}))["content"] == OLD
    result = await execute_migration(database, "trial", "apply", packages)
    assert result["changed"] == 2 and result["conflicts"] == 0
    assert (await docs.find_one({"_id": "seed"}))["content"] == effective_seed("_skills_section", OLD) != OLD
    assert (await docs.find_one({"_id": "custom"}))["content"] == "自定义 spawn"
    backup = await database.analysis_migration_backups.find_one({"kind": "nanobot_sessions"})
    assert backup["before"]["last_consolidated_seq"] == 18
    template = await database.analysis_migration_backups.find_one({"kind": "agent_prompt_templates"})
    assert template["before"]["system_prompt"] == "仅用于隔离验收"
    assert "仅用于隔离验收" not in json.dumps(result, ensure_ascii=False)
    total = await database.analysis_migration_backups.count_documents({})
    replay = await execute_migration(database, "trial", "apply", packages)
    assert replay["changed"] == replay["conflicts"] == 0
    assert await database.analysis_migration_backups.count_documents({}) == total
    assert await database.nanobot_skill_files.count_documents({}) == 2
    monkeypatch.setattr(use_skill, "require_agent_id", lambda: "agent")
    tool = use_skill.UseSkillTool()
    assert "白名单" in await tool.execute(skill_id=skill)
    await database.nanobot_agents.update_one({"_id": "agent"}, {"$set": {"skills": [skill]}})
    assert "白名单" in await tool.execute(skill_id=skill)
    await database.nanobot_workspaces.update_one({"_id": "space"}, {"$set": {"enabled_skills": [skill]}})
    assert json.loads(await tool.execute(skill_id=skill, path="references/a.md"))["content"] == "示例子文件"
    restored = await execute_migration(database, "trial", "restore")
    assert restored["changed"] == 1 and restored["retained_skills"] == 1
    assert await docs.find_one({**SEED, "_id": "seed"})
    assert (await execute_migration(database, "trial", "restore"))["changed"] == 0
    await execute_migration(database, "next", "apply")
    await docs.update_one({"_id": "seed"}, {"$set": {"content": "人工修改"}})
    assert (await execute_migration(database, "next", "restore"))["conflicts"] == 1
    assert await docs.find_one({"_id": "seed", "content": "人工修改"})
    await database.nanobot_skill_files.update_one({"path": "SKILL.md"}, {"$set": {"content": "保留用户版本"}})
    assert (await execute_migration(database, "conflict", "apply", packages))["conflicts"] == 1
    assert await database.nanobot_skill_files.find_one({"content": "保留用户版本"})


@pytest.mark.asyncio
async def test_migration_preflight_blocks_legacy_and_duplicates(database):
    """旧运行、重复审批及待授予权限必须如实报告且不自动授权。"""
    execute = "operation:agent:agent:execute"
    approve = "operation:agent:approval:execute"
    active = {"enabled": True, "is_deleted": False}
    await database.auth_permission_codes.insert_one({"perm_key": execute, **active})
    await database.auth_groups.insert_one({"_id": "group", "permissions": [execute, approve], **active})
    await database.auth_users.insert_one({"_id": "person", "groups": ["group"], **active})
    await database.nanobot_runs.insert_one({"_id": "run", "active": True, "session_id": "session", "generation": 1})
    await database.nanobot_approvals.insert_many([{"_id": n, "run_id": "run", "status": "pending"} for n in range(2)])
    await database.nanobot_memory_docs.insert_one(SEED.copy())
    check = await inventory(database)
    assert check["M0"]["not_granted_to_executors"]["approval:execute"] == 1
    assert check["M0"]["missing_actor"] == check["M0"]["missing_safe_mode"] == 1
    assert check["M2"]["legacy_active"] == check["M2"]["duplicates"]["pending_per_run"] == 1
    assert len((await execute_migration(database, "blocked", "apply"))["failures"]) == 2
    assert "analysis_migration_backups" not in await database.list_collection_names()
    assert await database.nanobot_memory_docs.find_one(SEED)
    assert not await database.auth_permission_codes.find_one({"perm_key": approve})


async def test_restore_rejects_corruption_and_preflight_checks_orphans(database):
    """损坏的备份、已结束运行的待审记录都须人工处理，手动入口无须伪造来源编号。"""
    await database.nanobot_memory_docs.insert_one({**SEED, "_id": "seed"})
    await database.analysis_tasks.insert_one({"_id": "manual", "source": {"kind": "manual", "verified": True}})
    applied = await execute_migration(database, "checked", "apply")
    assert applied["changed"] == 1 and not applied["inventory"]["M3"]["unsourced"]
    await database.analysis_migration_backups.update_one(
        {"kind": "seed"}, {"$set": {"before.content": "损坏的备份"}}
    )
    assert (await execute_migration(database, "checked", "restore"))["conflicts"] == 1
    seed = await database.nanobot_memory_docs.find_one({"_id": "seed"})
    assert seed["content"] == effective_seed("_skills_section", OLD)
    await database.nanobot_runs.insert_one({"_id": "done", "active": False, "session_id": "one"})
    await database.nanobot_approvals.insert_one({"_id": "pending", "run_id": "done", "status": "pending"})
    blocked = await execute_migration(database, "next", "apply")
    assert blocked["inventory"]["M2"]["orphan_pending"] == 1 and blocked["failures"]
    assert not await database.analysis_migration_backups.find_one({"batch": "next"})
