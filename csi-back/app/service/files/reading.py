"""原业务详情中的批量解析。只映射当前可见的来源位置，编辑稿和持久地址不变。"""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
from html.parser import HTMLParser
import re
from zlib import crc32

from pymongo.errors import PyMongoError

from app.core.exceptions import ApiException, ForbiddenException, NotFoundException
from app.schemas.response import ApiResponseSchema as Result
from app.service.safe_content import SafeContentEdit, clean_safe_content, write_safe_content
from app.utils.status_codes import FILE_CONFLICT

from .content import grant
from .reader import UNAVAILABLE
from .telegram_links import media_version

DETACH = "operation:files:reference:update"
PROHIBITED = {"restricted", "expired", "quarantined", "deleted", "corrupted", "missing"}
NO_FALLBACK = {"confirmed_missing", "object_blocked", "locator_conflict", "digest_mismatch", "version_mismatch", "size_mismatch"}


def read_options(reader):
    """按来源和用户显式放量。空名单仅限系统账号，旧模式不产生详情解析请求。"""
    config = reader.policy.config
    sources = {value.strip() for value in config.read_sources.split(",") if value.strip()}
    users = {value.strip() for value in config.read_users.split(",") if value.strip()}
    enabled = ("*" in users or reader.user.id in users) if users else reader.user.is_system
    visible = sorted(sources.intersection(reader.kinds) - {"manual"}) if enabled and config.read_mode != "legacy" else []
    return {"mode": config.read_mode if visible else "legacy", "sources": visible}


def editable(reader, ref):
    """只处理可再次经过原编辑器净化的人工修订图片。"""
    kind = ref["owner_type"]
    return (
        reader.policy.config.write_sync and ref["layer"] == "edited_html"
        and kind in ("article", "forum") and re.fullmatch(r"img\[\d+\]\.src", ref["slot"]) is not None
        and reader.allowed(DETACH) and reader.allowed(f"operation:content:{kind}:update")
    )


async def owner_page(reader, data, request, response):
    """一次解析一页实际可见的业务位置，合并签发仅可预览的票据。

    Args:
        reader: 带有来源授权和安全模式的请求级读取器。
        data: 仅有业务主键、可选版本和翻页位置，不接收链接。
        request: 同站请求，供预览票据绑定。
        response: 每次最多设置一个专用路径 Cookie。
    """
    policy = read_options(reader)
    kind = data.owner_type
    if kind not in policy["sources"]:
        return {"items": [], "cursor": None, "mode": "legacy", "ticket": None}
    owners = {o.owner_id: o for o in data.owners}
    query = {"owner_type": kind, "owner_id": {"$in": list(owners)}}
    if kind == "wiki":
        query["layer"] = {"$in": sorted({f"wiki_revision:{o.revision}" if o.history else "wiki" for o in owners.values()})}
    groups = []
    async for head in reader.db.file_sync_heads.find(query, {"set_id": 1, "layer": 1, "owner_id": 1, "count": 1}):
        owner = owners[head["owner_id"]]
        if kind == "wiki" and head["layer"] != (f"wiki_revision:{owner.revision}" if owner.history else "wiki"):
            continue
        if head["count"]:
            groups.append(head["set_id"])
    items, targets, cursor = [], {}, None
    match = {"set_id": {"$in": groups}, "_id": {"$gt": data.cursor or ""}}
    rows = reader.db.file_references.find(match).sort("_id", 1).batch_size(101)
    stamps = {}
    try:
        while batch := await rows.to_list(101):
            for ref, doc, source in await reader.authorized(batch):
                owner = owners[ref["owner_id"]]
                if kind == "wiki" and owner.revision and source.get("revision") != owner.revision:
                    continue
                if owner.version and kind == "message" and media_version(source) != owner.version:
                    continue
                if owner.version and ref["layer"] in ("collected_html", "edited_html"):
                    if ref["owner_key"] not in stamps:
                        stamps[ref["owner_key"]] = source.get("_edited_version") or sha256(
                            (source.get("safe_raw_content") or "").encode()
                        ).hexdigest()
                    if stamps[ref["owner_key"]] != owner.version:
                        continue
                if len(items) == 100:
                    cursor = items[-1]["reference"]["id"]
                    break
                item = reader.present(ref, doc, source)
                blocked = ref["archive_status"] in PROHIBITED or ref.get("error") in NO_FALLBACK
                if doc:
                    blocked = blocked or doc["status"] in PROHIBITED or doc["verification_status"] == "mismatch"
                    if doc["policy_domain"] == "legacy":
                        # 只用于已授权页面纠正同槽位错配。凭证、完整键、平台地址均不回传。
                        key = doc["storage"]["key"]
                        item["match"] = ref.get("resolution", {}).get("match") or [key.count("/") + 1, crc32(key.encode())]
                    if not blocked and "preview" in item["actions"]:
                        targets[ref["_id"]] = doc["_id"]
                item["blocked"] = bool(blocked)
                if editable(reader, ref):
                    item["edit_version"] = source.get("_edited_version")
                items.append(item)
            if cursor:
                break
    finally:
        await rows.close()
    ticket = None
    if targets and data.preview and policy["mode"] == "managed":
        ticket = await grant(reader, request, response, None, "preview", targets=targets)
    now = datetime.now(timezone.utc)
    try:
        await reader.db.file_jobs.update_one(
            {"_id": f"reads:{now:%Y%m%d}:{kind}:{policy['mode']}"},
            {
                "$setOnInsert": {"kind": "read_metric", "scope": kind, "mode": policy["mode"],
                                 "created_at": now, "purge_at": now + timedelta(days=35)},
                "$set": {"updated_at": now},
                "$inc": {"pages": 1, "positions": len(items), "previewable": len(targets),
                         "blocked": sum(int(item["blocked"]) for item in items),
                         "managed": sum(item["reference"]["archive_status"] == "archived" for item in items),
                         "linked": sum(item["file"] is not None for item in items)},
            },
            upsert=True,
        )
    except PyMongoError:
        pass
    return {"items": items, "mode": policy["mode"], "cursor": cursor, "ticket": ticket}


