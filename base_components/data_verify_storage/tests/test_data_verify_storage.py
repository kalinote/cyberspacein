"""验证贴文字段保留、混合实体路由及消息确认行为。"""

import importlib
import json
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

main = importlib.import_module("main")
es_client = importlib.import_module("es_client")
BulkFailure = es_client.BulkFailure
BulkStoreResult = es_client.BulkStoreResult
ElasticsearchClient = es_client.ElasticsearchClient
validator = importlib.import_module("validator")
validate_and_transform = validator.validate_and_transform


class DateParsingTests(unittest.TestCase):
    """验证系统标准时间与既有采集器时间格式的兼容性。"""

    def test_iso8601_preserves_timezone_and_microseconds_without_warning(self):
        """标准时区、微秒与 UTC 标识正常解析，不产生误报警。"""
        cases = [
            ("2026-10-16T07:44:38+00:00", "2026-10-16T07:44:38+00:00"),
            ("2026-10-16T07:46:04.935303+00:00", "2026-10-16T07:46:04.935303+00:00"),
            ("2026-10-16T15:44:38+08:00", "2026-10-16T15:44:38+08:00"),
            ("2026-10-16T03:44:38.123456-04:00", "2026-10-16T03:44:38.123456-04:00"),
            ("2026-10-16T07:44:38Z", "2026-10-16T07:44:38+00:00"),
            ("2026-10-16T07:46:04.935303Z", "2026-10-16T07:46:04.935303+00:00"),
            ("2026-10-16T07:44:38+0000", "2026-10-16T07:44:38+00:00"),
        ]
        with self.assertNoLogs(validator.logger, level="WARNING"):
            for value, expected in cases:
                with self.subTest(value=value):
                    self.assertEqual(validator.parse_date(value), expected)

    def test_existing_crawler_date_formats_remain_supported(self):
        """既有采集器的空格、斜杠、短日期及紧凑时间格式保持兼容。"""
        cases = [
            ("2026-10-16 15:46:09", "2026-10-16T15:46:09"),
            ("2026-10-16 15:46:09.123456", "2026-10-16T15:46:09.123456"),
            ("2026-10-16T15:46:09", "2026-10-16T15:46:09"),
            ("2026-10-16T15:46:09.123456", "2026-10-16T15:46:09.123456"),
            ("2026-10-16 15:46", "2026-10-16T15:46:00"),
            ("2026-10-16", "2026-10-16T00:00:00"),
            ("2026/10/16 15:46:09", "2026-10-16T15:46:09"),
            ("2026/10/16 15:46", "2026-10-16T15:46:00"),
            ("2026/10/16", "2026-10-16T00:00:00"),
            ("16/10/2026 15:46:09", "2026-10-16T15:46:09"),
            ("16/10/2026 15:46", "2026-10-16T15:46:00"),
            ("16/10/2026", "2026-10-16T00:00:00"),
            ("16-10-2026 15:46:09", "2026-10-16T15:46:09"),
            ("16-10-2026", "2026-10-16T00:00:00"),
            ("20261016 15:46:09", "2026-10-16T15:46:09"),
            ("20261016 15:46", "2026-10-16T15:46:00"),
            ("20261016", "2026-10-16T00:00:00"),
            ("2026.10.16 15:46:09", "2026-10-16T15:46:09"),
            ("2026.10.16", "2026-10-16T00:00:00"),
        ]
        with self.assertNoLogs(validator.logger, level="WARNING"):
            for value, expected in cases:
                with self.subTest(value=value):
                    self.assertEqual(validator.parse_date(value), expected)

    def test_all_entity_types_preserve_date_fields(self):
        """文章、论坛和贴文统一保留时间，不给无时区时间擅自补时区。"""
        dates = {
            "publish_at": "2026-10-16T15:44:38+08:00",
            "crawled_at": "2026-10-16T07:46:04.935303+00:00",
            "last_edit_at": "2026-10-16 15:45:00",
            "highlighted_at": "2026-10-16T07:46:00Z",
        }
        with self.assertNoLogs(validator.logger, level="WARNING"):
            for entity_type in ("article", "forum", "post"):
                with self.subTest(entity_type=entity_type):
                    result = validate_and_transform({
                        "uuid": "date-verification", "entity_type": entity_type,
                        **dates,
                    })
                    self.assertEqual(result["publish_at"], dates["publish_at"])
                    self.assertEqual(result["crawled_at"], dates["crawled_at"])
                    self.assertEqual(result["last_edit_at"], "2026-10-16T15:45:00")
                    self.assertEqual(result["highlighted_at"], "2026-10-16T07:46:00+00:00")

    def test_empty_and_invalid_dates_are_not_coerced(self):
        """空值与非法时间不会被误转换为当前时间。"""
        for value in (None, "", "   ", 42, False):
            with self.subTest(value=value):
                self.assertIsNone(validator.parse_date(value))
        with self.assertLogs(validator.logger, level="WARNING"):
            self.assertIsNone(validator.parse_date("日期无效"))
            self.assertIsNone(validator.parse_date("2026-02-30T07:46:00+00:00"))


