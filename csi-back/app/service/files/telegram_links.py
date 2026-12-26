"""Telegram 媒体的来源证据。读取、登记、扫描和回执恢复使用同一判定。"""

import re

from .policy import digest

PREFIX = "files-private/telegram/"


def media_version(row: dict) -> str:
    """业务时钟与内容摘要共同标识消息，头像只跟随归属和头像标识变化。"""
    if row.get("version_conflict"):
        return ""
    if row.get("record_type") == "conversation":
        photos = [str(m.get("media_id")) for m in row.get("media_resources") or []
                  if m.get("role") == "avatar" and m.get("media_id")]
        if len(photos) == 1 and row.get("conversation_id"):
            return digest(["avatar", row["conversation_id"], photos[0]])
    elif row.get("record_type") == "message":
        clock, checksum = row.get("content_clock"), row.get("content_hash")
        if type(clock) is int and clock > 0 and re.fullmatch("[0-9a-f]{64}", str(checksum)):
            return digest([checksum, clock])
    return ""


def source_binding(source: dict) -> str:
    """将会话、资源账号和平台身份绑定，禁止换账号后继承原私有文件。"""
    if all(source.get(k) for k in ("_id", "account_id", "user_id")):
        return digest([source["_id"], source["account_id"], source["user_id"]])
    return ""


async def avatar_records(db, cid, binding, users):
    """核对同一会话当前可证实的头像，不从其他会话补全受限信息。

    Args:
        db: CSI 数据库。
        cid: 已核实的会话 ID。
        binding: 此会话的当前授权来源摘要。
        users: 明确申请的用户 ID。
    """
    from .sources import FIELDS, identity

    if not binding or not users:
        return {}
    query = {"platform": "Telegram", "conversation_id": cid, "user_id": {"$in": list(users)}}
    relations = {m["user_id"]: m["status"] async for m in db.conversation_members.find(query, {"status": 1, "user_id": 1})}
    known = {}
    async for proof in db.message_user_sources.find({
        **query, "binding": binding, "avatar.media_id": {"$exists": True}, "status": {"$ne": "deleted"},
    }):
        uid = proof["user_id"]
        if relations.get(uid) == "active" or uid not in relations and proof.get("evidence") == "refresh":
            known[uid] = proof["avatar"]
    records = {}
    async for row in db.external_users.find({
        "platform": "Telegram", "spider_name": "telegram", "user_id": {"$in": list(known)}, "status": {"$ne": "deleted"},
    }, dict.fromkeys(FIELDS["user"], 1)):
        if known[row["user_id"]] == row.get("avatar"):
            records[identity(row["_id"])] = row
    return records


def media_key(ref, row, binding):
    """复核消息业务键、原始槽位和媒体身份，拒绝证据不完整的记录。

    Args:
        ref: 从业务字段重新抽取或文件库读取的附件位置。
        row: 实时业务来源，必须带业务时钟。
        binding: 已确认的会话绑定摘要。
    """
    if ref.get("owner_type") == "user":
        from .sources import identity

        uid = row.get("user_id")
        avatar = row.get("avatar") or {}
        mid = avatar.get("media_id")
        if (not binding or not mid or not uid or row.get("status") == "deleted" or row.get("platform") != "Telegram"
                or row.get("spider_name") != "telegram" or row.get("source_id") != f"telegram:user:{uid}"
                or not row.get("_id") or identity(row["_id"]) != ref.get("owner_id")
                or (ref.get("layer"), ref.get("field"), ref.get("slot"), ref.get("role")) != ("profile", "avatar", "avatar", "avatar")
                or avatar.get("type") != "image" or ref["source"]["media_id"] != mid or ref["source"]["type"] != "image"):
            return ""
        return "telegram-media:" + digest([binding, "user", ref["owner_id"], uid, mid, "profile", "avatar"])
    cid = row.get("conversation_id")
    version = media_version(row)
    if (not binding or not version or row.get("spider_name") != "telegram" or row.get("platform") != "Telegram"
            or row.get("deleted") or row.get("status") == "deleted" or not cid
            or row.get("uuid") != ref.get("owner_id") or ref.get("owner_type") != "message"
            or ref.get("layer") != "attachments" or ref.get("field") != "media_resources"):
        return ""
    avatar = row.get("record_type") == "conversation"
    mid = row.get("message_id")
    expected = f"telegram:conversation:{cid}" if avatar else f"telegram:{cid}:{mid}"
    slot = re.fullmatch(r"\[([0-9]{1,4})\]", ref["slot"])
    resources = row.get("media_resources") or []
    if (not slot or int(slot[1]) >= len(resources) or row.get("source_id") != expected
            or not avatar and (not mid or str(row.get("sequence")) != mid)):
        return ""
    item = resources[int(slot[1])]
    role = "avatar" if avatar else "attachment"
    media = str(item.get("media_id") or "")
    if (not media or item.get("type") == "link" or ref["role"] != role or item.get("role", "attachment") != role
            or ref["source"]["media_id"] != media or ref["source"]["type"] != item.get("type")):
        return ""
    return "telegram-media:" + digest([binding, ref["owner_id"], version, ref["layer"], ref["field"],
                                      ref["slot"], role, media, item["type"]])


async def confirmed_links(db, refs, records, docs):
    """批量检查当前绑定、持久回执和文件，失效后不能凭旧票据访问。

    Args:
        db: 文件库连接。
        refs: 待检查的引用。
        records: 已通过来源层版本验证的业务原文。
        docs: 当前有效文件目录。
    """
    links = [r for r in refs if r.get("resolution", {}).get("mode") == "telegram"]
    if not links:
        return set()
    sources = {"telegram:" + records[r["owner_key"]]["conversation_id"] for r in links
               if records.get(r["owner_key"], {}).get("conversation_id")}
    keys = [r["resolution"]["task"] for r in links]
    receipts = {job["_id"]: job async for job in db.file_jobs.find({
        "_id": {"$in": keys}, "kind": "telegram_media", "status": "archived",
    })}
    groups = {}
    for r in links:
        if r.get("owner_type") == "user" and r["owner_key"] in records:
            cid = receipts.get(r["resolution"]["task"], {}).get("avatar_cid")
            if cid:
                sources.add("telegram:" + cid)
                groups.setdefault(cid, set()).add(records[r["owner_key"]]["user_id"])
    bindings = {s["_id"]: source_binding(s) async for s in db.message_sources.find({"_id": {"$in": list(sources)}})}
    available = {cid: await avatar_records(db, cid, bindings.get("telegram:" + cid), ids) for cid, ids in groups.items()}
    valid = set()
    for ref in links:
        row = records.get(ref["owner_key"], {})
        file = docs.get(ref.get("file_id"))
        job = receipts.get(ref["resolution"]["task"])
        if not file or not job or not row:
            continue
        cid = row.get("conversation_id") or job.get("avatar_cid")
        if not cid or ref["owner_type"] == "user" and ref["owner_id"] not in available.get(cid, {}):
            continue
        binding = bindings.get("telegram:" + cid)
        if (file["policy_domain"] == "collected_private" and file.get("sha256") == job.get("sha256")
                and job["file_id"] == file["_id"] and ref.get("locator") == file["locator"] == job["locator"]
                and job["parent_id"] == ref["set_id"] and job["ref_id"] == ref["_id"]
                and job["fingerprint"] == ref["source"]["fingerprint"]
                and job["_id"] == media_key(ref, row, binding)):
            valid.add(ref["_id"])
    return valid