class ImagePositions(HTMLParser):
    """与正文提取器一致地编号，只记录 img 起始标签的精确跨度。"""

    def __init__(self):
        """为单个不可变的修订稿初始化位置清单。"""
        super().__init__()
        self.items = []

    def handle_starttag(self, tag, attrs):
        """在原文中记录位置，避免用地址替换误伤重复引用。"""
        if tag == "img":
            self.items.append((*self.getpos(), self.get_starttag_text()))


async def detach(reader, ref_id, version):
    """在用户可编辑的人工版本中移除一个图片位置，并让原保存流程同步目录。

    Args:
        reader: 当前用户的文件权限与业务授权。
        ref_id: 待移除的受管引用位置，不能指定对象键。
        version: 用户浏览时看到的人工修订版本。
    """
    rows = await reader.db.file_references.find({"_id": ref_id}).to_list(1)
    entries = await reader.authorized(rows)
    if not entries:
        raise NotFoundException(UNAVAILABLE)
    ref, _, source = entries[0]
    if not editable(reader, ref):
        raise ForbiddenException("该位置只能通过原业务编辑器修改")
    kind, owner = ref["owner_type"], ref["owner_id"]
    conflict = ApiException(FILE_CONFLICT, "修订已变化或该位置不适合直接移除，请在原文编辑器中核对")
    if source.get("_edited_version") != version:
        raise conflict
    edit = await reader.db.safe_content_edits.find_one({"_id": f"{kind}:{owner}", "version": version})
    if not edit:
        raise conflict
    original = edit["content"]
    parser = ImagePositions()
    parser.feed(original)
    parser.close()
    index = int(ref["slot"][4:-5])
    if index >= len(parser.items):
        raise conflict
    line, offset, tag = parser.items[index]
    start = sum(len(piece) + 1 for piece in original.split("\n")[:line - 1]) + offset
    updated = (original[:start] + original[start + len(tag):]).strip()
    if not original.startswith(tag, start) or not updated or clean_safe_content(updated) != updated:
        raise conflict
    result = await write_safe_content(
        kind, owner, SafeContentEdit(content=updated, version=version), reader.user.id, operation_id="file-detach:" + ref_id
    )
    if result.code != 0:
        return result
    return Result.success({"removed": True, "version": result.data["safe_content_version"]})