class EntityStorageTests(unittest.TestCase):
    """在不连接真实队列和存储的情况下验证实体处理。"""

    def setUp(self):
        """准备通用贴文和可追踪消息确认的客户端。"""
        self.post = {
            "uuid": "post-1",
            "source_id": "source-1",
            "data_version": 1,
            "entity_type": "post",
            "platform": "social-platform",
            "url": "https://example.com/posts/source-1",
            "raw_content": '{"text": "原始内容"}',
            "clean_content": "贴文正文",
            "translation_content": "译文",
            "crawled_at": "2026-10-16T07:30:00Z",
            "publish_at": "2026-10-16 15:00:00",
            "last_edit_at": None,
            "post_type": "reply",
            "parent_id": "parent-1",
            "mentions": ["user-1"],
            "metrics": {"likes": 3, "comments": 2, "shares": -1},
            "geo_location": {"lat": 31.2, "lon": 121.5},
            "ip_location": "上海",
            "files_urls": ["https://storage.example/media/image.jpg"],
            "media_resources": [{
                "source_url": "https://example.com/image.jpg",
                "stored_url": "https://storage.example/media/image.jpg",
                "status": "stored",
            }],
            "media_summary": {"status": "complete", "total": 1, "stored": 1},
            "unrelated_field": "应被过滤",
        }
        self.component = SimpleNamespace(
            rabbitmq=MagicMock(),
            mark_successful_result=MagicMock(),
            config={},
            inputs={"data_in": {"value": ["input-queue"]}},
        )
        self.component.rabbitmq.ack_message.return_value = True
        self.component.rabbitmq.nack_message.return_value = True
        self.es_client = MagicMock(spec=ElasticsearchClient)
        self.es_client.bulk_store.return_value = BulkStoreResult(
            total=1, success_count=1
        )

    def test_post_preserves_content_relationships_and_media(self):
        """保留贴文结构及媒体结果，沿用日期和译文字段归一化。"""
        original = deepcopy(self.post)

        result = validate_and_transform(self.post)

        self.assertIsNotNone(result)
        for key in (
            "source_id", "platform", "raw_content", "clean_content", "post_type",
            "parent_id", "mentions", "metrics", "geo_location", "ip_location",
            "files_urls", "media_resources", "media_summary",
        ):
            self.assertEqual(result[key], self.post[key], key)
        self.assertEqual(result["entity_type"], "post")
        self.assertEqual(result["translate_content"], "译文")
        self.assertEqual(result["crawled_at"], "2026-10-16T07:30:00+00:00")
        self.assertEqual(result["publish_at"], "2026-10-16T15:00:00")
        self.assertIn("update_at", result)
        self.assertNotIn("unrelated_field", result)
        self.assertEqual(self.post, original)

    def test_post_preserves_valid_vector(self):
        """贴文复用已有向量维度与数值校验。"""
        with patch.dict("os.environ", {"ELASTICSEARCH_VECTOR_DIMS": "3"}):
            result = validate_and_transform({
                **self.post, "clean_content_vector": [0.1, 0.2, 0.3],
                "vector_status": True,
            })

        self.assertEqual(result["clean_content_vector"], [0.1, 0.2, 0.3])
        self.assertTrue(result["vector_status"])

    def test_post_invalid_vector_does_not_reject_content(self):
        """错误向量不阻断贴文入库，并保留重新向量化标记。"""
        with patch.dict("os.environ", {"ELASTICSEARCH_VECTOR_DIMS": "3"}):
            for vector in ([0.1], [0.1, True, 0.3], [0.1, float("nan"), 0.3]):
                with self.subTest(vector=vector):
                    result = validate_and_transform({
                        **self.post, "clean_content_vector": vector,
                        "vector_status": True,
                    })
                    self.assertNotIn("clean_content_vector", result)
                    self.assertFalse(result["vector_status"])
                    self.assertEqual(result["clean_content"], "贴文正文")

    def test_existing_entity_schemas_are_unchanged(self):
        """文章和论坛继续使用原有字段集合。"""
        for entity_type in ("article", "forum"):
            with self.subTest(entity_type=entity_type):
                result = validate_and_transform({
                    **self.post, "entity_type": entity_type, "topic_id": "topic-1",
                })
                self.assertEqual(result["entity_type"], entity_type)
                self.assertEqual(result["clean_content"], "贴文正文")
                self.assertNotIn("post_type", result)
                self.assertNotIn("metrics", result)
                self.assertEqual("topic_id" in result, entity_type == "forum")

    def test_mixed_batch_routes_each_type_and_confirms_success(self):
        """混合批次分别进入对应索引，成功写入后才确认消息。"""
        article = {**self.post, "uuid": "article-1", "entity_type": "article"}
        forum = {**self.post, "uuid": "forum-1", "entity_type": "forum"}
        messages = [
            {"delivery_tag": 1, "body": json.dumps(self.post)},
            {"delivery_tag": 2, "body": json.dumps(article).encode()},
            {"delivery_tag": 3, "body": forum},
        ]

        stats = main._process_batch(self.component, self.es_client, messages)

        self.assertEqual((stats.read, stats.stored, stats.rejected, stats.retryable),
                         (3, 3, 0, 0))
        calls = self.es_client.bulk_store.call_args_list
        self.assertEqual([args.args[0] for args in calls], ["post", "article", "forum"])
        self.assertEqual(calls[0].args[1][0]["media_resources"], self.post["media_resources"])
        self.assertTrue(all(args.kwargs["id_field"] == "uuid" for args in calls))
        self.assertEqual(self.component.rabbitmq.ack_message.call_args_list,
                         [call(1), call(2), call(3)])
        self.component.rabbitmq.nack_message.assert_not_called()
        self.assertEqual(self.component.mark_successful_result.call_count, 3)

    def test_required_files_confirm_by_es_position_before_ack(self):
        """已有回执不重复写，部分成功仅确认对应位置，强制登记失败绝不提前确认。"""
        files = self.component.files = MagicMock(enabled=True, required=True, operations={"prepare", "commit"})
        self.component.raise_if_cancelled = MagicMock()
        expected = {"index": "post", "index_uuid": "identity", "create": True}
        files.prepare_references.return_value = [
            {"status": "prepared", "receipt_id": "write", "expected": expected},
            {"status": "already_committed"},
            {"status": "prepared", "receipt_id": "late", "expected": expected},
            {"status": "prepared", "receipt_id": "failed", "expected": expected},
            {"status": "prepared", "receipt_id": "race", "expected": expected},
            {"status": "conflict"},
        ]
        files.commit_references.return_value = [{"status": status} for status in (
            "committed", "pending_reconcile", "superseded"
        )]
        self.es_client.bulk_store.return_value = BulkStoreResult(
            total=4, success_count=2, versions={0: {"seq_no": 8, "primary_term": 1}, 1: {"seq_no": 9, "primary_term": 1}},
            failures=[BulkFailure(2, "4", 429, "throttled", "限流", True),
                      BulkFailure(3, "5", 409, "conflict", "来源已变化", False)],
        )
        manifest = {"schema": main.PROTOCOL, "manifests": [{"handle": "test"}]}
        messages = [
            {"body": {**self.post, "uuid": str(i), main.CONTROL: manifest}, "delivery_tag": i}
            for i in range(1, 7)
        ]
        stats = main._process_batch(self.component, self.es_client, messages)
        self.assertEqual((stats.stored, stats.rejected, stats.retryable), (2, 2, 2))
        self.assertEqual(self.component.rabbitmq.ack_message.call_args_list, [call(2), call(1)])
        self.assertCountEqual(self.component.rabbitmq.nack_message.call_args_list, [
            call(6, requeue=False), call(3, requeue=True), call(4, requeue=True), call(5, requeue=False),
        ])
        self.assertEqual(self.es_client.bulk_store.call_args.kwargs["conditions"], [expected] * 4)
        final = self.es_client.bulk_store.call_args.args[1]
        self.assertEqual([doc["uuid"] for doc in final], ["1", "3", "4", "5"])
        self.assertTrue(all(main.CONTROL not in doc for doc in final))
        projection = files.prepare_references.call_args.args[0][0]
        self.assertEqual(projection["manifests"], manifest["manifests"])
        self.assertNotIn("clean_content", projection)
        files.commit_references.assert_called_once_with([
            {"receipt_id": "write", "seq_no": 8, "primary_term": 1},
            {"receipt_id": "late", "seq_no": 9, "primary_term": 1},
            {"receipt_id": "race", "outcome": "conflict"},
        ])

    def test_shadow_rejection_and_legacy_envelope_preserve_business_data(self):
        """旁路登记不可用及无能力的旧图继续沿用既有业务入库与确认。"""
        for mode in ("shadow", "off"):
            files = self.component.files = MagicMock(enabled=mode == "shadow", required=False, operations={"prepare"})
            self.component.raise_if_cancelled = MagicMock()
            files.prepare_references.return_value = [{"status": "unconfirmed"}]
            body = {**self.post, main.CONTROL: {"schema": "unknown"}}
            stats = main._process_batch(self.component, self.es_client, [{"body": body, "delivery_tag": 90}])
            self.assertEqual(stats.stored, 1)
            self.assertNotIn("conditions", self.es_client.bulk_store.call_args.kwargs)
            self.assertNotIn(main.CONTROL, self.es_client.bulk_store.call_args.args[1][0])
            self.assertEqual(files.prepare_references.call_count, int(mode == "shadow"))
            files.commit_references.assert_not_called()
            self.assertIn(main.CONTROL, body)

    def test_es_library_expands_identity_and_version_conditions(self):
        """通过真实 ES 客户端的动作编码检查条件写入，别名漂移时拒绝发出批次。"""
        from elasticsearch.helpers.actions import expand_action

        client = ElasticsearchClient.__new__(ElasticsearchClient)
        client.client = MagicMock()
        client.client.indices.get_settings.return_value = {"post-1": {"settings": {"index": {"uuid": "identity"}}}}
        target = {"index": "post-1", "index_uuid": "identity"}
        guards = [{**target, "create": True}, {**target, "seq_no": 9, "primary_term": 2}]
        docs = [{"uuid": str(i)} for i in range(2)]
        items = [(True, {op: {"_index": "post-1", "_id": str(i), "_seq_no": 10 + i, "_primary_term": 2}})
                 for i, op in enumerate(("create", "index"))]
        with patch("elasticsearch.helpers.streaming_bulk", return_value=items) as bulk:
            result = client.bulk_store("post", docs, conditions=guards)
            self.assertEqual(result.versions[1], {"seq_no": 11, "primary_term": 2})
            actions = bulk.call_args.args[1]
            self.assertEqual(expand_action(actions[0]), ({"create": {"_index": "post-1", "_id": "0"}}, docs[0]))
            self.assertEqual(expand_action(actions[1]), ({"index": {
                "_index": "post-1", "_id": "1", "if_seq_no": 9, "if_primary_term": 2,
            }}, docs[1]))
            guards[0]["index_uuid"] = "changed"
            with self.assertRaises(ValueError):
                client.bulk_store("post", docs, conditions=guards)
            self.assertEqual(bulk.call_count, 1)

    def test_post_bulk_failures_preserve_retry_policy(self):
        """贴文逐条沿用成功确认、临时错误重试及永久错误拒绝策略。"""
        self.es_client.bulk_store.return_value = BulkStoreResult(
            total=3,
            success_count=1,
            failures=[
                BulkFailure(1, "post-2", 429, "es_rejected_execution_exception",
                            "请求限流", True),
                BulkFailure(2, "post-3", 400, "mapper_parsing_exception",
                            "字段映射错误", False),
            ],
        )
        messages = [
            {"delivery_tag": i, "body": {**self.post, "uuid": f"post-{i}"}}
            for i in (1, 2, 3)
        ]

        stats = main._process_batch(self.component, self.es_client, messages)

        self.assertEqual((stats.stored, stats.rejected, stats.retryable), (1, 1, 1))
        self.component.rabbitmq.ack_message.assert_called_once_with(1)
        self.assertEqual(self.component.rabbitmq.nack_message.call_args_list,
                         [call(2, requeue=True), call(3, requeue=False)])

    def test_invalid_entities_are_still_rejected(self):
        """新增贴文支持不放开未知实体或缺失标识的数据。"""
        messages = [
            {"delivery_tag": 1, "body": {**self.post, "entity_type": "unknown"}},
            {"delivery_tag": 2, "body": {**self.post, "uuid": ""}},
        ]

        stats = main._process_batch(self.component, self.es_client, messages)

        self.assertEqual(stats.rejected, 2)
        self.es_client.bulk_store.assert_not_called()
        self.component.rabbitmq.ack_message.assert_not_called()

    def test_mixed_collectors_to_storage(self):
        """两站使用真实采集与消费入口，仅在本地替换网络、消息中间件和索引服务。"""
        from csi_base_component_sdk.collector import CollectorContext
        from csi_base_component_sdk.collector.main import run as collect

        root = Path(__file__).resolve().parents[3] / "csi-collectors"
        sites = ["bearblog", "nytimes_cn_news"]
        paths = {site: str(root / site) for site in sites}
        # 多站点并行启动，按清单标识绑定样本，不依赖线程执行顺序。
        samples = {
            site: json.loads((root / "samples" / f"{site}.json").read_bytes())["config"]["samples"][site]
            for site in sites
        }
        producer = MagicMock()
        producer.inputs = {
            "platforms": {"type": "value", "value": sites},
            "page": {"type": "value", "value": 2},
        }
        producer.outputs = {"articles": {"type": "reference", "value": ["input-queue"]}}
        producer.get_config.return_value = None
        producer.rabbitmq.send_messages_batch.return_value = 1
        with patch.dict("os.environ", CSI_COLLECTOR_PATHS=json.dumps(paths), CSI_COLLECTOR_OFFLINE="0"), \
                patch(
                    "csi_base_component_sdk.collector.main.CollectorContext",
                    side_effect=lambda manifest, options, resource, check, _, **callbacks: CollectorContext(
                        manifest, options, resource, check, samples[manifest["id"]], **callbacks
                    ),
                ):
            result = collect(producer)
        self.assertEqual(result["item_counts"], {"bearblog": 1, "nytimes_cn_news": 2})
        self.assertTrue(all(row["sent"] == 0 for row in result["request_stats"].values()))
        calls = producer.rabbitmq.send_messages_batch.call_args_list
        self.assertEqual(len({c.kwargs["message_id"] for c in calls}), 3)
        self.assertTrue(all(c.args[0] == ["input-queue"] for c in calls))
        messages = [
            {"delivery_tag": i, "body": json.dumps(c.args[1]).encode()}
            for i, c in enumerate(calls, 1)
        ]
        self.component.rabbitmq.read_messages.side_effect = [messages, []]
        self.es_client.test_connection.return_value = True
        self.es_client.bulk_store.return_value = BulkStoreResult(total=3, success_count=3)
        with patch.object(main, "ElasticsearchClient", return_value=self.es_client):
            stored = main.run(self.component)
        self.assertEqual(stored["total_stored"], 3)
        index, docs = self.es_client.bulk_store.call_args.args
        self.assertEqual(index, "article")
        self.assertEqual(self.es_client.bulk_store.call_args.kwargs["id_field"], "uuid")
        self.assertEqual({doc["uuid"] for doc in docs}, {c.args[1]["uuid"] for c in calls})
        self.assertEqual(self.component.rabbitmq.ack_message.call_args_list, [call(1), call(2), call(3)])

    def test_run_reports_post_storage_success(self):
        """完整消费入口将贴文存储成功计入运行结果。"""
        self.component.rabbitmq.read_messages.side_effect = [
            [{"delivery_tag": 1, "body": self.post}], [],
        ]
        self.es_client.test_connection.return_value = True

        with patch.object(main, "ElasticsearchClient", return_value=self.es_client):
            result = main.run(self.component)

        self.assertEqual(result, {
            "total_read": 1, "total_stored": 1,
            "total_rejected": 0, "total_retryable": 0,
        })
        self.component.rabbitmq.ack_message.assert_called_once_with(1)


if __name__ == "__main__":
    unittest.main()
