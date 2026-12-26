"""Telegram 普通用户会话采集。只在在线分支连接，不发消息、不入群、不交互登录。"""

import asyncio
import hashlib
import json
import logging
import re
import time
from datetime import datetime, timezone
from io import BytesIO
from types import SimpleNamespace

from telethon import TelegramClient, errors, functions, types, utils
from telethon.sessions import StringSession

from csi_base_component_sdk.context import ComponentCancelled, ComponentFailure, ComponentTimedOut
from csi_base_component_sdk.messaging import MessageFailure


def _kind(value):
    """兼容 Telethon 对象和脱敏样例中的构造名。"""
    return getattr(value, "_", type(value).__name__)


def _time(value):
    """平台时间统一转为带时区的 UTC 字符串。"""
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value.astimezone(timezone.utc).isoformat()


def _peer(peer):
    """保持群、频道和用户三种编号空间分离。"""
    if peer is None:
        return None
    if isinstance(peer, SimpleNamespace):
        if hasattr(peer, "channel_id"):
            peer = types.PeerChannel(peer.channel_id)
        elif hasattr(peer, "chat_id"):
            peer = types.PeerChat(peer.chat_id)
        elif hasattr(peer, "user_id"):
            peer = types.PeerUser(peer.user_id)
        else:
            peer = types.PeerChat(peer.id) if _kind(peer) == "Chat" else types.PeerChannel(peer.id)
    return str(utils.get_peer_id(peer))


def _name(person):
    """仅使用平台实际提供的显示名。"""
    if not person:
        return None
    return getattr(person, "title", None) or " ".join(
        v for v in (getattr(person, "first_name", None), getattr(person, "last_name", None)) if v
    ) or None


def _user(person, observed):
    """从可见用户生成稀疏快照，不持久化手机号、授权参数、在线状态或原始对象。"""
    uid = str(person.id)
    row = {
        "platform": "Telegram", "entity_type": "user", "user_id": uid, "source_id": f"telegram:user:{uid}",
        "uuid": hashlib.md5(f"user:telegram:{uid}".encode()).hexdigest(),
        "username": getattr(person, "username", None), "display_name": _name(person),
        "is_bot": getattr(person, "bot", None), "verified": getattr(person, "verified", None),
        "crawled_at": observed, "data_version": 1, "spider_name": "telegram",
    }
    if getattr(person, "min", False):
        for field in ("is_bot", "verified"):
            if not row.get(field):
                row.pop(field, None)
    if getattr(person, "deleted", False):
        row["status"] = "deleted"
        return {k: v for k, v in row.items() if k not in {"username", "display_name"} and v is not None}
    photo = getattr(person, "photo", None)
    if getattr(photo, "photo_id", None):
        row["avatar"] = {"media_id": str(photo.photo_id), "type": "image", "role": "avatar"}
    return {k: v for k, v in row.items() if v is not None}


def _blocks(body, entities):
    """按 UTF-16 编码单元切分，保留表情、链接、提及与原始文字次序。

    Args:
        body: 文字或附件说明。
        entities: Telegram 文本范围，可能包含重叠格式。
    """
    raw = body.encode("utf-16-le")
    blocks, pos = [], 0
    for entity in sorted(entities or [], key=lambda e: e.offset):
        kind = _kind(entity)
        if kind not in {"MessageEntityCustomEmoji", "MessageEntityUrl", "MessageEntityTextUrl",
                        "MessageEntityMention", "MessageEntityMentionName"}:
            continue
        start, end = 2 * entity.offset, 2 * (entity.offset + entity.length)
        if not pos <= start < end <= len(raw):
            continue
        try:
            left = raw[pos:start].decode("utf-16-le")
            value = raw[start:end].decode("utf-16-le")
        except UnicodeError:
            continue
        if left:
            blocks.append({"type": "text", "text": left})
        block = {"text": value}
        if kind == "MessageEntityCustomEmoji":
            block.update(type="emoji", media_id=str(entity.document_id))
        elif "Mention" in kind:
            block.update(type="mention")
        else:
            block.update(type="link")
            url = getattr(entity, "url", value)
            if url.startswith(("https://", "http://")):
                block["url"] = url
        blocks.append(block)
        pos = end
    if pos < len(raw):
        blocks.append({"type": "text", "text": raw[pos:].decode("utf-16-le")})
    return blocks


