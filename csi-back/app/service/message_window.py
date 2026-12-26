"""会话浏览和混合搜索共用的短期只读快照。服务端只保存排序位置，不缓存命中内容。"""

from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta, timezone
from secrets import token_urlsafe

from elasticsearch import ApiError, NotFoundError
from elastic_transport import TransportError

from app.core.exceptions import BadRequestException
from app.core.safe_mode import content_blocked, safe_mode
from app.db.mongodb import get_mongodb
from app.service.files.policy import digest
from app.service.files.telegram_links import source_binding

KEEP_SECONDS = 120
EXPIRED = "阅读快照已过期或可见范围已变更，请重新定位"


async def close_window(es, user, token):
    """只有创建者能提前回收快照。资源已过期或 ES 暂不可达时由租期兜底。"""
    row = await get_mongodb().message_windows.find_one_and_delete({"_id": token, "user": user.id})
    if row:
        with suppress(ApiError, TransportError):
            await es.close_point_in_time(id=row["pit"])


@asynccontextmanager
async def message_window(es, user, token, ids, scope, indices):
    """按来源、权限和查询条件绑定短期检索窗口，保留原有无状态接口。

    Args:
        es: 只读检索客户端。
        user: 每次请求均已核验内容权限的访问者。
        token: 首次请求传 start，续读用随机句柄，旧版不传。
        ids: 仍在授权范围内的会话编号。
        scope: 查询条件与当前媒体可见性，不包含翻页方向。
        indices: 已按入口限制的可读索引。
    """
    if not token:
        yield None
        return
    db = get_mongodb()
    sources = db.message_sources.find({"_id": {"$in": ["telegram:" + cid for cid in ids]}},
                                      {"account_id": 1, "user_id": 1, "visibility_revision": 1})
    origins = [row async for row in sources]
    bindings = sorted((source_binding(row), row.get("visibility_revision", 0)) for row in origins)
    accounts = {row.get("account_id") for row in origins if row.get("account_id")}
    versions = {str(row["_id"]): row.get("auth_version", 0) async for row in
                db.action_accounts.find({"_id": {"$in": list(accounts)}}, {"auth_version": 1})}
    signature = digest([safe_mode.get(), scope, sorted(ids), bindings, versions, indices])
    now = datetime.now(timezone.utc)
    key = {"user": user.id, "expires_at": {"$gt": now}}
    if token == "start":
        if await db.message_windows.count_documents(key, limit=32) >= 32:
            raise BadRequestException("打开的阅读窗口过多，请先关闭旧窗口或稍后重试")
        try:
            opened = await es.open_point_in_time(index=indices, keep_alive=f"{KEEP_SECONDS}s",
                                                 ignore_unavailable=True, allow_partial_search_results=False)
        except NotFoundError:
            # 初次部署还没有这些索引，沿用原有空结果。
            yield None
            return
        state = {"_id": token_urlsafe(24), "user": user.id, "scope": signature, "pit": opened["id"]}
    else:
        state = await db.message_windows.find_one({**key, "_id": token, "scope": signature})
        if not state:
            raise BadRequestException(EXPIRED, {"reason": "snapshot_expired"})
    try:
        yield state
        state["expires_at"] = datetime.now(timezone.utc) + timedelta(seconds=KEEP_SECONDS)
        if token == "start":
            await db.message_windows.insert_one(state)
        else:
            changes = {k: v for k, v in state.items() if k in {"expires_at", "pit", "positions"}}
            if not (await db.message_windows.update_one({**key, "_id": token}, {"$set": changes})).matched_count:
                raise BadRequestException(EXPIRED, {"reason": "snapshot_expired"})
    except BaseException:
        if token == "start":
            with suppress(ApiError, TransportError):
                await es.close_point_in_time(id=state["pit"])
        raise


async def window_search(es, state, body):
    """续租 PIT，使用稳定的分片次序消除同分同时间记录在翻页时的歧义。

    Args:
        es: 已打开快照的检索连接。
        state: 当前访问者已校验的窗口。
        body: 已限制索引、授权和可见范围的查询。
    """
    body = {**body, "pit": {"id": state["pit"], "keep_alive": f"{KEEP_SECONDS}s"}}
    if "from" in body:
        offset = body.pop("from")
        body["sort"] = [*body.get("sort", [{"_score": "desc"}]), {"_shard_doc": "asc"}]
        # 以已访问页作跳点，深分页也不放大索引的最大结果窗口。
        positions = state.setdefault("positions", [])
        cursor = max((p for p in positions if p[0] <= offset), default=None, key=lambda p: p[0])
        if cursor and cursor[0] == offset:
            body["search_after"] = cursor[1]
        elif offset + body["size"] <= 10000:
            body["from"] = offset
        else:
            raise BadRequestException("请连续翻页或缩小查询范围后再定位")
    try:
        result = await es.search(body=body, allow_partial_search_results=False)
    except ApiError as exc:
        if exc.status_code == 404 or "search_context_missing_exception" in str(exc.body):
            raise BadRequestException(EXPIRED, {"reason": "snapshot_expired"}) from None
        raise
    state["pit"] = result.get("pit_id", state["pit"])
    hits = result["hits"]["hits"]
    if "positions" in state and hits:
        state["positions"] = [*positions[-199:], [offset + len(hits), hits[-1]["sort"]]]
    return result


async def live_hits(es, hits, ids):
    """快照只决定次序。实时读取当前正文，撤回、移除或变为不可见时废弃本页。

    Args:
        es: 当前检索连接。
        hits: 需要返回的快照命中，保留原始顺序和排序键。
        ids: 当前可见会话，避免跨范围返回。
    """
    if not hits:
        return hits
    docs = [{"_id": hit["_id"], "_index": "message" if hit["_source"].get("entity_type") == "message"
             else hit["_index"]} for hit in hits]
    result = await es.mget(docs=docs)
    if len(result["docs"]) != len(hits):
        raise BadRequestException(EXPIRED, {"reason": "snapshot_expired"})
    for previous, current, doc in zip(hits, result["docs"], docs):
        row = current.get("_source") or {}
        if (not row or current["_id"] != doc["_id"] or content_blocked(row) or row.get("deleted")
                or row.get("status") == "deleted" or (doc["_index"] == "message" and (
                    row.get("spider_name") != "telegram" or row.get("conversation_id") not in ids
                    or row.get("source_id") != previous["_source"].get("source_id")))):
            raise BadRequestException(EXPIRED, {"reason": "snapshot_expired"})
        if previous["_source"] != row:
            previous.pop("highlight", None)
        previous["_source"] = row
    return hits
