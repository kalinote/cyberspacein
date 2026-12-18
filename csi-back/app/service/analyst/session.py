"""SessionService：nanobot_sessions 集合的分页查询。"""
from __future__ import annotations

from typing import Any

from app.db.mongodb import get_mongodb
from app.models.agent.nanobot import NanobotAgentModel, NanobotSessionModel
from app.schemas.agent.nanobot_session import NanobotSessionSchema
from app.service.analyst.access import can_read_material, session_filter
from app.schemas.constants import NanobotSessionStatusEnum


class SessionService:
    @classmethod
    async def list_page(
        cls,
        *,
        page: int,
        page_size: int,
        agent_id: str | None = None,
        workspace_id: str | None = None,
        status: NanobotSessionStatusEnum | None = None,
    ) -> tuple[list[NanobotSessionSchema], int]:
        query_filters: dict[str, Any] = session_filter()
        if agent_id:
            query_filters["agent_id"] = agent_id
        if workspace_id:
            query_filters["workspace_id"] = workspace_id
        if status is not None:
            query_filters["status"] = status.value

        base_query = NanobotSessionModel.find(query_filters)
        total = await base_query.count()
        skip = (page - 1) * page_size
        docs = (
            await base_query.sort("-created_at").skip(skip).limit(page_size).to_list()
        )

        agent_ids = list({d.agent_id for d in docs})
        name_by_agent: dict[str, str] = {}
        if agent_ids:
            agents = await NanobotAgentModel.find({"_id": {"$in": agent_ids}}).to_list()
            name_by_agent = {a.id: a.name for a in agents}

        items = [
            NanobotSessionSchema.from_doc(
                doc,
                agent_name=name_by_agent.get(doc.agent_id),
            )
            for doc in docs
        ]
        await cls._attach_run_status(items)
        return items, total

    @classmethod
    async def get_detail(cls, session_id: str) -> NanobotSessionSchema | None:
        """按会话 ID 查询详情（字段与列表项一致）。"""
        session_id = str(session_id or "").strip()
        if not session_id:
            return None
        doc = await NanobotSessionModel.find_one({"_id": session_id, **session_filter()})
        if doc is None or not await can_read_material(doc):
            return None
        agent = await NanobotAgentModel.find_one({"_id": doc.agent_id})
        agent_name = agent.name if agent is not None else None
        detail = NanobotSessionSchema.from_doc(
            doc,
            agent_name=agent_name,
            include_task_submissions=True,
        )
        await cls._attach_run_status([detail])
        return detail

    @staticmethod
    async def _attach_run_status(items: list[NanobotSessionSchema]) -> None:
        """批量读取活动运行状态，保持历史会话的兼容状态字段。"""
        by_run = {item.active_run_id: item for item in items if item.active_run_id}
        if not by_run:
            return
        async for run in get_mongodb().nanobot_runs.find(
            {"_id": {"$in": list(by_run)}, "active": True}, {"session_id": 1, "status": 1, "generation": 1}
        ):
            item = by_run[run["_id"]]
            if item.id == run["session_id"] and item.run_generation == run["generation"]:
                item.run_status = run["status"]
