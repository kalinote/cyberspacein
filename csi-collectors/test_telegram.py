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
from csi_base_component_sdk.messaging import MessageFailure, collect_page, validate_part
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