def _media(item):
    """仅保留附件元数据，避免访问下载端点或保存临时文件引用。"""
    media = getattr(item, "media", None)
    action = getattr(item, "action", None)
    if action:
        return "service", [], _kind(action)
    if media is None or _kind(media) == "MessageMediaEmpty":
        return "text", [], None
    photo, document = getattr(media, "photo", None), getattr(media, "document", None)
    if getattr(photo, "id", None):
        return "image", [{"media_id": str(photo.id), "type": "image", "role": "attachment"}], None
    if getattr(document, "id", None):
        attrs = {_kind(attr): attr for attr in document.attributes}
        kind = "file"
        if "DocumentAttributeSticker" in attrs or "DocumentAttributeCustomEmoji" in attrs:
            kind = "sticker"
        elif "DocumentAttributeAnimated" in attrs:
            kind = "animation"
        elif audio := attrs.get("DocumentAttributeAudio"):
            kind = "voice" if audio.voice else "audio"
        elif video := attrs.get("DocumentAttributeVideo"):
            kind = "video_note" if video.round_message else "video"
        entry = {
            "media_id": str(document.id), "type": kind, "role": "attachment", "size": document.size,
            "mime_type": document.mime_type, "file_name": getattr(attrs.get("DocumentAttributeFilename"), "file_name", None),
        }
        return kind, [{k: v for k, v in entry.items() if v is not None}], None
    kind = {
        "MessageMediaPoll": "poll", "MessageMediaGeo": "location", "MessageMediaGeoLive": "location",
        "MessageMediaContact": "contact", "MessageMediaVenue": "location", "MessageMediaWebPage": "link",
        "MessageMediaDice": "dice", "MessageMediaStory": "story",
    }.get(_kind(media), "unknown")
    return kind, [], kind


def _conversation(chat, full, observed):
    """按带符号会话 ID 合并基础资料和额外可见信息。"""
    cid = _peer(chat)
    username = getattr(chat, "username", None)
    kind = "group" if _kind(chat) == "Chat" else ("channel" if getattr(chat, "broadcast", False) else "supergroup")
    source = f"telegram:conversation:{cid}"
    row = {
        "record_type": "conversation", "entity_type": "message", "source_id": source,
        "uuid": hashlib.md5(("message:" + source).encode()).hexdigest(), "data_version": 1,
        "platform": "Telegram", "spider_name": "telegram", "crawled_at": observed,
        "conversation_id": cid, "conversation_type": kind, "conversation_name": chat.title,
        "conversation_username": username, "url": f"https://t.me/{username}" if username else None,
        "visibility": "public" if username else "private", "verified": getattr(chat, "verified", None),
        "has_topics": getattr(chat, "forum", None), "clean_content": getattr(full, "about", None),
        "member_count": getattr(full, "participants_count", None),
    }
    if row["member_count"] is None:
        row["member_count"] = getattr(chat, "participants_count", None)
    if getattr(chat, "min", False):
        if not username:
            row.pop("visibility")
        for flag in ("verified", "has_topics"):
            if not row.get(flag):
                row.pop(flag, None)
    if origin := getattr(full, "migrated_from_chat_id", None):
        row["migrated_from_conversation_id"] = _peer(types.PeerChat(origin))
    if target := getattr(chat, "migrated_to", None):
        row["migrated_to_conversation_id"] = _peer(types.PeerChannel(target.channel_id))
    if linked := getattr(full, "linked_chat_id", None):
        row["linked_conversation_id"] = _peer(types.PeerChannel(linked))
    if pinned := getattr(full, "pinned_msg_id", None):
        row["pinned_message_ids"] = [f"telegram:{cid}:{pinned}"]
    if photo := getattr(getattr(chat, "photo", None), "photo_id", None):
        row["media_resources"] = [{"type": "image", "role": "avatar", "media_id": str(photo)}]
    return {k: v for k, v in row.items() if v is not None}


