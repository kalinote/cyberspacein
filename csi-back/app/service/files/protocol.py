"""文件组件通信中的有界载荷和状态机，禁止透传原始请求头、站点链接和正文。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Hash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Key = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,96}$")]
LayerName = Literal["collected_html", "cover", "attachments"]
EntityKind = Literal["article", "forum", "post"]


class Payload(BaseModel):
    """文件操作的严格输入，拒绝额外身份和存储字段。"""

    model_config = ConfigDict(extra="forbid", strict=True)


class Owner(Payload):
    """原文范围只允许三类已接入的普通实体。"""

    entity_type: EntityKind
    uuid: str = Field(min_length=1, max_length=256, pattern=r"^[^\s\x00-\x1f\x7f]+$")


class SourceItem(Owner):
    """处理前后均可识别的来源位置。"""

    layer: LayerName
    slot: int = Field(ge=0, le=1999)
    source_hash: Hash | None = None
    layer_hash: Hash | None = None
    group_hash: Hash | None = None
    total: int = Field(default=1, ge=1, le=2000)
    attribute: str = Field(default="", pattern=r"^[a-z0-9_-]{0,32}$")
    role: str = Field(default="", pattern=r"^[A-Za-z0-9_-]{0,48}$")


class Resource(SourceItem):
    """仅接受按摘要定位的执行器目标，存储实例与前缀由后端复核。"""

    key: str = Field(min_length=1, max_length=256)
    size: int = Field(ge=0, le=2**40)
    sha256: Hash
    mime_type: str = Field(default="", max_length=120, pattern=r"^[A-Za-z0-9_./+-]*$")
    storage_alias: str = Field(default="", pattern=r"^[A-Za-z0-9_.-]{0,64}$")
    intent_id: Hash | None = None
    existing: bool = False


class FileState(SourceItem):
    """未下载和显式空清单没有存储定位。"""

    status: Literal["empty", "failed", "skipped", "restricted", "expired", "metadata_only", "external", "unresolved"]


class Manifest(Payload):
    """可在已协商的队列中透传的完整清单句柄。"""

    handle: Hash
    layer: LayerName
    digest: Hash
    count: int = Field(ge=0, le=2000)


class Prepare(Owner):
    """目标身份、最终业务摘要和上游清单。"""

    business_hash: Hash
    projection_hash: Hash
    supplied: list[str] = Field(max_length=8)
    empty: list[str] = Field(max_length=8)
    layers: dict[LayerName, Hash] = Field(default_factory=dict)
    manifests: list[Manifest] = Field(max_length=2)


class Commit(Payload):
    """只有精确的准备回执才能参与确认。"""

    receipt_id: Hash
    outcome: Literal["stored", "rejected", "conflict"] = "stored"
    seq_no: int | None = Field(default=None, ge=0)
    primary_term: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def check_versions(self):
        """写入版本条件需成对提交。"""
        if (self.seq_no is None) != (self.primary_term is None):
            raise ValueError("写入版本不完整")
        return self


class Lookup(Payload):
    """仅允许按本次运行的请求键或业务回执查询。"""

    request_id: Key | None = None
    receipt_id: Hash | None = None

    @model_validator(mode="after")
    def one_key(self):
        """一次只能查询一种确认依据。"""
        if bool(self.request_id) == bool(self.receipt_id):
            raise ValueError("回执查询条件无效")
        return self


OPERATIONS = {
    "resolve": Resource, "register": Resource, "status": FileState,
    "prepare": Prepare, "commit": Commit, "receipts": Lookup,
}
