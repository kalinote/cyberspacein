"""分析请求的可见范围和 Worker 的实时执行授权。"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.exceptions import ForbiddenException, NotFoundException
from app.core.safe_mode import safe_mode
from app.db.mongodb import get_mongodb
from app.dependencies.auth import get_current_auth_context
from app.models.auth.user import UserModel
from app.service.analyst import context
from app.service.auth.service import get_user_permissions

EXECUTE = "operation:agent:agent:execute"
AUTO = "operation:agent:auto-approval:execute"
READ = "operation:agent:session:read"
EXTERNAL = "operation:agent:external:execute"
CONTENT_TYPES = ("article", "forum", "post")


@dataclass(frozen=True)
class AnalysisScope:
    """单次请求内可用的资源范围，后台执行时按需重新获取。"""

    user_id: str
    permissions: frozenset[str]
    workspaces: tuple[str, ...] = ()
    shared: tuple[str, ...] = ()

    def allows(self, *permissions: str) -> bool:
        """系统账号之外的调用方须拥有所有指定权限。"""
        return "*" in self.permissions or self.permissions.issuperset(permissions)

    @classmethod
    async def load(cls, user: UserModel) -> AnalysisScope:
        """区分显式成员共享区和只允许访问本人会话的兼容工作区。"""
        permissions = frozenset(await get_user_permissions(user))
        if "*" in permissions:
            return cls(user.id, permissions)
        spaces = []
        shared = []
        async for item in get_mongodb().nanobot_workspaces.find(
            {"member_user_ids": {"$in": [None, user.id]}}, {"member_user_ids": 1}
        ):
            spaces.append(item["_id"])
            if item.get("member_user_ids") is not None:
                shared.append(item["_id"])
        return cls(user.id, permissions, tuple(spaces), tuple(shared))


scope: ContextVar[AnalysisScope | None] = ContextVar("analysis_scope", default=None)


async def bind_analysis_scope(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(HTTPBearer(auto_error=False)),
):
    """复用路由认证，公共 Studio 请求没有凭据时不返回任何分析记录。"""
    auth = getattr(request.state, "auth_context", None)
    if not auth and credentials:
        auth = await get_current_auth_context(request, credentials)
    actor = await AnalysisScope.load(auth.user) if auth else AnalysisScope("", frozenset())
    token = scope.set(actor)
    try:
        yield
    finally:
        scope.reset(token)


def workspace_filter(field: str = "_id", query: dict | None = None) -> dict:
    """与原查询取交集，避免按工作区筛选覆盖授权条件。"""
    actor = scope.get()
    if not actor or actor.allows("*"):
        return query or {}
    return {"$and": [query or {}, {field: {"$in": list(actor.workspaces)}}]}


def session_filter(*, require_read: bool = False, actor: AnalysisScope | None = None) -> dict:
    """统一约束会话查询、总数、事件、附件和目标关联。"""
    actor = actor or scope.get()
    if actor is None:
        return {}
    if require_read and not actor.allows(READ):
        return {"$expr": {"$eq": [1, 0]}}
    query = {"safe_mode": True} if safe_mode.get() else {}
    if not actor.allows("*"):
        query["$and"] = [
            {"workspace_id": {"$in": list(actor.workspaces)}},
            {"$or": [
                {"owner_user_id": actor.user_id},
                {"workspace_id": {"$in": list(actor.shared)}, "owner_user_id": {"$nin": [None, ""]}},
            ]},
            {"$expr": {"$setIsSubset": [
                {"$ifNull": ["$required_permissions", []]}, list(actor.permissions)
            ]}},
        ]
    return query


def check_members(members: list[str] | None, *, updating: bool = False) -> None:
    """成员授权只能由专门的管理权限配置，空数组表示关闭普通用户访问。"""
    actor = scope.get()
    if (members is not None or updating) and actor and not actor.allows("operation:agent:workspace-members:update"):
        raise ForbiddenException("没有管理工作区成员的权限")
    if members is not None and any(not uid or uid != uid.strip() for uid in members):
        raise ForbiddenException("工作区成员编号无效")


async def live_actor(user_id: str | None) -> AnalysisScope:
    """检查后台运行发起人或订阅人当前是否仍然有效。"""
    if not user_id:
        raise ForbiddenException("缺少分析操作人")
    user = await UserModel.find_one({"_id": user_id, "is_deleted": False})
    if not user or not user.enabled:
        raise ForbiddenException("分析操作人已停用或不存在")
    expires = user.expired_at
    if expires and (
        expires if expires.tzinfo else expires.replace(tzinfo=timezone.utc)
    ) <= datetime.now(timezone.utc):
        raise ForbiddenException("分析操作人已到期")
    return await AnalysisScope.load(user)


MATERIAL_FIELDS = {"source_report_ids": 1, "transfer_report_id": 1, "task_submissions.report_id": 1}


def material_report_ids(session) -> set[str]:
    """汇总本会话生成、转写及作为上下文复用的报告编号，不复制引用正文。"""
    if not isinstance(session, dict):
        session = {key: getattr(session, key, None)
                   for key in ("source_report_ids", "transfer_report_id", "task_submissions")}
    refs = set(session.get("source_report_ids") or [])
    if session.get("transfer_report_id"):
        refs.add(session["transfer_report_id"])
    refs.update(item["report_id"] for item in session.get("task_submissions") or []
                if isinstance(item, dict) and item.get("report_id"))
    return refs


async def can_read_material(session, actor: AnalysisScope | None = None) -> bool:
    """复核可能出现在消息、模型上下文和旧提交里的报告，防止绕过详情读取。

    Args:
        session: 会话模型或包含 MATERIAL_FIELDS 的存储投影。
        actor: 请求查看者，后台执行时显式传入经实时验证的发起人。

    Returns:
        任一报告不可见时限制整段材料，仍可在报告入口查看受影响的结论编号。
    """
    actor = actor or scope.get()
    if not actor:
        return True
    from app.service.analyst.reports import inspect_report

    for report_id in material_report_ids(session):
        try:
            report = await inspect_report(report_id, actor=actor)
        except (ForbiddenException, NotFoundException):
            return False
        if report.get("restricted"):
            return False
    return True


async def authorize_run(user_id: str, session_id: str, workspace_id: str) -> AnalysisScope:
    """领取、恢复和调用工具前重新检查身份、工作区、会话及历史来源权限。"""
    actor = await live_actor(user_id)
    session = await get_mongodb().nanobot_sessions.find_one(
        {"_id": session_id, "workspace_id": workspace_id, **session_filter(actor=actor)}, MATERIAL_FIELDS
    )
    if not actor.allows(EXECUTE) or not session or not await can_read_material(session, actor):
        raise ForbiddenException("无权继续当前分析")
    return actor


def tool_permissions(actor: AnalysisScope, name: str, params: dict) -> set[str]:
    """按操作鉴权并求搜索类型交集。

    Args:
        actor: 经实时验证的任务发起人。
        name: 服务端注册的工具名。
        params: 已校验的参数，混合搜索会被收窄。

    Returns:
        查看本次调用内容所必需的来源读取权限。
    """
    reads = set()
    writes = set()
    if name == "search_entities":
        requested = params.get("entity_type") or CONTENT_TYPES
        allowed = [t for t in CONTENT_TYPES if t in requested and actor.allows(f"operation:content:{t}:read")]
        if not allowed:
            raise ForbiddenException("没有可检索的实体类型")
        params["entity_type"] = allowed
        reads.update(f"operation:content:{t}:read" for t in allowed)
    elif name in {"get_entity", "modify_entity"}:
        entity = params.get("entity_type")
        if entity not in CONTENT_TYPES:
            raise ForbiddenException("不支持该实体类型")
        reads.add(f"operation:content:{entity}:read")
        if name == "modify_entity":
            for change in params.get("modifications", []):
                writes.add(f"operation:content:{entity}:update" if change.get("field") == "safe_raw_content"
                           else "operation:agent:entity-fields:update")
    elif name.startswith("wiki_"):
        reads.add("operation:target:wiki:read")
        if name in {"wiki_create", "wiki_edit"}:
            create = name == "wiki_create" or params.get("operation") == "add_section"
            writes.add("operation:target:wiki:create" if create else "operation:target:wiki:update")
    elif name.startswith("evidence_"):
        reads.add("operation:evidence:chain:read")
        action = {"evidence_create": "create", "evidence_save": "update", "evidence_delete": "delete"}.get(name)
        if action:
            writes.add(f"operation:evidence:chain:{action}")
    elif name in {"web_fetch", "web_search"} or name.startswith("mcp_"):
        writes.add(EXTERNAL)
    # 读取的数据同时约束历史会话的可见范围。
    if not actor.allows(*reads, *writes):
        raise ForbiddenException("没有执行该分析操作的权限")
    return reads


def can_offer_tool(actor: AnalysisScope, name: str) -> bool:
    """装配时只暴露至少有一类获准参数的工具，运行时仍需复验具体参数。"""
    if name in {"get_entity", "modify_entity"}:
        return any(
            actor.allows(f"operation:content:{kind}:read") and (
                name == "get_entity" or actor.allows("operation:agent:entity-fields:update")
                or (kind != "post" and actor.allows(f"operation:content:{kind}:update"))
            ) for kind in CONTENT_TYPES
        )
    if name == "wiki_edit" and actor.allows("operation:target:wiki:read", "operation:target:wiki:create"):
        return True
    try:
        tool_permissions(actor, name, {})
        return True
    except ForbiddenException:
        return False


async def remember_sources(permissions: set[str]) -> None:
    """在向模型或订阅者暴露结果前记录所需权限，失租时拒绝继续。"""
    session_id = context.get_current_session_id()
    lease = context.get_current_run_lease_token()
    if not permissions or not session_id or not lease:
        return
    result = await get_mongodb().nanobot_sessions.update_one(
        {"_id": session_id, "active_run_id": context.get_current_run_id(), "active_run_lease_token": lease},
        {"$addToSet": {"required_permissions": {"$each": sorted(permissions)}}},
    )
    if not result.matched_count:
        raise ForbiddenException("执行租约已失效")


async def authorize_tool(workspace_id: str, name: str, params: dict) -> AnalysisScope:
    """取当前身份、Agent、工作区和外部能力声明的交集。"""
    actor = await authorize_run(
        context.get_current_initiator_user_id(), context.get_current_session_id(), workspace_id
    )
    reads = tool_permissions(actor, name, params)
    db = get_mongodb()
    agent = await db.nanobot_agents.find_one(
        {"_id": context.get_current_agent_id(), "workspace_id": workspace_id}, {"tools": 1, "mcp_servers": 1}
    )
    space = await db.nanobot_workspaces.find_one(
        {"_id": workspace_id}, {"enabled_tools": 1, "enabled_mcp_servers": 1}
    )
    if not agent or not space:
        raise ForbiddenException("分析配置已失效")
    if name.startswith("mcp_"):
        allowed = False
        for server in agent.get("mcp_servers", []):
            config = space.get("enabled_mcp_servers", {}).get(server, {})
            enabled = config.get("enabled_tools", ["*"])
            prefix = f"mcp_{server}_"
            if (name.startswith(prefix) and name in config.get("read_only_tools", [])
                    and {"*", name, name.removeprefix(prefix)}.intersection(enabled)):
                allowed = True
                break
    else:
        allowed = name in {"submit_task_result", "read_artifact"} or (
            name in agent.get("tools", []) and name in space.get("enabled_tools", [])
        )
    if not allowed:
        raise ForbiddenException("该工具未获本次分析授权")
    await remember_sources(reads)
    return actor
