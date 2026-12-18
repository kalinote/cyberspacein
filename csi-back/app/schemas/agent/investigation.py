"""正式调查、引用、报告及审核请求契约。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.agent.workspace import BudgetLimits

Text = Annotated[str, Field(min_length=1, max_length=8000)]
Identifier = Annotated[str, Field(min_length=1, max_length=200)]


class SourceRef(BaseModel):
    """来源定位由调用者指定，服务端补齐版本与读权限。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: Identifier
    entity_type: Literal["article", "forum", "post"] | None = None


class Investigation(BaseModel):
    """调查任务只在新建时填写目标，继续调查沿用归属与范围。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=200)
    goal: Text
    scope: Text
    expected: Text
    source_kind: Literal["manual", "entity", "target", "action", "alert"] = "manual"
    source_ref: SourceRef | None = None
    context_session_id: Identifier | None = None

    @model_validator(mode="after")
    def check_source(self):
        """拒绝伪造入口类型或缺少定位信息的来源。"""
        if (self.source_kind == "manual") != (self.source_ref is None):
            raise ValueError("手动调查无需来源，其余入口须指定来源")
        if self.source_ref and (self.source_kind == "entity") != bool(self.source_ref.entity_type):
            raise ValueError("实体来源须同时指定类型和编号")
        return self


class RequestMode(BaseModel):
    """兼容未传模式的问答和会话续聊。"""

    mode: Literal["qa", "formal"] = "qa"
    task: Investigation | None = None
    task_id: Identifier | None = None
    previous_run_id: Identifier | None = None
    request_id: Identifier | None = None
    budget_limits: BudgetLimits = Field(default_factory=dict)


class Citation(BaseModel):
    """field 和 offset 为原始字段名和从零开始的字符位置。"""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["article", "forum", "post", "wiki", "evidence"]
    id: Identifier
    version: Identifier
    field: Identifier
    offset: int = Field(ge=0, strict=True)
    quote: str = Field(min_length=1, max_length=4000, pattern=r"\S")
    section: Identifier | None = None
    node_id: Identifier | None = None
    edge_id: Identifier | None = None

    @model_validator(mode="after")
    def validate_locator(self):
        """图引用必须明确落在单个节点或边。"""
        if self.kind == "evidence" and bool(self.node_id) == bool(self.edge_id):
            raise ValueError("证据链必须指定一个节点或一条边")
        if self.kind != "evidence" and (self.node_id or self.edge_id):
            raise ValueError("节点和边只能用于证据链")
        if self.kind != "wiki" and self.section:
            raise ValueError("章节只能用于 Wiki")
        return self


class Conclusion(BaseModel):
    """仅经人工逐条确认并完成引用核验的事实可供复用。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str = Field(pattern=r"^[\w-]{1,64}$")
    kind: Literal["fact", "inference", "hypothesis"]
    text: Text
    evidence: list[Citation] = Field(default_factory=list, max_length=20)
    counterevidence: list[Citation] = Field(default_factory=list, max_length=20)
    reasoning: Text | None = None
    verification: Text | None = None
    confidence: Literal["high", "medium", "low"] | None = None
    gap: Text | None = None
    next_action: Text | None = None

    @model_validator(mode="after")
    def validate_basis(self):
        """按事实、推断和假设分别检查最低信息量。"""
        if self.kind == "fact" and (not self.evidence or not self.verification):
            raise ValueError(f"结论 {self.id} 缺少可核实的证据或核实方法")
        if self.kind == "inference" and (not self.evidence or not self.reasoning or not self.confidence):
            raise ValueError(f"结论 {self.id} 缺少依据、推断理由或可信程度")
        if self.counterevidence and not self.reasoning:
            raise ValueError(f"结论 {self.id} 必须说明怎样处理反证")
        if self.kind == "hypothesis" and (not self.gap or not self.next_action):
            raise ValueError(f"假设 {self.id} 缺少信息缺口或下一步验证动作")
        return self


class ReportPayload(BaseModel):
    """正式报告的可审阅正文。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    type: Literal["report"]
    version: Literal[1]
    summary: Text
    conclusions: list[Conclusion] = Field(min_length=1, max_length=100)
    uncertainties: list[Text] = Field(max_length=30)
    recommendations: list[Text] = Field(max_length=30)
    artifact_ids: list[Identifier] = Field(default_factory=list, max_length=20)
    operation_ids: list[Identifier] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def validate_unique(self):
        """限制引用规模并保持结论编号唯一。"""
        if len({item.id for item in self.conclusions}) != len(self.conclusions):
            raise ValueError("报告中的结论编号不可重复")
        if sum(len(row.evidence) + len(row.counterevidence) for row in self.conclusions) > 120:
            raise ValueError("单份报告最多包含 120 条引用")
        if len(self.model_dump_json().encode()) > 512 * 1024:
            raise ValueError("报告超过 512 KiB，请将长内容放入受控附件")
        return self


class ReviewDecision(BaseModel):
    """审核版本与正文绑定，发布时逐条确认事实。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    action: Literal["submit", "return", "publish"]
    expected_revision: int = Field(ge=1)
    note: str = Field(default="", max_length=4000)
    confirmed_facts: list[Identifier] = Field(default_factory=list, max_length=100)


class ReportTransfer(BaseModel):
    """只允许把明确选中的事实追加到现有业务记录。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: Literal["wiki", "evidence"]
    target_id: Identifier
    expected_revision: int = Field(ge=1)
    conclusion_ids: list[Identifier] = Field(min_length=1, max_length=30)
