from contextvars import ContextVar


safe_mode = ContextVar("safe_mode", default=False)
SAFE_FILTER = {"term": {"nsfw": False}}
BLOCKED_MESSAGE = "安全模式下已隐藏此内容"


def platform_filter() -> dict:
    """平台没有布尔标记，仅排除明确带 NSFW 标签的平台。"""
    if not safe_mode.get():
        return {}
    return {"tags": {"$not": {"$regex": r"^\s*NSFW\s*$", "$options": "i"}}}


def visible_query(query: dict) -> dict:
    """在原查询外限制可见范围，保留原有的评分与 should 匹配条件。"""
    if not safe_mode.get():
        return query
    return {"bool": {"must": [query], "filter": [SAFE_FILTER]}}


def content_blocked(source: dict) -> bool:
    """按与检索相同的规则检查单条原文，未判定的内容也不展示。"""
    return safe_mode.get() and source.get("nsfw") is not False


def visibility_fields(fields: list[str]) -> list[str]:
    """仅在安全模式下补充单条原文的判定字段。"""
    if safe_mode.get() and "nsfw" not in fields:
        return [*fields, "nsfw"]
    return fields
