"""已入库的会话与消息，只读操作不连接第三方平台。"""

from datetime import datetime

from fastapi import APIRouter, Depends, Query

from app.core.exceptions import BadRequestException, ForbiddenException, NotFoundException
from app.db.elasticsearch import get_es
from app.db.mongodb import get_mongodb
from app.dependencies.auth import get_current_user
from app.schemas.highlight import HighlightRequestSchema
from app.schemas.response import ApiResponseSchema
from app.service.auth.service import has_backend_permissions
from app.service.message import (
    MEDIA, MEDIA_KINDS, MEMBERS, MISSING, find_rows, message_query, project, resolve, stream, visible_chats,
)

router = APIRouter(prefix="/message", tags=["消息"])
BASE = "/conversations/telegram/{cid}"


@router.get("/detail/{uuid}", summary="按引用定位会话或消息")
async def detail(uuid: str, user=Depends(get_current_user)):
    """将通用实体链接解析成会话和消息锚点。"""
    item = await resolve(user, uuid)
    return ApiResponseSchema.success(data={key: item[key] for key in ("uuid", "conversation_id", "record_type")})


@router.get(BASE, summary="会话基本信息与可见范围统计")
async def conversation(cid: str, user=Depends(get_current_user)):
    """只按可见消息聚合，频道身份与用户发言人数分开计算。"""
    ids = await visible_chats(user, cid)
    profile = await find_rows(message_query(ids, [], roles=["conversation"]))
    if not profile:
        raise NotFoundException(MISSING)
    media = await has_backend_permissions(user, [MEDIA])
    data = project(profile[0]["_source"], media)
    response = await get_es().search(index="message", query=message_query(ids, []), size=0, track_total_hits=True,
        aggs={
            "senders": {"filter": {"terms": {"sender_type": ["user", "bot"]}},
                        "aggs": {"people": {"cardinality": {"field": "sender_id", "precision_threshold": 40000}}}},
            "first": {"min": {"field": "publish_at"}}, "last": {"max": {"field": "publish_at"}},
            "kinds": {"terms": {"field": "message_type", "size": 40}},
            "replies": {"filter": {"exists": {"field": "reply_to.source_id"}}},
        })
    stats = response["aggregations"]
    data.update(message_count=response["hits"]["total"]["value"], sender_count=stats["senders"]["people"]["value"],
                first_at=stats["first"].get("value_as_string"), last_at=stats["last"].get("value_as_string"),
                type_counts={b["key"]: b["doc_count"] for b in stats["kinds"]["buckets"]},
                replies=stats["replies"]["doc_count"], can_media=media,
                can_members=await has_backend_permissions(user, [MEMBERS]))
    if data.get("pinned_message_ids"):
        pins = await find_rows(message_query(ids, [{"terms": {"source_id": data["pinned_message_ids"]}}]), 10)
        data["pins"] = [project(p["_source"], media) for p in pins]
    return ApiResponseSchema.success(data=data)


@router.get(BASE + "/stream", summary="消息上下文与群内检索")
async def messages(
    cid: str, anchor: str | None = None, before: str | None = None, after: str | None = None,
    limit: int = Query(50, ge=1, le=100), keyword: str = Query("", max_length=300),
    sender: str = Query("", max_length=100), message_type: str = Query("", max_length=40),
    start: datetime | None = None, end: datetime | None = None, media: bool = False,
    user=Depends(get_current_user),
):
    """查看原始上下文时不附加关键词、发言者或日期限制。"""
    filters = []
    if media:
        if not await has_backend_permissions(user, [MEDIA]):
            raise ForbiddenException("无媒体读取权限")
        filters.append({"terms": {"message_type": MEDIA_KINDS}})
    if keyword or sender or start or end or message_type:
        if not await has_backend_permissions(user, ["operation:search:entity:execute"]):
            raise ForbiddenException("无检索权限")
    if message_type:
        filters.append({"term": {"message_type": message_type}})
    if sender:
        filters.append({"bool": {"should": [
            {"term": {"sender_id": sender}}, {"match_phrase": {"sender_name": sender}},
            {"term": {"sender_username": {"value": sender.lstrip("@"), "case_insensitive": True}}},
        ], "minimum_should_match": 1}})
    dates = {key: val.isoformat() for key, val in (("gte", start), ("lt", end)) if val}
    if dates:
        filters.append({"range": {"publish_at": dates}})
    return ApiResponseSchema.success(data=await stream(user, cid, anchor, before, after, limit, filters, keyword))


