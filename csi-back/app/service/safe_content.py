from datetime import datetime, timezone
from hashlib import sha256
from uuid import uuid4

import bleach
from elasticsearch.exceptions import NotFoundError
from fastapi import Request
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from app.core.safe_mode import BLOCKED_MESSAGE, content_blocked
from app.db.elasticsearch import get_es
from app.db.mongodb import get_mongodb
from app.schemas.response import ApiResponseSchema
from app.service.files.recovery import after_save, before_save


class SafeContentEdit(BaseModel):
    """提交编辑器内容和读取时的版本。"""

    content: str = Field(min_length=1, max_length=1_000_000)
    version: str = Field(min_length=1, max_length=64)


async def read_safe_content(kind: str, uuid: str, source: dict) -> dict:
    """优先读取人工修订，首次编辑用采集内容摘要检测冲突。"""
    db = get_mongodb()
    if db is not None:
        edit = await db.safe_content_edits.find_one({"_id": f"{kind}:{uuid}"})
        if edit:
            return {"safe_raw_content": edit["content"], "safe_content_version": edit["version"]}
    content = source.get("safe_raw_content")
    return {
        "safe_raw_content": content,
        "safe_content_version": sha256((content or "").encode()).hexdigest(),
    }


def clean_safe_content(content: str) -> str:
    """人工编辑与分析审批共用同一套安全正文清洗规则。"""
    return bleach.clean(
        content,
        tags=set("p br div span h1 h2 h3 h4 h5 h6 b strong i em u s del pre code blockquote ul ol li hr table thead tbody tfoot tr td th a img figure figcaption section article sub sup details summary".split()),
        attributes={"a": ["href", "title"], "img": ["src", "alt", "title"],
                    "td": ["rowspan", "colspan"], "th": ["rowspan", "colspan"]},
        protocols=["http", "https", "mailto"], strip=True,
    ).strip()


async def save_safe_content(kind: str, uuid: str, data: SafeContentEdit, request: Request):
    """清洗并按版本保存人工修订，保留原始采集文档。

    Args:
        kind: 由路由指定的文章或论坛索引。
        uuid: 原文标识。
        data: 用户提交的 HTML 和版本。
        request: 带有当前用户身份的请求。

    Returns:
        保存后的安全内容与新版本，或冲突提示。
    """
    return await write_safe_content(kind, uuid, data, request.state.auth_context.user.id)


async def write_safe_content(
    kind: str, uuid: str, data: SafeContentEdit, operator: str, *,
    operation_id: str | None = None, source_version: tuple[int, int] | None = None,
):
    """按操作者与原始版本保存正文修订。

    Args:
        kind: 文章或论坛索引。
        uuid: 采集文档编号。
        data: 修订内容和人工修订版本。
        operator: 经过验证的操作者。
        operation_id: 分析操作编号。
        source_version: 审批预览时读取的采集版本。

    Returns:
        带新版本的修订内容或明确失败回执。
    """
    if kind not in {"article", "forum"} or not operator:
        return ApiResponseSchema.error(code=240409, message="修订目标或操作者无效")
    es = get_es()
    db = get_mongodb()
    if es is None or db is None:
        return ApiResponseSchema.error(code=250001, message="内容存储服务不可用")
    try:
        doc = await es.get(index=kind, id=uuid)
    except NotFoundError:
        return ApiResponseSchema.error(code=240415, message="原文不存在")
    if content_blocked(doc["_source"]):
        return ApiResponseSchema.error(code=240451, message=BLOCKED_MESSAGE)
    current = await read_safe_content(kind, uuid, doc["_source"])
    conflict = ApiResponseSchema.error(code=240409, message="内容已更新，请复制当前编辑后刷新再试")
    if source_version and (doc["_seq_no"], doc["_primary_term"]) != source_version:
        return conflict
    if data.version != current["safe_content_version"]:
        return conflict
    html = clean_safe_content(data.content)
    if not html:
        return ApiResponseSchema.error(code=240409, message="清洗后的内容不能为空")
    version = uuid4().hex
    sync = await before_save("edit", f"{kind}:{uuid}", version)
    try:
        # 版本不匹配时 upsert 会触发主键冲突，覆盖并发首次创建的情况。
        await db.safe_content_edits.update_one(
            {"_id": f"{kind}:{uuid}", "version": data.version},
            {"$set": {"content": html, "version": version, "updated_at": datetime.now(timezone.utc),
                      "updated_by": operator, "operation_id": operation_id}},
            upsert=True,
        )
    except DuplicateKeyError:
        return conflict
    await after_save(sync)
    return ApiResponseSchema.success(data={"safe_raw_content": html, "safe_content_version": version})
