"""平台应用凭据与账号专属凭据用途隔离，所有值均只写。"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr, model_validator


FieldName = Annotated[str, Field(pattern=r"^[a-zA-Z_][a-zA-Z0-9_.-]{0,63}$")]


class CredentialRecord(BaseModel):
    """随所属平台或账号原子保存。清空时保留版本，防止旧表单复活。"""

    revision: int = 0
    ciphertext: str | None = Field(default=None, repr=False)
    enabled: bool = False
    expires_at: datetime | None = None
    updated_at: datetime | None = None
    updated_by: str | None = None


class CredentialField(BaseModel):
    """一个自定义名称及其不可回显的文本值。"""

    model_config = ConfigDict(extra="forbid")
    name: FieldName
    value: SecretStr = Field(min_length=1, max_length=65536, repr=False)


class CredentialChange(BaseModel):
    """按版本增量更新。未提交的字段原样保留，移除和清空须明确指定。"""

    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0, strict=True)
    action: Literal["save", "enable", "disable", "clear"]
    fields: list[CredentialField] = Field(default_factory=list, max_length=32, repr=False)
    remove: list[FieldName] = Field(default_factory=list, max_length=32)
    expires_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def check_changes(self):
        """拒绝含糊的操作、空值和重复字段，保留有效内容中的换行与空格。"""
        if self.action != "save":
            if self.model_fields_set - {"revision", "action"}:
                raise ValueError("启停或清空时不能修改字段")
            return self
        names = [field.name.casefold() for field in self.fields] + [key.casefold() for key in self.remove]
        if len(names) != len(set(names)):
            raise ValueError("字段名不能重复或同时修改和移除")
        if not names and "expires_at" not in self.model_fields_set:
            raise ValueError("未提交变更")
        if any(not field.value.get_secret_value().strip() for field in self.fields):
            raise ValueError("凭据值不能为空")
        return self


class CredentialSummary(BaseModel):
    """仅向管理人显示配置状态、字段名和修改记录。"""

    revision: int
    status: Literal["empty", "configured", "expired", "disabled", "unreadable"]
    field_names: list[str]
    required_fields: list[str]
    key_ready: bool
    enabled: bool
    expires_at: datetime | None
    updated_at: datetime | None
    updated_by: str | None
    adapter_registered: bool
    collector_site: str | None = None