@router.get("/{uuid}/replies", summary="消息上游回复链及直接回复")
async def replies(uuid: str, page: int = Query(1, ge=1, le=200), user=Depends(get_current_user)):
    """沿直接引用回溯，遇到缺失、跨群或循环回复时保留中断提示。"""
    row = await resolve(user, uuid, roles=["message"])
    cid = row["conversation_id"]
    media = await has_backend_permissions(user, [MEDIA])
    branch = [project(row, media)]
    seen = {row["source_id"]}
    while branch[0].get("reply_to") and len(branch) < 15:
        parent = branch[0]["reply_to"]["source_id"]
        if parent in seen:
            break
        hits = await find_rows(message_query([cid], [{"term": {"source_id": parent}}]))
        if not hits:
            break
        seen.add(parent)
        branch.insert(0, project(hits[0]["_source"], media))
    children = await find_rows(message_query([cid], [{"term": {"reply_to.source_id": row["source_id"]}}]),
                               41, sort=[{"sequence": "asc"}], from_=(page - 1) * 40)
    return ApiResponseSchema.success(data={"chain": branch, "incomplete": "reply_to" in branch[0],
        "replies": [project(x["_source"], media) for x in children[:40] if x["_source"]["source_id"] not in seen],
        "more": len(children) > 40})


@router.get(BASE + "/members", summary="已核实的成员及可见资料")
async def members(cid: str, page: int = Query(1, ge=1), role: str = "", user=Depends(get_current_user)):
    """只从当前会话明确的成员关系读取用户，区分未扫描与空名单。"""
    ids = await visible_chats(user, cid)
    if not await find_rows(message_query(ids, [], roles=["conversation"])):
        raise NotFoundException(MISSING)
    db = get_mongodb()
    match = {"platform": "Telegram", "conversation_id": cid}
    if role:
        if role not in ("admin", "owner", "member", "restricted"):
            raise BadRequestException("成员角色无效")
        match["role"] = role
    rows = await db.conversation_members.find(match, {"_id": 0, "user_id": 1, "role": 1, "status": 1,
        "last_seen_at": 1, "joined_at": 1}).sort("user_id", 1).skip((page - 1) * 40).limit(41).to_list(length=41)
    profiles = {p["user_id"]: p async for p in db.external_users.find(
        {"platform": "Telegram", "user_id": {"$in": [r["user_id"] for r in rows[:40]]}},
        {"_id": 0, "user_id": 1, "username": 1, "display_name": 1, "is_bot": 1})}
    for item in rows:
        item.update(profiles.get(item["user_id"], {}))
    scan = await db.message_sync.find_one({"conversation_id": cid, "mode": "members", "revision": {"$gt": 0}},
                                          {"committed_at": 1, "cursor.coverage": 1}, sort=[("committed_at", -1)])
    return ApiResponseSchema.success(data={"items": rows[:40], "more": len(rows) > 40,
        "total": await db.conversation_members.count_documents(match) if scan or rows else None,
        "observed_at": (scan or {}).get("committed_at"),
        "coverage": (scan or {}).get("cursor", {}).get("coverage", "not_requested")})


@router.put("/{uuid}/highlight", summary="标记会话或消息为重点目标")
async def highlight(uuid: str, data: HighlightRequestSchema, user=Depends(get_current_user)):
    """使用消息映射中已有的人工标记字段，采集更新保留该字段。"""
    await resolve(user, uuid)
    await get_es().update(index="message", id=uuid, doc={"highlight": data.is_highlighted}, refresh="wait_for")
    return ApiResponseSchema.success(data={"is_highlighted": data.is_highlighted})
