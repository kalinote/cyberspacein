"""正式调查的任务索引和不可变报告版本。"""

from datetime import datetime
from typing import Any

from beanie import Document
from pydantic import Field
from pymongo import ASCENDING, DESCENDING, IndexModel


class AnalysisTask(Document):
    """一个任务可由多次独立投递产生多个会话。"""

    id: str = Field(alias="_id")
    title: str
    workspace_id: str
    owner_user_id: str
    agent_id: str
    goal: str
    scope: str
    expected: str
    source: dict[str, Any]
    safe_mode: bool
    required_permissions: list[str]
    created_at: datetime
    updated_at: datetime

    class Settings:
        name = "analysis_tasks"
        indexes = [
            IndexModel([("workspace_id", ASCENDING), ("updated_at", DESCENDING)]),
            IndexModel([("owner_user_id", ASCENDING), ("updated_at", DESCENDING)]),
            IndexModel([("source.kind", ASCENDING), ("source.id", ASCENDING), ("updated_at", DESCENDING)]),
        ]


class AnalysisReport(Document):
    """正文随版本固定，状态、审核历史和复核提示独立更新。"""

    id: str = Field(alias="_id")
    task_id: str
    revision: int
    workspace_id: str
    owner_user_id: str
    run_id: str
    session_id: str
    payload: dict[str, Any]
    status: str
    created_at: datetime

    class Settings:
        name = "analysis_reports"
        indexes = [
            IndexModel([("task_id", ASCENDING), ("revision", DESCENDING)], unique=True),
            IndexModel([("run_id", ASCENDING), ("submission_id", ASCENDING)], unique=True),
            IndexModel([("source_keys", ASCENDING), ("status", ASCENDING)]),
            IndexModel([("workspace_id", ASCENDING), ("status", ASCENDING), ("published_at", DESCENDING)]),
            IndexModel([("status", ASCENDING), ("next_check_at", ASCENDING)]),
            IndexModel([("notification_pending", ASCENDING), ("updated_at", ASCENDING)]),
        ]


class AnalysisArtifact(Document):
    """受控附件的保留索引。过期由维护任务复查，不以 TTL 自动删除元数据。"""

    id: str = Field(alias="_id")
    session_id: str
    run_id: str
    workspace_id: str
    owner_user_id: str
    required_permissions: list[str]
    state: str
    key: str
    sha256: str
    expires_at: datetime
    retained_by: list[str] = Field(default_factory=list)

    class Settings:
        name = "analysis_artifacts"
        indexes = [
            IndexModel([("state", ASCENDING), ("expires_at", ASCENDING)]),
            IndexModel([("run_id", ASCENDING), ("owner_user_id", ASCENDING)]),
            IndexModel([("retained_by", ASCENDING)]),
        ]
