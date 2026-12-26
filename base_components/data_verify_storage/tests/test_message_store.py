"""验证业务提交优先于队列 ACK，任何失败都不丢弃未确认分项。"""

import hashlib
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import main
import message_store
from csi_base_component_sdk import ComponentFailure
from csi_base_component_sdk.messaging import SCHEMA, part_digest


class MessageStorageTests(unittest.TestCase):
    def setUp(self):
        """准备不带正文和链接的合法消息。"""
        self.ctx = MagicMock()
        self.client = MagicMock()
        self.es = self.client.client
        self.es.indices.get_alias.return_value = {"message_v1": {"aliases": {"message": {"is_write_index": True}}}}
        self.ctx.message_batch.return_value = {"prepared": 1}
        self.source = "telegram:-45:42"
        self.item = {
            "schema": SCHEMA, "part_key": "message:" + self.source, "kind": "message",
            "payload": {
                "entity_type": "message", "record_type": "message", "platform": "Telegram", "spider_name": "telegram",
                "uuid": hashlib.md5(("message:" + self.source).encode()).hexdigest(), "source_id": self.source,
                "data_version": 1, "conversation_id": "-45", "message_id": "42", "sequence": 42,
                "crawled_at": "2026-02-01T00:00:01+00:00", "publish_at": "2026-02-01T00:00:00+00:00",
                "clean_content": "", "message_type": "sticker", "media_resources": [{"type": "sticker", "media_id": "8"}],
            },
        }
        self.item["event_key"] = "a" * 64 + ":" + part_digest(self.item)
        self.rows = [{"body": self.item, "delivery_tag": 42}]

    def test_ack_after_commit(self):
        """成功写入后先登记回执，再确认队列。"""
        with patch.object(message_store, "streaming_bulk", return_value=[(True, {})]) as bulk:
            stats = main._process_batch(self.ctx, self.client, self.rows)
        self.assertEqual(stats.stored, 1)
        self.assertEqual(bulk.call_args.args[1][0]["_index"], "message")
        self.assertEqual(bulk.call_args.args[1][0]["_op_type"], "update")
        self.assertTrue(bulk.call_args.kwargs["require_alias"])
        self.assertEqual([c[0] for c in self.ctx.mock_calls][:3],
                         ["message_batch", "message_batch", "rabbitmq.ack_message"])
        self.assertEqual(self.ctx.message_batch.call_args.args, ("commit",))

    def test_never_ack_storage_or_receipt_failure(self):
        """失败后保留待确认页，下轮再次投递。"""
        with patch.object(message_store, "streaming_bulk", return_value=[(False, {})]):
            with self.assertRaises(ComponentFailure):
                main._process_batch(self.ctx, self.client, self.rows)
        self.ctx.message_batch.assert_called_once()
        self.ctx.message_batch.side_effect = [{"prepared": 1}, RuntimeError("回执中断")]
        with patch.object(message_store, "streaming_bulk", return_value=[(True, {})]):
            with self.assertRaises(ComponentFailure):
                main._process_batch(self.ctx, self.client, self.rows)
        self.ctx.rabbitmq.ack_message.assert_not_called()
        self.ctx.rabbitmq.nack_message.assert_not_called()

    def test_digest_and_alias(self):
        """被改写的分项不得发往后端，错配的索引别名不得写入。"""
        self.item["payload"]["clean_content"] = "已修改"
        with self.assertRaises(ComponentFailure):
            main._process_batch(self.ctx, self.client, self.rows)
        self.ctx.message_batch.assert_not_called()
        self.item["payload"]["clean_content"] = ""
        self.es.indices.get_alias.return_value = {"another": {}}
        with self.assertRaises(ComponentFailure):
            main._process_batch(self.ctx, self.client, self.rows)
        self.ctx.rabbitmq.ack_message.assert_not_called()

    def test_upgrade_conversation_fields(self):
        """旧别名仅补齐缺失的迁移字段，不重建或覆盖原索引。"""
        fields = {"migrated_from_conversation_id": {"type": "keyword"}}
        self.es.indices.get_mapping.return_value = {"message_v1": {"mappings": {"properties": fields}}}
        message_store._ensure_index(self.es)
        name = "migrated_to_conversation_id"
        self.es.indices.put_mapping.assert_called_once_with(index="message_v1", properties={name: message_store.FIELDS[name]})
        fields[name] = message_store.FIELDS[name]
        message_store._ensure_index(self.es)
        self.es.indices.put_mapping.assert_called_once()
        fields[name] = {"type": "long"}
        with self.assertRaises(ComponentFailure):
            message_store._ensure_index(self.es)
        self.es.indices.create.assert_not_called()

    def test_duplicate_ack_without_rewrite(self):
        """消费端收到已完成回执时无需重复写入。"""
        self.ctx.message_batch.return_value = {"duplicate": True, "committed": True}
        stats = main._process_batch(self.ctx, self.client, self.rows)
        self.assertEqual(stats.stored, 1)
        self.ctx.rabbitmq.ack_message.assert_called_once_with(42)
        self.es.indices.get_alias.assert_not_called()
