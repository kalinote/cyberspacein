"""本机存储与 HTML 组件入口。执行器指定模式，业务输入不能切换试跑。"""

import os
import sys
from fnmatch import fnmatchcase
from pathlib import Path
from types import SimpleNamespace

from csi_base_component_sdk.runner import main


def run(ctx):
    """检查本机服务授权，离线时仅用临时文件和内存消息运行原组件。

    Args:
        ctx: SDK 验证并初始化的组件上下文。

    Returns:
        原组件的处理统计或业务字典。
    """
    import main as component

    if mode == "html":
        if ctx.get_config("media_localization", False) and (offline or not os.getenv("COS_ENDPOINT")):
            raise ValueError("媒体本地化需要已授权的对象存储")
        result = component.run(ctx)
        if offline:
            for key in ("clean_content", "safe_raw_content"):
                if ctx.get_config(key, False) and not isinstance(result["dict_out"].get(key), str):
                    raise ValueError("HTML 样本未产生预期字段")
        return result

    if not offline:
        if mode == "storage":
            from csi_base_component_sdk.files import validate_target

            validate_target(ctx.config.get("target"), ctx.config.get("target_name"))
            target = ctx.config.get("target")
            if target not in os.environ["CSI_STORAGE_TARGETS"].split(","):
                raise ValueError("当前制品未授权该存储目标")
            name = ctx.config.get("target_name")
            if target == "mongodb" and name in (
                "external_users", "conversation_members", "message_accounts", "message_sources", "message_sync",
            ):
                raise ValueError("消息和同步资料仅允许由专用入库链路访问")
            if target == "elasticsearch" and any(
                pattern == "_all" or fnmatchcase(index, pattern)
                for pattern in str(name).strip().split(",") for index in ("message", "message_v1")
            ):
                raise ValueError("通用存储不能直接读写消息索引，请限定其他业务索引")
            if target == "file":
                directory = Path(os.environ["CSI_STORAGE_DIRECTORY"]).resolve(strict=True)
                if not isinstance(name, str) or not name.strip() or Path(name).is_absolute():
                    raise ValueError("文件存储仅接受相对路径")
                path = (directory / name).resolve()
                if directory not in path.parents or path.is_dir():
                    raise ValueError("文件路径超出存储目录或指向目录")
                ctx.config["target_name"] = str(path)
        return component.run(ctx)

    from unittest.mock import Mock, patch

    documents = ctx.inputs.get("documents", {}).get("value")
    if not isinstance(documents, list) or not documents or not all(isinstance(d, dict) for d in documents):
        raise ValueError("请提供非空的脱敏文档数组")
    messages = [{"body": doc, "delivery_tag": i} for i, doc in enumerate(documents, 1)]
    queue = Mock()
    queue.read_messages.side_effect = [messages, []]
    queue.ack_message.return_value = True
    local = SimpleNamespace(
        inputs={"data_in": {"type": "reference", "value": "offline"}},
        outputs={},
        config={},
        rabbitmq=queue,
        mark_successful_result=ctx.mark_successful_result,
        report_progress=ctx.report_progress,
    )
    if mode == "verify":
        with patch.object(component, "ElasticsearchClient") as client:
            client.return_value.test_connection.return_value = True
            client.return_value.bulk_store.return_value = SimpleNamespace(failures=[])
            result = component.run(local)
            if result["total_stored"] != len(documents) or queue.ack_message.call_count != len(documents):
                raise ValueError("样本校验或消息确认不完整")
            return result

    local.config = {"target": "file", "target_name": "offline.json"}
    result = component.run(local)
    if result["total_errors"] or component.read_from_storage(queue, "file", "offline.json") != documents:
        raise ValueError("样本读写结果不一致")
    queue.ack_all_message.assert_called_once_with(list(range(1, len(documents) + 1)))
    return result


if __name__ == "__main__":
    sys.path.insert(0, sys.argv.pop(1))
    mode = sys.argv.pop(1)
    offline = sys.argv.pop(1) == "sample"
    main()
