"""验证 HTML 节点只有正文分析职责。"""

import json
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

from csi_base_component_sdk.files import CONTROL

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main


class HtmlAnalysisTests(unittest.TestCase):
    """校验正文、输入边界与保留的业务字段。"""

    def setUp(self):
        """同一份样本覆盖旧的配置和两种输入。"""
        self.raw = '<p>正文<img src="/a" onerror="bad()"></p><script src="/external"></script>'
        self.data = {
            "raw_content": self.raw, "cover_image": "/a", "files_urls": ["/a"],
            "media_resources": [{"source_url": "/a"}], "url": "https://site.test/post",
        }

    def test_only_cleaned_fields_are_written(self):
        """分析器只读指定正文，不保留上游伪造的文件句柄。"""
        data = {**self.data, CONTROL: {"manifests": ["伪造"]}}
        before = deepcopy(data)
        output = main.process_single_data(data, "raw_content", True, True)
        self.assertEqual(data, before)
        self.assertEqual(output.pop("clean_content"), "正文")
        html = output.pop("safe_raw_content")
        self.assertIn('src="/a"', html)
        self.assertNotIn("onerror", html)
        self.assertNotIn("script", html)
        self.assertEqual(output, self.data)
        self.assertEqual(main.process_single_data(self.data, "raw_content", False, False), self.data)
        with self.assertRaises(ValueError):
            main.process_single_data({}, "raw_content", False, True)
        with self.assertRaises(TypeError):
            main.process_single_data({"raw_content": []}, "raw_content", False, True)

    def test_sanitizer_limits_inline_and_never_rewrites_links(self):
        """仅允许图片来源内的位图，脚本、危险链接和 SVG 保持拦截。"""
        raw = ('<picture><img src="data:image/png;base64,iVBORw0KGgo="></picture>'
               '<img src="data:image/svg+xml;base64,AAAA"><a href="data:text/html,abc">正文</a>'
               '<a href="d&#97;ta:text/html,abc">正文</a><a href="javascript:bad()">链接</a>'
               '<video poster="/a"><track src="/marks"></video>')
        html = main.html_analyzer.clean_html(raw)
        self.assertIn('src="data:image/png;base64,iVBORw0KGgo="', html)
        self.assertNotIn("svg+xml", html)
        self.assertNotIn("text/html", html)
        self.assertNotIn("javascript:", html)
        self.assertIn('poster="/a"', html)
        self.assertIn('src="/marks"', html)

    def test_queue_and_dictionary_need_no_filestore_even_with_legacy_settings(self):
        """原蓝图带旧配置时也只能做正文分析，队列发布成功后确认。"""
        config = {"safe_raw_content": True, "clean_content": True, "media_localization": True}
        component = Mock(inputs={"data_in": {"value": "in"}, "dict_in": {"value": self.data}},
                         outputs={"data_out": {"type": "reference", "value": "out"}})
        component.get_config.side_effect = config.get
        mq = component.rabbitmq
        mq.get_message.side_effect = [{"body": json.dumps(self.data), "delivery_tag": 1, "message_id": "m"}, None]
        mq.send_messages_batch.return_value = 1
        with patch("socket.socket.connect", side_effect=AssertionError("不允许联网")):
            result = main.run(component)
        self.assertEqual(result["processed"], 1)
        self.assertEqual({call.args[0] for call in component.get_config.call_args_list},
                         {"clean_content", "safe_raw_content", "process_fields"})
        component.files.publish.assert_not_called()
        mq.send_messages_batch.assert_called_once_with(["out"], result["dict_out"], message_id="m")
        mq.ack_message.assert_called_once_with(1)
        self.assertEqual(result["dict_out"]["cover_image"], "/a")
        self.assertIn('src="/a"', result["dict_out"]["safe_raw_content"])
