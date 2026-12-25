"""在离线组件环境中验证最终净化稿、对象写入及文件清单。"""

import hashlib
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError
from csi_base_component_sdk.files import CONTROL, PROTOCOL, FileChannel, FileProtocolError, fingerprint

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import main
from analyzer.cos_uploader import COSUploader
from analyzer.media_localizer import OutputMedia


class HtmlFilesTests(unittest.TestCase):
    """仅允许内存存储替身，不从原站读取正文或附件。"""

    def setUp(self):
        """使用真实 SDK 分批与清单算法，后端只记录位置事实。"""
        self.events = []
        self.config = {
            "mode": "required", "operations": ["resolve", "register", "status", "receipts"],
            "protocol": PROTOCOL, "forward": True, "storage_aliases": ["main"],
            "binding": fingerprint(["https://cos.test", "legacy"]),
        }
        self.files = FileChannel(self.config, exchange=self.send, attempt=1, check=Mock())

    def send(self, operation, payload):
        """模拟写前意图和分组句柄，保留每个实际请求以检查脱敏。"""
        self.events.append((operation, payload))
        result = []
        for i, item in enumerate(payload["items"]):
            if operation == "resolve":
                result.append({"position": i, "status": "upload", "intent_id": "1" * 64})
                continue
            result.append({
                "position": i, "status": "registered" if operation == "register" else "recorded",
                "manifest": {"digest": item["group_hash"], "layer": item["layer"],
                             "count": item["total"], "handle": "a" * 64},
            })
        return {"items": result}

    def test_output_groups_final_locations_and_detaches_nonretained(self):
        """只记录最终输出的多个位置，不保留临时地址、内联内容或已经移除的资源。"""
        url = "https://cos.test/legacy/content_resource/test.png"
        external = "https://example.invalid/asset?secret=fixture"
        catalog = {url: {"key": "internal", "source_hash": fingerprint("origin")}, "deleted": {"key": "unused"}}
        parser = OutputMedia(catalog, {external})
        parser.feed(
            f'<img src="{url}" data-src="{external}"><img src="{url}">'
            f'<video poster="{url}"><source src="{external}"></video>'
            f'<p style="background:url({url})">正文</p><img data-alt="无位置">'
            f'<source srcset="{url} 1x, {external} 2x">'
        )
        parser.close()
        self.assertEqual([row.get("status") or row.get("key") for row in parser.items], [
            "internal", "internal", "internal", "failed", "internal", "unresolved", "internal", "failed"
        ])
        self.assertEqual(parser.items[2]["role"], "poster")
        self.assertNotIn("secret", json.dumps(parser.items))
        with self.assertRaises(FileProtocolError):
            parser.feed("<img>" * 2001)

    def test_reserved_client_disables_blind_retries_only_for_allocated_keys(self):
        """独占新键仅尝试一次，条件创建及原有运行保留原重试预算。"""
        env = {"COS_ENDPOINT": "https://cos.test", "COS_BUCKET": "legacy", "COS_MAX_ATTEMPTS": "3",
               "COS_ACCESS_KEY": "local", "COS_SECRET_KEY": "local"}
        with patch.dict(os.environ, env), patch("analyzer.cos_uploader.boto3.client") as client:
            for mode, attempts in ((None, 3), ("conditional", 3), ("reserved", 1)):
                uploader = COSUploader()
                if mode:
                    uploader.files = FileChannel(
                        {**self.config, "create_mode": mode}, exchange=self.send, attempt=1, check=Mock()
                    )
                self.assertTrue(uploader._initialize())
                self.assertEqual(client.call_args.kwargs["config"].retries["total_max_attempts"], attempts)

    def test_conditional_html_put_uses_digest_before_upload(self):
        """强制模式先登记意图再条件上传，按最终 URL 查回投递所需的对象事实。"""
        payload = b"photo"
        value = hashlib.sha256(payload).hexdigest()
        with patch.dict(os.environ, {"COS_ENDPOINT": "https://cos.test", "COS_BUCKET": "legacy",
                                    "COS_BASE_URL": "https://cos.test/legacy"}):
            uploader = COSUploader()
        uploader.owner = {"entity_type": "article", "uuid": "a"}
        uploader.files = self.files
        uploader._initialized = True
        uploader.client = Mock()
        uploader.client.head_object.side_effect = ClientError({"Error": {"Code": "404"}}, "HeadObject")
        result = uploader.upload_file(payload, value, "image/png", source="https://external.test/a?secret=x")
        self.assertTrue(result.startswith("https://cos.test/legacy/content_resource/" + value))
        self.assertEqual(uploader.client.put_object.call_args.kwargs["IfNoneMatch"], "*")
        self.assertEqual(uploader.uploads[result]["intent_id"], "1" * 64)
        self.assertEqual(self.events[0][0], "resolve")
        self.assertNotIn("secret", str(self.events))

    def test_html_registration_optional_and_required_modes(self):
        """关闭本地化时仍可登记外链，旧图保持相同输出，字典输出不携带内部清单。"""
        data = {"entity_type": "forum", "uuid": "f", "raw_content": '<p>正文</p><img src="https://ext.test/photo.png">'}
        args = ("raw_content", True, True, False, "url", 1024)
        baseline = main.process_single_data(dict(data), *args)
        result = main.process_single_data(dict(data), *args, files=self.files, forward=True)
        self.assertEqual(result.pop(CONTROL)["manifests"][0]["count"], 1)
        self.assertEqual(result, baseline)
        self.assertEqual(self.events[0][1]["items"][0]["status"], "external")
        self.assertEqual(main.process_single_data(dict(data), *args, files=self.files), baseline)
        failed = Mock(side_effect=RuntimeError("登记中断"))
        shadow = FileChannel({**self.config, "mode": "shadow"}, exchange=failed, attempt=1, check=Mock())
        self.assertEqual(main.process_single_data(dict(data), *args, files=shadow, forward=True), baseline)
        required = FileChannel(self.config, exchange=failed, attempt=1, check=Mock())
        with self.assertRaises(FileProtocolError):
            main.process_single_data(dict(data), *args, files=required, forward=True)
