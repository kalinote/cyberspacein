"""Telegram 离线协议、分页与权限测试，不使用真实账号或网络。"""

import asyncio
import json
import os
import unittest
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from telethon import errors, types

from csi_base_component_sdk import ComponentFailure
from csi_base_component_sdk.collector import validate_manifest
from csi_base_component_sdk.collector.main import run
from csi_base_component_sdk.messaging import MessageFailure, collect_page, part_digest, validate_part
from telegram import collector as tg

ROOT = Path(__file__).parent
CHAT = "-1000000000456"


class TelegramTests(unittest.TestCase):
    def setUp(self):
        """准备同一群内两条合成消息，普通用户凭据由测试替身提供。"""
        sample = json.loads((ROOT / "samples/telegram.json").read_bytes())
        self.config = sample["config"]
        self.sample = self.config["samples"]["telegram"]
        self.site = MagicMock(offline=False, has_credentials=True, cursor={}, messaging_stats={"rpc_calls": 0})
        self.site.params = {**self.config, "max_messages": 3, "max_members": 2}
        self.client = AsyncMock()
        self.chat = SimpleNamespace(_="Channel", title="合成频道", id=456, broadcast=True, username="sample")
        self.client.get_entity.return_value = self.chat
        self.client.get_me.return_value = SimpleNamespace(id=9, bot=False, deleted=False)
        self.client.is_user_authorized.return_value = True
        self.client.disconnect.return_value = None
        self.site.proxy = ("http", "127.0.0.1", 7890)
        self.site.params["conversation_username"] = "sample"
        self.site.get_credentials.return_value = {
            "account": {"api_id": "1", "api_hash": "a" * 32, "session": "synthetic"},
            "application": {"api_id": "99", "api_hash": "b" * 32},
        }
        self.meta = tg._conversation(self.chat, None, self.sample["observed"])

    def page(self, *numbers):
        """生成带真实 Telethon 消息类型的有序单页。"""
        return [types.Message(id=n, peer_id=types.PeerChannel(456), message=str(n), post=True,
                              date=datetime.fromtimestamp(1767225600, timezone.utc)) for n in numbers]

    def read_history(self):
        """按最近游标调用分页并保留下轮边界。"""
        reader = tg._Reader(self.site, self.client)
        rows = asyncio.run(reader.history(self.chat, self.meta, {}, self.sample["observed"]))
        self.site.cursor = self.site.next_cursor
        return [row["sequence"] for row in rows]

    def online(self):
        """模拟平台会话和代理，禁止真实连接。"""
        with patch.object(tg, "StringSession") as session, patch.object(tg, "TelegramClient") as constructor:
            session.return_value.dc_id = 2
            session.return_value.save.return_value = "synthetic"
            constructor.return_value = self.client
            result = list(tg.collect(self.site))
            self.assertEqual(constructor.call_args.args[1:], (1, "a" * 32))
            self.assertEqual(constructor.call_args.kwargs["proxy"], self.site.proxy)
            return result

    def test_protocol_offline(self):
        """离线试跑无请求、无账号读取、不可投递业务队列。"""
        manifest = json.loads((ROOT / "telegram/manifest.json").read_bytes())
        validate_manifest(manifest)
        for key, value in (("runtime", "rules"), ("spec_version", "1.3"), ("id", "other")):
            with self.assertRaises(ValueError):
                validate_manifest({**manifest, key: value})
        ctx = MagicMock(config=self.config, inputs={}, outputs={})
        ctx.get_config.side_effect = self.config.get
        with patch.dict(os.environ, CSI_COLLECTOR_PATHS=json.dumps({"telegram": str(ROOT / "telegram")}),
                        CSI_COLLECTOR_OFFLINE="1"):
            summary = run(ctx)
            self.assertEqual(summary["item_counts"]["telegram"], 5)
            self.assertEqual(summary["request_stats"]["telegram"]["sent"], 0)
            self.assertEqual(summary["telegram"]["rpc_calls"], 0)
            ctx._credential_reader.assert_not_called()
            ctx.message_batch.assert_not_called()
            ctx.inputs = {"output": {"type": "value", "value": "bad.txt"}}
            with self.assertRaises(ComponentFailure):
                run(ctx)

    def test_file_emoji_reply_and_sender(self):
        """纯文件无公开链接可保留，UTF-16 表情范围和直接回复不混同话题。"""
        self.site.offline = True
        self.site._samples = self.sample
        parts = list(collect_page(MagicMock(), self.site, tg))
        profile, file, text, member, user = [item["payload"] for item in parts]
        self.assertNotIn("url", profile)
        self.assertEqual(file["sender_id"], user["user_id"])
        self.assertEqual(file["reply_to"]["source_id"], f"telegram:{CHAT}:104")
        self.assertEqual(file["thread_id"], "102")
        self.assertEqual(file["media_resources"][0]["file_name"], "合成示例.pdf")
        self.assertEqual(text["content_blocks"][0]["text"], "📎")
        self.assertEqual(member["role"], "admin")
        self.assertEqual(user["display_name"], "示例用户")
        with self.assertRaises(ValueError):
            validate_part(parts[1], "-456")

    def test_group_id_and_forwarded_channel(self):
        """相同裸编号的群与频道保持不同来源，签名不推断个人账号。"""
        item = self.page(106)[0]
        item.post_author = "署名"
        item.reply_to = types.MessageReplyHeader(reply_to_msg_id=9, reply_to_peer_id=types.PeerChat(456))
        users = {}
        msg = tg._message(item, self.meta, users, self.sample["observed"])
        self.assertEqual(msg["sender_id"], CHAT)
        self.assertEqual(msg["sender_type"], "channel")
        self.assertEqual(msg["sender_signature"], "署名")
        self.assertEqual(msg["reply_to"]["source_id"], "telegram:-456:9")
        self.assertFalse(users)

    def test_backfill_then_catch_up(self):
        """首批上界必须包含，追新积压分轮读完前不能跳到新高位。"""
        self.client.get_messages.side_effect = [
            self.page(106, 105, 104), self.page(103), self.page(112, 111, 110), self.page(109, 108),
        ]
        self.assertEqual(self.read_history(), [106, 105, 104])
        self.assertEqual(self.read_history(), [103])
        self.assertEqual(self.client.get_messages.call_args.kwargs["offset_id"], 104)
        self.assertEqual(self.site.cursor["high"], 106)
        self.site.params["telegram_mode"] = "incremental"
        self.site.cursor = {"low": 106}
        self.assertEqual(self.read_history(), [112, 111, 110])
        self.assertEqual(self.site.cursor["low"], 106)
        self.assertEqual(self.read_history(), [109, 108])
        self.assertEqual(self.client.get_messages.call_args.kwargs["offset_id"], 110)
        self.assertEqual(self.site.cursor, {"low": 112})

    def test_explicit_incremental_start_and_budget(self):
        """无基线时明确从现在开始，只取一条建立边界。"""
        self.site.params["telegram_mode"] = "incremental"
        with self.assertRaises(MessageFailure):
            self.read_history()
        self.site.params["incremental_start"] = "now"
        self.client.get_messages.return_value = self.page(112)
        self.assertEqual(self.read_history(), [])
        self.assertEqual(self.site.cursor, {"low": 112})
        self.assertEqual(self.client.get_messages.call_args.kwargs["limit"], 1)

    def test_only_verify(self):
        """核验仅返回公开目标的会话编号，未发消息或读取历史。"""
        self.site.params["telegram_mode"] = "verify"
        self.assertEqual(self.online(), [])
        self.site.confirm_identity.assert_called_once_with("9")
        self.site.report_account_status.assert_called_once_with("success")
        self.client.get_messages.assert_not_awaited()
        self.client.disconnect.assert_awaited_once()
        self.assertEqual(self.site.messaging_stats["conversation_id"], CHAT)

    def test_expired_and_flood_wait(self):
        """仅平台明确的账号事件上报账号系统。"""
        self.client.get_me.side_effect = [errors.FloodWaitError(None, capture=17), errors.AuthKeyUnregisteredError(None)]
        with self.assertRaises(MessageFailure):
            self.online()
        self.site.report_account_status.assert_called_once_with("limited", retry_after=17)
        with self.assertRaises(MessageFailure):
            self.online()
        self.site.report_account_status.assert_called_with("expired")
        self.assertEqual(self.client.disconnect.await_count, 2)

    def test_credentials_must_be_complete(self):
        """不从平台组补全凭据。"""
        del self.site.get_credentials.return_value["account"]["api_hash"]
        with self.assertRaisesRegex(MessageFailure, "api_hash"):
            self.online()
        self.client.connect.assert_not_awaited()

    def test_identity_mismatch_blocks_read(self):
        """身份不符时在解析会话之前停止，并断开客户端。"""
        self.site.confirm_identity.side_effect = MessageFailure("身份不符")
        with self.assertRaises(MessageFailure):
            self.online()
        self.client.get_entity.assert_not_awaited()
        self.client.disconnect.assert_awaited_once()
        self.site.report_account_status.assert_not_called()

    def test_wrong_conversation_blocks_history(self):
        """公开用户名解析到不同的频道时拒绝续跑。"""
        self.site.params["conversation_id"] = "-456"
        with self.assertRaises(MessageFailure):
            self.online()
        self.client.get_messages.assert_not_called()
        self.site.report_account_status.assert_not_called()

    def test_member_permissions_and_offsets(self):
        """名单隐藏时不请求，普通群用原始名单长度推进，不把缺席当退群。"""
        reader = tg._Reader(self.site, self.client)
        info = SimpleNamespace(participants_hidden=True)
        with self.assertRaises(MessageFailure):
            asyncio.run(reader.members(self.chat, SimpleNamespace(full_chat=info), self.meta, {}, self.sample["observed"]))
        self.client.assert_not_called()
        group = SimpleNamespace(_="Chat", id=456)
        people = [SimpleNamespace(_="ChatParticipant", user_id=i) for i in [1, 2, 3]]
        info.participants = SimpleNamespace(_="ChatParticipants", participants=people)
        page = SimpleNamespace(full_chat=info, users=[])
        rows = asyncio.run(reader.members(group, page, {"conversation_id": "-456"}, {}, self.sample["observed"]))
        self.assertEqual(len(rows), 2)
        self.assertEqual(self.site.next_cursor["offset"], 2)
        self.site.cursor = self.site.next_cursor
        rows = asyncio.run(reader.members(group, page, {"conversation_id": "-456"}, {}, self.sample["observed"]))
        self.assertEqual(rows[0]["user_id"], "3")
        self.assertEqual(self.site.next_cursor["coverage"], "complete")

    def test_group_members_and_refresh_use_visible_participants(self):
        """普通群仅为明确的参与者建关系，刷新不附带名单中的无关用户。"""
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        chat = types.Chat(id=456, title="合成群", photo=types.ChatPhotoEmpty(),
                          participants_count=2, date=now, version=1)
        roster = types.ChatParticipants(chat_id=456, participants=[
            types.ChatParticipantCreator(user_id=1), types.ChatParticipant(user_id=2, inviter_id=1, date=now),
        ], version=1)
        self.client.return_value = types.messages.ChatFull(
            full_chat=types.ChatFull(id=456, about="合成公告", participants=roster, notify_settings=types.PeerNotifySettings()),
            users=[types.User(id=1, first_name="群主"), types.User(id=2, first_name="成员", phone="000", access_hash=100),
                   types.User(id=3, first_name="无关用户")], chats=[chat],
        )
        self.site.params.update(telegram_mode="members", conversation_id="-456", conversation_username=None)
        self.client.get_dialogs.return_value = [SimpleNamespace(id=-456, entity=chat)]
        rows = self.online()
        self.assertEqual(rows[0]["payload"]["conversation_type"], "group")
        self.assertEqual([r["payload"]["role"] for r in rows if r["kind"] == "membership"], ["owner", "member"])
        self.assertEqual(self.site.messaging_stats["coverage"], "complete")
        self.assertEqual({r["payload"]["user_id"] for r in rows if r["kind"] == "user"}, {"1", "2"})
        self.assertNotIn("phone", json.dumps(rows))
        self.assertNotIn("access_hash", json.dumps(rows))
        self.site.params.update(telegram_mode="refresh", user_ids=["2", "3"])
        profile, user = self.online()
        self.assertEqual(profile["payload"]["clean_content"], "合成公告")
        self.assertEqual(user["payload"]["user_id"], "2")
        self.assertEqual(self.site.messaging_stats["unresolved_users"], 1)
        self.client.get_messages.assert_not_called()
        self.client.get_participants.assert_not_called()

    def test_supergroup_admin_scope_and_repeated_pages(self):
        """超级群的管理员范围不能被标成完整名单，重复返回同一页时停止。"""
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.site.params.update(telegram_mode="members", member_filter="admins")
        chat = types.Channel(id=456, title="合成超级群", photo=types.ChatPhotoEmpty(), date=now, megagroup=True)
        full = SimpleNamespace(full_chat=SimpleNamespace(can_view_participants=True, participants_hidden=False))
        admins = types.channels.ChannelParticipants(count=3, participants=[
            types.ChannelParticipantCreator(user_id=4, admin_rights=types.ChatAdminRights()),
            types.ChannelParticipantAdmin(user_id=5, promoted_by=4, date=now, admin_rights=types.ChatAdminRights()),
        ], users=[types.User(id=4), types.User(id=5), types.User(id=6)], chats=[])
        self.client.get_entity.return_value = chat
        self.client.side_effect = [
            full, admins, full, admins,
            full, types.channels.ChannelParticipants(count=3, participants=[], users=[], chats=[]),
        ]
        rows = self.online()
        self.assertEqual(rows[0]["payload"]["conversation_type"], "supergroup")
        self.assertEqual([r["payload"]["role"] for r in rows if r["kind"] == "membership"], ["owner", "admin"])
        self.assertEqual(self.site.messaging_stats["users"], 2)
        self.assertIsInstance(self.client.await_args.args[0].filter, types.ChannelParticipantsAdmins)
        self.assertEqual(self.site.next_cursor["coverage"], "running")
        self.site.cursor = self.site.next_cursor
        with self.assertRaisesRegex(MessageFailure, "名单重复"):
            self.online()
        self.assertEqual(self.client.await_args.args[0].offset, 2)
        self.assertEqual(len(self.online()), 1)
        self.assertEqual(self.site.next_cursor["coverage"], "partial")
        self.assertEqual(self.site.next_cursor["offset"], 0)

    def test_time_window_and_same_second_messages(self):
        """消息时间窗左闭右开，同秒以数字序号排序，越过下界停止。"""
        self.site.params.update(all_history=False, start_time=1767225600, end_time=1767225601, max_messages=4)
        page = self.page(105, 104, 103, 102)
        page[0].date = datetime.fromtimestamp(1767225601, timezone.utc)
        page[-1].date = datetime.fromtimestamp(1767225599, timezone.utc)
        self.client.get_messages.return_value = page
        self.assertEqual(self.read_history(), [104, 103])
        self.assertTrue(self.site.cursor["done"])
        self.assertEqual(self.read_history(), [])
        self.client.get_messages.assert_awaited_once()

    def test_voice_metadata_and_service_event(self):
        """语音不含可下载的临时标识，服务消息不会推断成员关系。"""
        item = self.page(115)[0]
        item.message = ""
        item.media = types.MessageMediaDocument(document=types.Document(
            id=78, access_hash=1234, file_reference=b"temporary", date=item.date, mime_type="audio/ogg",
            size=506, dc_id=2, attributes=[types.DocumentAttributeAudio(duration=2, voice=True)],
        ))
        voice = tg._message(item, self.meta, {}, self.sample["observed"])
        self.assertEqual(voice["message_type"], "voice")
        self.assertEqual(voice["media_resources"], [
            dict(media_id="78", type="voice", role="attachment", size=506, mime_type="audio/ogg"),
        ])
        item.media = None
        item.action = types.MessageActionChatAddUser(users=[4, 5])
        service = tg._message(item, self.meta, {}, self.sample["observed"])
        self.assertEqual(service["message_type"], "service")
        self.assertNotIn("users", service)
        self.assertFalse(service["media_resources"])

    def prepare_media(self, *, kinds=None):
        """准备可断言下载次数、传输量和单位置结果的测试通道。"""
        kinds = kinds or ["image"]
        self.site.params.update(telegram_mode="media_backfill", media_enabled=True, media_dry_run=False,
                                media_file_mb=1, media_total_mb=2, media_limit=10, media_retries=1)
        self.positions = []
        self.entries = {}
        self.downloads = []
        for mid, kind in enumerate(kinds, 1):
            position = dict(handle=str(mid), message_id=str(mid), media_id=str(mid), role="attachment",
                            type=kind, size=4 if kind != "image" else None)
            item = self.page(mid)[0]
            if kind == "image":
                item.media = types.MessageMediaPhoto(photo=types.PhotoEmpty(id=mid))
            else:
                attrs = []
                if kind in ("audio", "voice"):
                    attrs = [types.DocumentAttributeAudio(duration=1, voice=kind == "voice")]
                if kind == "video":
                    attrs = [types.DocumentAttributeVideo(duration=1, w=4, h=3)]
                item.media = types.MessageMediaDocument(document=types.Document(
                    id=mid, access_hash=9876, file_reference=b"temporary", date=item.date, mime_type="audio/ogg",
                    size=4, dc_id=2, attributes=attrs,
                ))
            self.entries[mid] = item
            self.positions.append(position)
        self.client.get_messages.side_effect = lambda chat, ids: self.entries.get(ids)

        async def transfer(media, file, **kwargs):
            """模拟两次分块回调。"""
            file.write(b"ab")
            file.write(b"cd")

        def media(operation, **item):
            """只允许最少的授权句柄和结果。"""
            if operation == "candidates":
                return dict(positions=self.positions, archived=0, stale=0, ineligible=0)
            if operation == "resolve":
                return {"status": "allocated", "upload_id": "once"} if "size" in item else {"status": "pending"}
            if operation == "upload":
                self.downloads.append(item["stream"].getvalue())
                return {"status": "archived", "size": 4}
            return {"status": "failed", "reason": item["reason"]}

        self.client.download_media.side_effect = transfer
        self.client.download_file.side_effect = transfer
        self.site.media.side_effect = media

    def test_media_files(self):
        """五种类型分别绑定原消息，统计不泄露文件定位或凭据。"""
        self.prepare_media(kinds=["image", "audio", "voice", "video", "file"])
        self.assertEqual(self.online(), [])
        self.assertEqual(self.downloads, [b"abcd"] * 5)
        stats = self.site.messaging_stats
        self.assertEqual((stats["media_archived"], stats["media_bytes"]), (5, 20))
        for hidden in ("temporary", "access_hash", "upload_id", "media_id", "handle", "file_reference"):
            self.assertNotIn(hidden, json.dumps(stats))
        self.client.get_participants.assert_not_called()

    def test_avatar_and_preview_only(self):
        """头像用原会话的指定照片，预演不调用下载或消息列表。"""
        self.prepare_media()
        self.positions[0].update(role="avatar", message_id=None)
        self.chat.photo = SimpleNamespace(photo_id=1, dc_id=2)
        self.site.params["media_dry_run"] = True
        self.online()
        self.client.download_file.assert_not_called()
        self.site.params["media_dry_run"] = False
        with patch.object(tg.utils, "get_input_peer", return_value=types.InputPeerChannel(456, 2)):
            self.online()
        self.assertEqual(self.downloads, [b"abcd"])
        self.client.get_messages.assert_not_called()
        self.chat.photo.photo_id = 3
        self.online()
        self.assertEqual(self.site.messaging_stats["media_results"][0]["reason"], "changed")
        self.assertEqual(len(self.downloads), 1)

    def test_visible_user_avatar(self):
        """指定用户头像只按当前可见名单和当前头像编号下载，不展开其他用户。"""
        self.prepare_media()
        self.positions[0].update(role="avatar", message_id=None, user_id="7")
        self.site.params.update(media_user_ids=["7"])
        full = SimpleNamespace(full_chat=SimpleNamespace(can_view_participants=True))
        participant = types.ChannelParticipant(user_id=7, date=datetime.now(timezone.utc))
        person = types.User(id=7, access_hash=987, photo=types.UserProfilePhoto(photo_id=1, dc_id=2))
        visible = types.channels.ChannelParticipants(count=1, participants=[participant], users=[person], chats=[])
        hidden = SimpleNamespace(full_chat=SimpleNamespace(participants_hidden=True))
        self.client.side_effect = [full, visible, hidden, full, visible]
        self.online()
        self.assertEqual(self.downloads, [b"abcd"])
        self.assertEqual(self.client.download_file.await_args.args[0].peer.user_id, 7)
        self.online()
        self.assertEqual(self.site.messaging_stats["media_results"][0]["reason"], "permission")
        person.photo.photo_id = 2
        self.online()
        self.assertEqual(self.site.messaging_stats["media_results"][0]["reason"], "changed")
        self.client.get_messages.assert_not_called()
        self.client.download_file.assert_awaited_once()

    def test_media_rejections(self):
        """保护、过期、身份错位和已知大小超限不发起下载。"""
        self.prepare_media(kinds=["image"] * 6)
        self.entries[1].noforwards = True
        self.entries[2].media.ttl_seconds = 5
        self.entries[3].media.photo.id = 22
        self.entries[4].peer_id = types.PeerChannel(500)
        self.entries.pop(5)
        self.positions[-1]["size"] = 3 * 1048576
        self.online()
        self.assertEqual([p["reason"] for p in self.site.messaging_stats["media_results"]],
                         ["protected", "temporary", "changed", "changed", "removed", "oversize"])
        self.client.download_media.assert_not_called()

    def test_media_network_and_budget(self):
        """失效后重查同一位置，未知长度和每次重试均受实际预算约束。"""
        self.prepare_media(kinds=["image", "image"])
        attempts = []

        async def interrupted(media, file):
            """首轮引用失效，之后分块读取到总量边界。"""
            attempts.append(1)
            file.write(b"x" * 1048576)
            if len(attempts) == 1:
                raise errors.FileReferenceExpiredError(None)

        self.client.download_media.side_effect = interrupted
        self.online()
        self.assertEqual(len(self.downloads), 1)
        self.assertEqual(self.site.messaging_stats["media_retries"], 1)
        self.assertEqual(self.site.messaging_stats["media_bytes"], 2097152)
        self.assertEqual(self.site.messaging_stats["media_results"][-1]["reason"], "budget")
        self.assertEqual(self.client.get_messages.await_count, 2)
        self.prepare_media()
        self.client.download_media.side_effect = lambda media, file: file.write(b"x" * 1048577)
        self.online()
        self.assertEqual(self.site.messaging_stats["media_results"][0]["reason"], "oversize")
        self.client.download_media.side_effect = OSError()
        self.online()
        self.assertEqual(self.site.messaging_stats["media_results"][0]["reason"], "network")
        self.assertFalse(self.downloads)

    def test_media_wait_and_cancel(self):
        """平台限流中止后续位置，取消不上传半个文件。"""
        self.prepare_media()
        self.client.download_media.side_effect = errors.FloodWaitError(None, capture=22)
        with self.assertRaises(MessageFailure):
            self.online()
        self.site.report_account_status.assert_called_with("limited", retry_after=22)
        self.site.raise_if_cancelled.side_effect = ComponentFailure("已取消")
        with self.assertRaises(ComponentFailure):
            self.online()
        self.assertFalse(self.downloads)

    def test_media_zero_output_and_lease(self):
        """专用文件模式只开关租约，不提交消息，不允许重放旧页或缺少文件授权。"""
        self.prepare_media()
        ctx = MagicMock()
        ctx.files.operations = {"candidates", "receipts"}
        ctx.message_batch.side_effect = [{"media": True}, {}]
        self.site.messaging_stats["verified"] = True
        module = SimpleNamespace(collect=lambda site: [])
        self.assertEqual(list(collect_page(ctx, self.site, module)), [])
        self.assertEqual([c.args[0] for c in ctx.message_batch.mock_calls], ["open", "close"])
        ctx.message_batch.side_effect = [{"pending": [{"page": "old"}]}, {}]
        with self.assertRaises(MessageFailure):
            list(collect_page(ctx, self.site, module))
        ctx.files.operations = set()
        with self.assertRaises(MessageFailure):
            list(collect_page(ctx, self.site, module))

    def test_incremental_106_through_113(self):
        """同一轮内新来 113 不覆盖仍未读完的 107 至 109，空页不回退。"""
        self.client.get_messages.side_effect = [
            self.page(106, 105, 104), self.page(112, 111, 110), self.page(109, 108, 107), self.page(113), [], None,
        ]
        self.assertEqual(self.read_history(), [106, 105, 104])
        self.assertEqual(self.site.cursor["before"], 104)
        self.site.params["telegram_mode"] = "incremental"
        self.site.cursor = {"low": 106}
        self.assertEqual(self.read_history(), [112, 111, 110])
        self.assertEqual(self.site.cursor, {"low": 106, "high": 112, "before": 110, "done": False})
        self.assertEqual(self.read_history(), [109, 108, 107])
        self.assertEqual(self.site.cursor, {"low": 112})
        self.assertEqual(self.read_history(), [113])
        self.assertEqual(self.read_history(), [])
        self.assertEqual(self.site.cursor, {"low": 113})
        with self.assertRaises(MessageFailure):
            self.read_history()
        self.assertEqual(self.site.cursor, {"low": 113})

    def test_recheck_only_frozen_ids(self):
        """独立复查只读已分配列表，空项不转为删除命令，混入其他消息则中止。"""
        self.site.params.update(telegram_mode="recheck")
        self.site.selection = [106, 104, 102]
        self.client.return_value = SimpleNamespace(full_chat=SimpleNamespace())
        self.client.get_messages.return_value = [*self.page(106), None, types.MessageEmpty(id=102, peer_id=types.PeerChannel(456))]
        meta, item = self.online()
        self.assertEqual(meta["payload"]["record_type"], "conversation")
        self.assertEqual(item["payload"]["sequence"], 106)
        self.assertEqual(self.site.next_cursor, {"checked": 3})
        self.assertEqual(self.site.messaging_stats["gaps"], 2)
        self.assertEqual(self.client.get_messages.call_args.kwargs["ids"], [106, 104, 102])
        self.client.get_messages.return_value = self.page(107)
        with self.assertRaises(MessageFailure):
            self.online()
        self.site.selection = []
        self.client.get_messages.reset_mock()
        self.assertEqual(len(self.online()), 1)
        self.client.get_messages.assert_not_called()

    def test_pins_migration_and_guest_identity(self):
        """核对多条置顶与迁移线索，不将简介或频道署名当成公告或个人。"""
        self.site.params.update(telegram_mode="refresh", refresh_pins=True)
        self.client.return_value = SimpleNamespace(full_chat=SimpleNamespace(
            about="群简介", migrated_from_chat_id=77, linked_chat_id=88, participants_count=0, pinned_msg_id=12))
        self.client.get_messages.return_value = self.page(12, 4)
        meta = self.online()[0]["payload"]
        self.assertIsInstance(self.client.get_messages.call_args.kwargs["filter"], types.InputMessagesFilterPinned)
        self.assertEqual(meta["pinned_message_ids"], [f"telegram:{CHAT}:12", f"telegram:{CHAT}:4"])
        self.assertEqual(meta["member_count"], 0)
        self.assertEqual(meta["migrated_from_conversation_id"], "-77")
        self.assertEqual(meta["linked_conversation_id"], "-1000000000088")
        self.assertNotIn("announcement", meta)
        chat = SimpleNamespace(_="Chat", id=77, title="旧群", migrated_to=types.InputChannel(456, 123))
        self.assertEqual(tg._conversation(chat, None, self.sample["observed"])["migrated_to_conversation_id"], CHAT)
        post, = self.page(15)
        post.post_author = "署名"
        post.reply_to = types.MessageReplyHeader(reply_to_msg_id=12, forum_topic=True)
        people = {}
        row = tg._message(post, meta, people, self.sample["observed"])
        self.assertEqual((row["thread_id"], row["sender_type"], people), ("12", "channel", {}))

    def test_restricted_and_participant_evidence(self):
        """隐藏和拒绝读取不会触发站点访问丢失，禁言、退群和无依据对象分开处理。"""
        self.site.params.update(telegram_mode="members", member_filter="all")
        self.client.side_effect = [
            SimpleNamespace(full_chat=SimpleNamespace(participants_hidden=True)), errors.ChatAdminRequiredError(None),
        ]
        for reason in ("hidden", "permission"):
            self.assertEqual(len(self.online()), 1)
            self.assertEqual(self.site.next_cursor["coverage"], "restricted")
            self.assertEqual(self.site.next_cursor["reason"], reason)
        self.assertEqual(self.client.await_count, 2)
        self.assertNotIn("denied", [c.args[0] for c in self.site.report_account_status.call_args_list])
        observed = self.sample["observed"]
        member = SimpleNamespace(_="ChannelParticipantBanned", peer=types.PeerUser(7),
                                 banned_rights=SimpleNamespace(view_messages=False))
        self.assertEqual(tg._member(member, self.meta, observed)["role"], "restricted")
        member.banned_rights.view_messages = True
        self.assertEqual(tg._member(member, self.meta, observed)["status"], "banned")
        self.assertIsNone(tg._member(SimpleNamespace(user_id=7), self.meta, observed))

    def test_account_facts_are_distinguished(self):
        """风控、验证码和明确代理故障逐项反馈，普通超时不触发账号告警。"""
        self.site.params.update(telegram_mode="verify")
        for exc, status in [
            (errors.FrozenMethodInvalidError(None), "risk"),
            (errors.RPCError(None, "RECAPTCHA_CHECK_request__synthetic"), "captcha"),
            (ConnectionError(111, "Could not connect to proxy 127.0.0.1:7890 [拒绝]"), "proxy"),
            (TimeoutError(), None),
        ]:
            self.client.get_me.side_effect = exc
            self.site.report_account_status.reset_mock()
            with self.assertRaises(MessageFailure):
                self.online()
            if status:
                self.site.report_account_status.assert_called_once_with(status)
            else:
                self.site.report_account_status.assert_not_called()
        self.client.get_me.side_effect = None
        self.site.report_account_status.side_effect = RuntimeError("模拟反馈请求失败")
        self.assertEqual(self.online(), [])
        self.assertTrue(self.site.messaging_stats["feedback_failed"])

    def test_withdrawn_and_sealed_pages(self):
        """撤回项不能再次投递，封口后重放空页也不访问站点。"""
        self.site.offline = True
        self.site._samples = self.sample
        rows = list(tg.collect(self.site))[:2]
        rows[1]["part_key"] = "message:" + rows[1]["payload"]["source_id"]
        self.site.offline = False
        self.site.messaging_stats["verified"] = True
        self.site.params.update(telegram_mode="recheck")
        self.site.next_cursor = {"checked": 1}
        ctx = MagicMock()
        ctx.message_batch.side_effect = [{"revision": 0, "selection": [106]},
                                         {"page": "a"*64, "suppressed": [part_digest(rows[1])]}, {}, {"pending": []}, {}]
        module = MagicMock()
        module.collect.return_value = rows
        result = list(collect_page(ctx, self.site, module))
        self.assertEqual(self.site.selection, [106])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["payload"]["record_type"], "conversation")
        self.assertEqual(self.site.messaging_stats["withheld"], 1)
        self.assertEqual(list(collect_page(ctx, self.site, module)), [])
        module.collect.assert_called_once()
        self.site.get_credentials.assert_not_called()

    def test_replay_without_network(self):
        """未确认项重放使用同一事件键，不重复请求平台。"""
        self.site.offline = True
        self.site._samples = self.sample
        part = deepcopy(list(collect_page(MagicMock(), self.site, tg))[1])
        self.site.offline = False
        ctx = MagicMock()
        ctx.message_batch.side_effect = [{"pending": [part]}, {}]
        self.assertEqual(list(collect_page(ctx, self.site, tg)), [part])
        self.site.get_credentials.assert_not_called()