def _message(item, meta, users, observed):
    """生成独立消息记录，回复目标与时间线顺序分别保存。

    Args:
        item: 当前会话中的一条原生消息或服务事件。
        meta: 已核验的会话信息。
        users: 本页允许写入的发送者字典。
        observed: 此批次观察时间。
    """
    cid, mid = meta["conversation_id"], str(item.id)
    if _peer(item.peer_id) != cid or item.id <= 0:
        raise MessageFailure("消息与目标会话不匹配")
    source = f"telegram:{cid}:{mid}"
    body = getattr(item, "message", None) or ""
    kind, media, summary = _media(item)
    blocks = _blocks(body, getattr(item, "entities", []))
    blocks.extend({"type": "media", "media_id": m["media_id"]} for m in media)
    if summary:
        blocks.append({"type": kind, "summary": summary})
    sender = getattr(item, "sender", None)
    peer = getattr(item, "from_id", None)
    sender_id = _peer(peer)
    sender_type = "unknown"
    if _kind(peer) == "PeerUser":
        sender_type = "bot" if getattr(sender, "bot", False) else "user"
        if _kind(sender) == "User" and str(sender.id) == sender_id:
            users[sender_id] = {**users.get(sender_id, {}), **_user(sender, observed)}
    elif peer:
        sender_type = "group" if _kind(peer) == "PeerChat" or getattr(sender, "megagroup", False) else "channel"
    elif meta["conversation_type"] == "channel" and getattr(item, "post", False):
        sender_type, sender_id = "channel", cid
    row = {
        "record_type": "message", "entity_type": "message", "platform": "Telegram", "spider_name": "telegram",
        "data_version": 1, "source_id": source, "uuid": hashlib.md5(("message:" + source).encode()).hexdigest(),
        "conversation_id": cid, "conversation_name": meta["conversation_name"],
        "conversation_type": meta["conversation_type"], "message_id": mid, "sequence": item.id,
        "publish_at": _time(item.date), "edit_at": _time(getattr(item, "edit_date", None)), "crawled_at": observed,
        "sender_id": sender_id, "sender_type": sender_type, "sender_signature": getattr(item, "post_author", None),
        "sender_name": meta["conversation_name"] if sender_id == cid else _name(sender),
        "sender_username": meta.get("conversation_username") if sender_id == cid else getattr(sender, "username", None),
        "message_type": kind, "clean_content": body, "content_blocks": blocks, "media_resources": media,
        "media_summary": {"count": len(media)}, "view_count": getattr(item, "views", None),
        "forward_count": getattr(item, "forwards", None), "reply_count": getattr(getattr(item, "replies", None), "replies", None),
    }
    if meta.get("url"):
        row["url"] = f"{meta['url']}/{mid}"
    for key, name in (("grouped_id", "media_group_id"), ("via_bot_id", "via_bot_id")):
        if value := getattr(item, key, None):
            row[name] = str(value)
    reply = getattr(item, "reply_to", None)
    if getattr(reply, "reply_to_msg_id", None):
        parent = _peer(getattr(reply, "reply_to_peer_id", None)) or cid
        row["reply_to"] = {"source_id": f"telegram:{parent}:{reply.reply_to_msg_id}"}
        if parent == cid:
            top = getattr(reply, "reply_to_top_id", None)
            if top or getattr(reply, "forum_topic", False):
                row["thread_id"] = str(top or reply.reply_to_msg_id)
        if quote := getattr(reply, "quote_text", None):
            row["quote"] = quote
    elif reply is None:
        row["reply_root_id"] = source
    else:
        row["reply_to"] = {}
    if origin := getattr(item, "fwd_from", None):
        row["forward_origin"] = {k: v for k, v in {
            "sender_id": _peer(getattr(origin, "from_id", None)), "sender_name": getattr(origin, "from_name", None),
            "message_id": str(origin.channel_post) if getattr(origin, "channel_post", None) else None,
            "publish_at": _time(getattr(origin, "date", None)),
        }.items() if v is not None}
    if reactions := getattr(item, "reactions", None):
        row["reactions"] = [
            {"emoji": getattr(r.reaction, "emoticon", None) or str(getattr(r.reaction, "document_id", "other")),
             "count": r.count} for r in reactions.results
        ]
    content = json.dumps([kind, blocks, media], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    row["content_hash"] = hashlib.sha256(content.encode()).hexdigest()
    return {k: v for k, v in row.items() if v is not None}


def _member(participant, meta, observed):
    """只有明确的参与者对象才能建立成员关系。"""
    kind = _kind(participant)
    uid = str(getattr(participant, "user_id", None) or _peer(getattr(participant, "peer", None)))
    if kind not in {
        "ChatParticipant", "ChatParticipantCreator", "ChatParticipantAdmin", "ChannelParticipant",
        "ChannelParticipantSelf", "ChannelParticipantCreator", "ChannelParticipantAdmin",
        "ChannelParticipantLeft", "ChannelParticipantBanned",
    } or not uid.isdigit() or uid.startswith("0"):
        return None
    role = "owner" if kind.endswith("Creator") else "admin" if kind.endswith("Admin") else "member"
    status = "active"
    if kind.endswith("Left") or getattr(participant, "left", False):
        status = "left"
    if kind.endswith("Banned"):
        if getattr(participant.banned_rights, "view_messages", False):
            status = "banned"
        else:
            role = "restricted"
    cid = meta["conversation_id"]
    row = dict(platform="Telegram", source_id=f"telegram:membership:{cid}:{uid}", conversation_id=cid,
               user_id=uid, role=role, status=status, crawled_at=observed)
    if status != "active":
        row.pop("role", None)
        if kind.endswith("Banned") and getattr(participant, "date", None):
            row["left_at"] = _time(participant.date)
    if role == "member" and status == "active" and getattr(participant, "date", None):
        row["joined_at"] = _time(participant.date)
    return row


class _Unavailable(Exception):
    """单个媒体位置不可归档的固定原因。"""


class _MediaBuffer(BytesIO):
    """受限的单文件缓冲，分块计入包括失败尝试在内的实际下载量。"""

    def __init__(self, reader):
        """绑定本次下载的运行预算和取消标记。"""
        super().__init__()
        self.reader = reader
        self.checksum = hashlib.sha256()

    def write(self, chunk):
        """每个块校验后才能进入待上传数据。"""
        reader = self.reader
        stats, p = reader.ctx.messaging_stats, reader.params
        stats["media_bytes"] += len(chunk)
        reader.ctx.raise_if_cancelled()
        if self.tell() + len(chunk) > p["media_file_mb"] * 1048576:
            raise _Unavailable("oversize")
        if stats["media_bytes"] > p["media_total_mb"] * 1048576 or time.monotonic() + 6 >= reader.end:
            raise _Unavailable("budget")
        self.checksum.update(chunk)
        return super().write(chunk)


class _Reader:
    """每次运行独享一个客户端和事件循环，所有读取受同一时间预算约束。"""

    def __init__(self, ctx, client):
        """初始化本批次的访问预算。"""
        self.ctx = ctx
        self.client = client
        self.params = ctx.params
        self.end = time.monotonic() + self.params["max_runtime_seconds"]
        self.avatars = {}

    async def call(self, method, *args, **kwargs):
        """在请求前检查取消与剩余时间，不将平台返回内容写入日志。"""
        self.ctx.raise_if_cancelled()
        remaining = self.end - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        self.ctx.messaging_stats["rpc_calls"] += 1
        return await asyncio.wait_for(method(*args, **kwargs), min(remaining, 25))

    async def resolve(self):
        """仅按用户名或可见对话中的标记 ID 解析群和频道，不自动加入。

        Returns:
            已验证会话对象，解析提示与预期 ID 冲突时中止。
        """
        target = self.params.get("conversation_id")
        hint = self.params.get("conversation_username")
        if hint:
            chat = await self.call(self.client.get_entity, "@" + hint)
        else:
            dialogs = await self.call(self.client.get_dialogs, limit=100)
            chat = next((d.entity for d in dialogs if str(d.id) == target), None)
        if _kind(chat) not in ("Chat", "Channel") or (target and target != _peer(chat)):
            raise MessageFailure("会话不可解析或 ID 不一致，请核对群、频道及公开用户名")
        return chat

    async def history(self, chat, meta, users, observed):
        """倒序获取有界页。增量积压全部确认后才切换高水位。

        Args:
            chat: 核验过的会话。
            meta: 本轮可见会话资料。
            users: 仅保存实际发言者。
            observed: 观察时间。
        """
        p, previous = self.params, self.ctx.cursor
        incremental = p["telegram_mode"] == "incremental"
        limit = p["max_messages"]
        low = previous.get("low", 0)
        high = previous.get("high")
        before = previous.get("before", 0)
        start, end = p.get("start_time"), p.get("end_time")
        rows = []
        done = False
        initial = incremental and "low" not in previous
        if initial and p.get("incremental_start") != "now":
            raise MessageFailure("增量采集缺少历史基线，请先回补或明确选择从现在开始")
        if not incremental and previous.get("done"):
            self.ctx.next_cursor = previous
            self.ctx.messaging_stats.update(messages=0, exhausted=True)
            return rows
        while len(rows) < limit:
            if rows and self.end - time.monotonic() < 3:
                break
            count = 1 if initial else min(100, limit - len(rows))
            page = await self.call(
                self.client.get_messages, chat, limit=count, offset_id=before, min_id=low,
                offset_date=datetime.fromtimestamp(end, timezone.utc) if end and not before else None,
                wait_time=0,
            )
            if page is None:
                raise MessageFailure("平台未返回有效的历史页，未推进边界")
            if not page:
                done = True
                break
            if high is None:
                high = page[0].id
            if initial:
                done = True
                break
            old = before
            for msg in page:
                if msg.id <= low or (before and msg.id >= before) or msg.id > high:
                    raise MessageFailure("消息分页顺序异常，已停止推进")
                before = msg.id
                stamp = msg.date.timestamp()
                if start is not None and stamp < start:
                    done = True
                    break
                if not end or stamp < end:
                    rows.append(_message(msg, meta, users, observed))
            if before == old:
                raise MessageFailure("未取得新的消息边界")
            if done or len(page) < count or before == low + 1:
                done = True
                break
        cursor = {"low": low, "high": high or 0, "before": before, "done": done}
        if incremental and done:
            cursor = {"low": max(high or 0, low)}
        self.ctx.next_cursor = cursor
        self.ctx.messaging_stats.update(messages=len(rows), exhausted=done, low=low,
                                        high=high or low, before=before)
        return rows

    async def recheck(self, chat, meta, users, observed):
        """只按 SDK 下发的有界 ID 序列复核，不把空消息当成删除证据。

        Args:
            chat: 已核对标记编号的会话。
            meta: 会话资料。
            users: 本页实际发言者资料。
            observed: 本页观察时间。
        """
        ids = self.ctx.selection
        if (len(ids) > self.params["max_messages"] or any(type(i) is not int or i <= 0 for i in ids)
                or ids != sorted(set(ids), reverse=True)):
            raise MessageFailure("复查目标顺序或数量无效")
        rows, checked = [], 0
        for begin in range(0, len(ids), 100):
            if checked and self.end - time.monotonic() < 4:
                break
            batch = ids[begin:begin + 100]
            page = await self.call(self.client.get_messages, chat, ids=batch, wait_time=0)
            if page is None:
                raise MessageFailure("复查未取得有效响应")
            found = set()
            for item in page:
                if not item or _kind(item) == "MessageEmpty":
                    continue
                if item.id not in batch or item.id in found:
                    raise MessageFailure("复查返回的消息与范围不匹配")
                found.add(item.id)
                rows.append(_message(item, meta, users, observed))
            checked += len(batch)
        self.ctx.next_cursor = {"checked": checked}
        self.ctx.messaging_stats.update(messages=len(rows), checked=checked, gaps=checked - len(rows))
        return rows

    async def people(self, chat, full, requested):
        """仅从当前会话可核实的参与者中匹配明确指定的用户。

        Args:
            chat: 已核验的群或频道。
            full: 当前会话完整资料。
            requested: 申请更新资料或补采头像的用户编号集合。
        """
        info = full.full_chat
        if _kind(chat) == "Chat":
            roster = getattr(info, "participants", None)
            if _kind(roster) != "ChatParticipants":
                raise _Unavailable("permission")
            entries, people = roster.participants, full.users
        else:
            if getattr(info, "participants_hidden", False) or not getattr(info, "can_view_participants", False):
                raise _Unavailable("permission")
            page = await self.call(self.client, functions.channels.GetParticipantsRequest(
                channel=chat, filter=types.ChannelParticipantsRecent(), offset=0,
                limit=self.params["max_members"], hash=0,
            ))
            entries, people = page.participants, page.users
        visible = {str(m.user_id) for m in entries if getattr(m, "user_id", None)
                   and not getattr(m, "left", False) and not _kind(m).endswith(("Banned", "Left"))}
        return {str(user.id): user for user in people if _kind(user) == "User"
                and str(user.id) in visible and str(user.id) in requested}

    async def members(self, chat, full, meta, users, observed):
        """按原始人数推进独立名单轮次，显式完整的普通群才标记完整。

        Args:
            chat: 已核验会话对象。
            full: 群或频道资料。
            meta: 会话业务记录。
            users: 当前可见用户快照。
            observed: 本轮采集时刻。
        """
        p = self.params
        previous = self.ctx.cursor
        offset = previous.get("offset", 0)
        limit = p["max_members"]
        admins = p.get("member_filter") == "admins"
        status, reason = "running", ""
        records = {}
        roster_version = None
        try:
            if _kind(chat) == "Chat":
                roster = getattr(full.full_chat, "participants", None)
                if _kind(roster) != "ChatParticipants":
                    self.ctx.messaging_stats["reason"] = "hidden"
                    raise MessageFailure("普通群未开放成员名单")
                roster_version = getattr(roster, "version", None)
                if offset and previous.get("roster_version") != roster_version:
                    offset = 0
                members = roster.participants
                if admins:
                    members = [m for m in members if _kind(m).endswith(("Admin", "Creator"))]
                entries = members[offset:offset + limit]
                people = full.users
                complete = offset + len(entries) >= len(members)
                if complete:
                    count = meta.get("member_count")
                    if (not admins and count is not None and len(members) < count) or (
                        len(members) == 1 and getattr(members[0], "user_id", None) == getattr(self, "me_id", None)
                    ):
                        status, reason = "partial", "incomplete"
                    else:
                        status = "complete"
            else:
                info = full.full_chat
                if getattr(info, "participants_hidden", False) or not getattr(info, "can_view_participants", False):
                    self.ctx.messaging_stats["reason"] = "hidden"
                    raise MessageFailure("当前身份无法查看此成员名单")
                selection = types.ChannelParticipantsAdmins() if admins else types.ChannelParticipantsRecent()
                page = await self.call(self.client, functions.channels.GetParticipantsRequest(
                    channel=chat, filter=selection, offset=offset, limit=limit, hash=0,
                ))
                entries, people = page.participants, page.users
                complete = len(entries) < limit or offset + len(entries) >= page.count
                if complete:
                    status, reason = "partial", "incomplete"
            if len(entries) > limit:
                raise MessageFailure("成员页超过本次预算")
            for item in entries:
                row = _member(item, meta, observed)
                if row and (not admins or row.get("role") in {"owner", "admin"}):
                    records[row["user_id"]] = row
            for person in people:
                uid = str(person.id)
                if uid in records and _kind(person) == "User":
                    users[uid] = _user(person, observed)
            fingerprint = hashlib.sha256(",".join(sorted(records)).encode()).hexdigest()
            trail = [previous.get("fingerprint", ""), *previous.get("previous", "").split(",")]
            if offset and entries and fingerprint in trail:
                self.ctx.messaging_stats["reason"] = "repeated"
                raise MessageFailure("成员名单重复，已停止推进")
            self.ctx.next_cursor = {
                "offset": 0 if complete else offset + len(entries),
                "fingerprint": fingerprint, "coverage": status,
                "scan": previous["scan"] if offset else observed,
            }
            if offset:
                self.ctx.next_cursor["previous"] = ",".join(filter(None, trail[:8]))
            if type(roster_version) is int:
                self.ctx.next_cursor["roster_version"] = roster_version
        except (errors.ChatAdminRequiredError, errors.ChannelPrivateError):
            status, reason = "restricted", "permission"
            self.ctx.next_cursor = {"coverage": status, "offset": 0, "scan": observed}
        if reason:
            self.ctx.next_cursor["reason"] = reason
        self.ctx.messaging_stats.update(members=len(records), coverage=status, member_filter=p.get("member_filter", "all"))
        return list(records.values())

    async def transfer(self, chat, position, stream):
        """只读取原会话的单条消息或当前头像，临时定位只存在本次 RPC 内。

        Args:
            chat: 已核对真实 ID 的会话。
            position: 后端按当前来源授权的文件位置。
            stream: 逐块检查预算的临时接收器。
        """
        if getattr(chat, "noforwards", False):
            raise _Unavailable("protected")
        if position["role"] == "avatar":
            peer = chat
            if uid := position.get("user_id"):
                if uid not in self.params.get("media_user_ids", []):
                    raise MessageFailure("头像用户超出申请范围")
                if not self.avatars:
                    request = (functions.messages.GetFullChatRequest(chat.id) if _kind(chat) == "Chat"
                               else functions.channels.GetFullChannelRequest(chat))
                    full = await self.call(self.client, request)
                    self.avatars = await self.people(chat, full, set(self.params["media_user_ids"]))
                peer = self.avatars.get(uid)
                if not peer or getattr(peer, "min", False) or getattr(peer, "deleted", False):
                    raise _Unavailable("permission")
            photo = getattr(peer, "photo", None)
            if not getattr(photo, "photo_id", None):
                raise _Unavailable("removed")
            if str(photo.photo_id) != position["media_id"]:
                raise _Unavailable("changed")
            location = types.InputPeerPhotoFileLocation(
                peer=utils.get_input_peer(peer, check_hash=False), photo_id=photo.photo_id, big=True,
            )
            method, argument, options = self.client.download_file, location, {"dc_id": photo.dc_id}
        else:
            mid = int(position["message_id"])
            message = await self.call(self.client.get_messages, chat, ids=mid)
            if not message or _kind(message) == "MessageEmpty":
                raise _Unavailable("removed")
            if message.id != mid or _peer(message.peer_id) != self.params["conversation_id"]:
                raise _Unavailable("changed")
            if getattr(message, "noforwards", False):
                raise _Unavailable("protected")
            if getattr(message, "ttl_period", None) or getattr(message.media, "ttl_seconds", None):
                raise _Unavailable("temporary")
            kind, media, _ = _media(message)
            if (len(media) != 1 or media[0]["media_id"] != position["media_id"] or kind != position["type"]
                    or position["size"] is not None and media[0].get("size") != position["size"]):
                raise _Unavailable("changed")
            # 不让库在引用失效时自行换消息，限次重读也要重新校验身份。
            method, argument, options = self.client.download_media, message.media, {}
        remaining = self.end - time.monotonic() - 6
        if remaining <= 0:
            raise _Unavailable("budget")
        self.ctx.raise_if_cancelled()
        self.ctx.messaging_stats["rpc_calls"] += 1
        await asyncio.wait_for(method(argument, file=stream, **options), remaining)
        if not stream.tell() or position["size"] not in (None, stream.tell()):
            raise _Unavailable("integrity")

    async def archive(self, chat, position):
        """先恢复旧意图，再按同一位置下载，所有尝试共用字节和时间预算。"""
        handle = position["handle"]
        result = self.ctx.media("resolve", handle=handle)
        if result["status"] != "pending":
            return result
        stats, p = self.ctx.messaging_stats, self.params
        for turn in range(p["media_retries"] + 1):
            self.ctx.raise_if_cancelled()
            reason = ""
            try:
                size = position["size"] or 0
                if size > p["media_file_mb"] * 1048576:
                    raise _Unavailable("oversize")
                if size + stats["media_bytes"] > p["media_total_mb"] * 1048576 or self.end - time.monotonic() < 8:
                    raise _Unavailable("budget")
                with _MediaBuffer(self) as stream:
                    await self.transfer(chat, position, stream)
                    self.ctx.raise_if_cancelled()
                    result = self.ctx.media("resolve", handle=handle, size=stream.tell(), sha256=stream.checksum.hexdigest())
                    if result["status"] == "allocated":
                        return self.ctx.media("upload", handle=handle, upload_id=result["upload_id"], stream=stream)
                    return result
            except _Unavailable as exc:
                reason = str(exc)
            except (errors.FileReferenceExpiredError, errors.FilerefUpgradeNeededError, errors.FileReferenceInvalidError):
                reason = "reference"
            except (errors.ChannelPrivateError, errors.ChatAdminRequiredError, errors.ChatForwardsRestrictedError):
                reason = "permission"
            except (errors.MessageIdInvalidError, errors.LocationInvalidError):
                reason = "removed"
            except (TimeoutError, OSError):
                reason = "budget" if self.end - time.monotonic() < 8 else "network"
            if reason not in {"network", "reference"} or turn == p["media_retries"]:
                return self.ctx.media("status", handle=handle, reason=reason)
            stats["media_retries"] += 1
            await asyncio.sleep(0.25)

    async def backfill(self, chat):
        """按授权名单顺序处理，每项只输出脱敏结果，不产出消息或文件地址。"""
        stats, p = self.ctx.messaging_stats, self.params
        response = self.ctx.media("candidates")
        positions = response["positions"]
        stats.update(media_selected=len(positions), media_archived=0, media_bytes=0, media_retries=0,
                     media_existing=response["archived"], media_stale=response["stale"],
                     media_excluded=response["ineligible"], media_dry_run=p["media_dry_run"], media_results=[])
        if len(positions) > p["media_limit"]:
            raise MessageFailure("媒体任务超过授权数量")
        for position in positions:
            self.ctx.raise_if_cancelled()
            if p["media_dry_run"]:
                outcome = {"status": "selected"}
            elif self.end - time.monotonic() < 8 or stats["media_bytes"] >= p["media_total_mb"] * 1048576:
                outcome = {"status": "deferred", "reason": "budget"}
            else:
                outcome = await self.archive(chat, position)
            status = outcome["status"]
            if status == "archived":
                stats["media_archived"] += 1
            stats["media_results"].append({
                "message_id": position["message_id"], "role": position["role"], "type": position["type"],
                "status": status, "reason": outcome.get("reason", ""), "size": outcome.get("size") or position["size"],
            })
        return []
    async def read(self):
        """登录后先比对用户身份，核验模式不产生消息。"""
        await self.call(self.client.connect)
        me = await self.call(self.client.get_me)
        if me is None or not await self.call(self.client.is_user_authorized):
            _feedback(self.ctx, "expired")
            raise MessageFailure("Telegram 会话失效，请更新账号专属凭据")
        if getattr(me, "bot", False) or getattr(me, "deleted", False):
            raise MessageFailure("需要有效的 Telegram 普通用户会话")
        self.me_id = me.id
        self.ctx.confirm_identity(str(me.id))
        mode = self.params["telegram_mode"]
        if mode == "verify":
            if self.params.get("conversation_username"):
                chat = await self.resolve()
                self.ctx.messaging_stats.update(conversation_id=_peer(chat),
                                                conversation_type=_conversation(chat, None, "")["conversation_type"])
            return []
        chat = await self.resolve()
        if mode == "media_backfill":
            return await self.backfill(chat)
        observed = _time(datetime.now(timezone.utc))
        full = None
        if mode in {"members", "refresh"} or _kind(chat) == "Channel":
            request = (functions.messages.GetFullChatRequest(chat.id) if _kind(chat) == "Chat"
                       else functions.channels.GetFullChannelRequest(chat))
            try:
                full = await self.call(self.client, request)
            except (errors.ChatAdminRequiredError, errors.ChannelPrivateError):
                if mode != "members":
                    raise
                self.ctx.messaging_stats["reason"] = "permission"
        meta = _conversation(chat, getattr(full, "full_chat", None), observed)
        users = {}
        output = [dict(kind="message", payload=meta)]
        if mode in {"history", "incremental", "recheck"}:
            read = self.recheck if mode == "recheck" else self.history
            messages = await read(chat, meta, users, observed)
            output.extend(dict(kind="message", payload=msg) for msg in messages)
        elif mode == "members":
            try:
                if not full:
                    raise MessageFailure("名单不可见")
                members = await self.members(chat, full, meta, users, observed)
            except MessageFailure:
                reason = self.ctx.messaging_stats.get("reason")
                if reason not in {"hidden", "permission"}:
                    raise
                self.ctx.next_cursor = {"coverage": "restricted", "reason": reason, "offset": 0, "scan": observed}
                self.ctx.messaging_stats.update(members=0, coverage="restricted")
                members = []
            output.extend(dict(kind="membership", payload=m) for m in members)
        elif mode == "refresh":
            requested = set(self.params.get("user_ids", []))
            if requested:
                try:
                    people = await self.people(chat, full, requested)
                except _Unavailable:
                    self.ctx.messaging_stats["reason"] = "hidden"
                    raise MessageFailure("此会话无法核实指定用户的成员身份") from None
                users.update({uid: _user(user, observed) for uid, user in people.items()})
                self.ctx.messaging_stats["unresolved_users"] = len(requested.difference(users))
            if self.params.get("refresh_pins"):
                pins = await self.call(self.client.get_messages, chat, filter=types.InputMessagesFilterPinned(),
                                       limit=10, wait_time=0)
                cid = meta["conversation_id"]
                keys = [f"telegram:{cid}:{m.id}" for m in pins if m and m.id > 0 and _peer(m.peer_id) == cid]
                if len(keys) == len(pins) and len(set(keys)) == len(keys):
                    meta["pinned_message_ids"] = keys
                    meta["pins_complete"] = getattr(pins, "total", None) == len(keys)
            self.ctx.next_cursor = {"refreshed_at": observed}
            if requested.difference(users):
                self.ctx.next_cursor["reason"] = "unresolved"
        else:
            raise MessageFailure("未知 Telegram 采集模式")
        output.extend(dict(kind="user", payload=user) for user in users.values())
        self.ctx.messaging_stats["users"] = len(users)
        return output


def _feedback(ctx, status, **kwargs):
    """只上报可证实的账号事实，反馈失败不触发再次访问平台。"""
    if status != "success":
        ctx.messaging_stats["reason"] = status
    try:
        ctx.report_account_status(status, **kwargs)
    except (ComponentCancelled, ComponentTimedOut):
        raise
    except Exception:
        ctx.messaging_stats["feedback_failed"] = True
        if status != "success":
            raise MessageFailure("Telegram 账号状态反馈未确认，请在运行中心核对") from None


async def _online(ctx, account):
    """用账号内同一组凭据恢复会话，只经固定出口读取，退出时不注销持有人。

    Args:
        ctx: 受限的采集上下文。
        account: 账号专属凭据，不从平台组回退取值。
    """
    for name in ("api_id", "api_hash", "session"):
        if not isinstance(account.get(name), str) or not account[name].strip():
            raise MessageFailure(f"Telegram 账号缺少 {name}，请补全账号专属凭据")
    try:
        if not re.fullmatch("[1-9][0-9]{0,9}", account["api_id"]) or not re.fullmatch("[0-9a-fA-F]{32}", account["api_hash"]):
            raise ValueError
        session = StringSession(account["session"])
        if not session.auth_key or session.save() != account["session"] or session.dc_id not in range(1, 6):
            raise ValueError
    except Exception:
        raise MessageFailure("Telegram 账号的应用参数或 StringSession 格式无效") from None
    # 外部库异常可能带有原始请求，任务日志只保留固定分类。
    logger = logging.getLogger("csi.telegram.transport")
    logger.setLevel(logging.CRITICAL + 1)
    client = TelegramClient(
        session, int(account["api_id"]), account["api_hash"], proxy=ctx.proxy,
        receive_updates=False, timeout=12, connection_retries=1, request_retries=0,
        auto_reconnect=False, flood_sleep_threshold=0, raise_last_call_error=True, base_logger=logger,
    )
    try:
        reader = _Reader(ctx, client)
        result = await reader.read()
    except errors.FloodWaitError as exc:
        _feedback(ctx, "limited", retry_after=max(1, min(31536000, exc.seconds)))
        raise MessageFailure("Telegram 要求等待，已反馈账号冷却时间") from None
    except (errors.UserDeactivatedBanError, errors.UserDeactivatedError):
        _feedback(ctx, "banned")
        raise MessageFailure("Telegram 账号已被停用") from None
    except (errors.SessionRevokedError, errors.SessionExpiredError, errors.AuthKeyUnregisteredError, errors.AuthKeyDuplicatedError):
        _feedback(ctx, "expired")
        raise MessageFailure("Telegram 会话已失效，请更新账号专属凭据") from None
    except (errors.ChatAdminRequiredError, errors.ChannelPrivateError, errors.UsernameNotOccupiedError, errors.UsernameInvalidError):
        ctx.messaging_stats["reason"] = "permission"
        raise MessageFailure("群、频道或名单不可访问，请检查目标和当前身份权限") from None
    except (errors.FrozenMethodInvalidError, errors.FrozenParticipantMissingError):
        _feedback(ctx, "risk")
        raise MessageFailure("Telegram 明确限制当前账号操作，请核对账号状态") from None
    except (TimeoutError, OSError) as exc:
        if (ctx.proxy and isinstance(exc, ConnectionError)
                and str(exc.strerror or "").startswith(f"Could not connect to proxy {ctx.proxy[1]}:{ctx.proxy[2]} ")):
            _feedback(ctx, "proxy")
        else:
            ctx.messaging_stats["reason"] = "network"
        raise MessageFailure("Telegram 连接或读取超时，请检查固定代理和运行预算") from None
    except errors.RPCError as exc:
        if str(getattr(exc, "message", "")).startswith("RECAPTCHA_CHECK_"):
            _feedback(ctx, "captcha")
            raise MessageFailure("Telegram 需要人工验证，已停止采集") from None
        ctx.messaging_stats["reason"] = "rpc"
        raise MessageFailure("Telegram 未完成本次请求，请检查应用配置和会话访问范围") from None
    finally:
        await asyncio.wait_for(client.disconnect(), 8)
    _feedback(ctx, "success")
    return result


def collect(ctx):
    """按本轮预算产出一个完整业务页，离线样例不读取凭据或连接平台。

    Args:
        ctx: 通过 SDK 创建的单站点上下文。
    """
    if ctx.offline:
        if ctx.params.get("telegram_mode") == "media_backfill":
            raise MessageFailure("离线审核不能申请媒体上传")
        data = json.loads(json.dumps(ctx._samples), object_hook=lambda obj: SimpleNamespace(**obj))
        meta = _conversation(data.chat, getattr(data, "full", None), data.observed)
        users = {}
        yield {"kind": "message", "payload": meta}
        for entry in data.messages:
            yield {"kind": "message", "payload": _message(entry, meta, users, data.observed)}
        for member in getattr(data, "participants", []):
            if relation := _member(member, meta, data.observed):
                yield {"kind": "membership", "payload": relation}
        for user in users.values():
            yield {"kind": "user", "payload": user}
        ctx.next_cursor = {"done": True}
        return
    if ctx.params.get("telegram_mode") == "media_backfill" and (
        not ctx.params.get("media_enabled") or not callable(getattr(ctx, "media", None))
    ):
        raise MessageFailure("请先启用已验收的媒体补采能力")
    if not ctx.has_credentials:
        raise MessageFailure("请为 Telegram 节点绑定已授权使用凭据的账号")
    try:
        account = ctx.get_credentials()["account"]
        results = asyncio.run(_online(ctx, account))
    except ComponentFailure:
        raise
    except Exception:
        raise MessageFailure("Telegram 采集未完成，请核对账号、运行版本及同步状态") from None
    yield from results
