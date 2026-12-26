"""文件库用户和运维请求，客户端不能指定存储路径或数据库查询表达式。"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

FileID = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Purpose = Literal["thumbnail", "preview", "download"]
Owner = Literal["article", "forum", "post", "message", "platform", "wiki", "manual"]


class FileRequest(BaseModel):
    """拒绝协议之外的参数。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class FileQuery(FileRequest):
    """文件和引用共享的受限筛选，时间采用左闭右开区间。"""

    name: str = Field(default="", max_length=160)
    is_orphan: bool | None = None
    sha256: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{64}$")
    file_type: Literal["image", "video", "audio", "document", "archive", "snapshot", "other"] | None = None
    mime_type: str | None = Field(default=None, max_length=120)
    owner_type: Owner | None = None
    owner_id: str | None = Field(default=None, max_length=512)
    platform: str | None = Field(default=None, max_length=120)
    layer: str | None = Field(default=None, max_length=80)
    role: str | None = Field(default=None, max_length=30)
    status: Literal["pending", "available", "quarantined", "missing", "corrupted", "deleted"] | None = None
    archive_status: (
        Literal[
            "archived",
            "external",
            "pending",
            "metadata_only",
            "failed",
            "skipped",
            "restricted",
            "unresolved",
            "expired",
        ]
        | None
    ) = None
    size_min: int = Field(default=0, ge=0, lt=2**63)
    size_max: int | None = Field(default=None, ge=0, lt=2**63)
    width_min: int = Field(default=0, ge=0, le=1_000_000)
    height_min: int = Field(default=0, ge=0, le=1_000_000)
    duration_min: int = Field(default=0, ge=0, lt=2**63)
    duration_max: int | None = Field(default=None, ge=0, lt=2**63)
    start: datetime | None = None
    end: datetime | None = None
    limit: int = Field(default=32, ge=1, le=100)
    cursor: FileID | None = None

    @model_validator(mode="after")
    def validate_intervals(self):
        """校验大小、时长和登记日期范围，拒绝含混时区。"""
        if self.size_max is not None and self.size_max < self.size_min:
            raise ValueError("文件大小上限低于下限")
        if self.duration_max is not None and self.duration_max < self.duration_min:
            raise ValueError("时长上限低于下限")
        if any(value and not value.tzinfo for value in (self.start, self.end)):
            raise ValueError("时间必须带时区")
        if self.start and self.end and self.start >= self.end:
            raise ValueError("开始时间须早于结束时间")
        return self


class ResolveFiles(FileRequest):
    """按受控的引用 ID 批量复核，结果按输入顺序返回。"""

    ref_ids: list[FileID] = Field(min_length=1, max_length=100)


class FileAccess(FileRequest):
    """短期读取只限一个用途。"""

    purpose: Purpose


class FileUpload(FileRequest):
    """上传意图只接受文件名、声明类型和长度，归属从会话获取。"""

    name: str = Field(min_length=1, max_length=240)
    size: int = Field(ge=1, le=512 * 1024 * 1024)
    mime_type: str = Field(default="", max_length=120)
    request_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{12,80}$")


class JobAction(FileRequest):
    """任务操作不能改变已批准计划的筛选范围。"""

    action: Literal["pause", "cancel", "resume", "retry"]


class JobRepeat(FileRequest):
    """仅复用已授权且已登记的扫描批次。"""

    job_id: FileID
    plan_id: str = Field(pattern=r"^[a-f0-9]{64}$")


class OwnerView(FileRequest):
    """已打开的业务记录。版本仅用于阻止误替换，不能代替来源验权。"""

    owner_id: str = Field(min_length=1, max_length=512)
    version: str = Field(default="", max_length=128)
    revision: int | None = Field(default=None, gt=0)
    history: bool = False


class OwnerFiles(FileRequest):
    """同类详情、当前页评论或消息可合并为一次请求。"""

    owner_type: Literal["article", "forum", "post", "message", "platform", "wiki"]
    owners: list[OwnerView] = Field(min_length=1, max_length=50)
    cursor: FileID | None = None
    preview: bool = True

    @model_validator(mode="after")
    def validate_owners(self):
        """同一页不混淆同名记录的不同修订。"""
        if len({item.owner_id for item in self.owners}) != len(self.owners):
            raise ValueError("请合并重复来源")
        if any(item.history and (self.owner_type != "wiki" or not item.revision) for item in self.owners):
            raise ValueError("历史快照需要指定 Wiki 修订")
        return self


class DetachFile(FileRequest):
    """只接受人工修订的预期版本，不接受替换 URL 或原文。"""

    version: FileID
