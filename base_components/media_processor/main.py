"""统一处理净化正文内的媒体、封面与附件，保留原始正文和源信息。

队列和字典使用同一套处理规则。归档成功后替换对应位置，默认保留失败位置，
严格模式会在投递和确认输入前停止。文件登记通过 SDK 按最终保留的位置提交。
"""

from __future__ import annotations

import json
import logging

from dotenv import load_dotenv

from csi_base_component_sdk import (
    ComponentContext,
    ComponentFailure,
    ReferenceStreamTransportError,
)
from processor import MediaProcessor

load_dotenv()
logger = logging.getLogger("media_processor")


def queue_names(port: dict, name: str) -> list[str]:
    """校验 REFERENCE 接口并将单队列或队列列表转换为去重列表。"""
    if not isinstance(port, dict) or port.get("type") != "reference":
        raise ComponentFailure(f"{name} 必须是 reference 类型接口")
    value = port.get("value")
    values = [value] if isinstance(value, str) else value
    if not isinstance(values, list) or any(
        not isinstance(item, str) or not item.strip() for item in values
    ):
        raise ComponentFailure(f"{name} 必须提供队列名称或队列名称数组")
    return list(dict.fromkeys(values))


def run(component: ComponentContext) -> dict:
    """按 SDK 约定处理队列和单条对象输入，返回结果与处理统计。

    Args:
        component: SDK 下发的接口、配置、心跳和消息传输上下文。

    Returns:
        业务数据处理条数、媒体状态计数，以及可选的 dict_out。

    Raises:
        ComponentFailure: 输入、配置或严格模式下的媒体处理失败。
        ReferenceStreamTransportError: 下游发布或消息确认失败。
    """
    inputs = component.inputs
    input_queues = (
        queue_names(inputs["data_in"], "data_in")
        if inputs.get("data_in") is not None
        else []
    )
    has_dict = "dict_in" in inputs and inputs["dict_in"] is not None
    if has_dict and (
        not isinstance(inputs["dict_in"], dict)
        or inputs["dict_in"].get("type") != "value"
    ):
        raise ComponentFailure("dict_in 必须是 value 类型接口")
    if not input_queues and not has_dict:
        raise ComponentFailure("至少需要 data_in 或 dict_in 输入")
    output_queues = (
        queue_names(component.outputs.get("data_out"), "data_out")
        if input_queues
        else []
    )
    if input_queues and not output_queues:
        raise ComponentFailure("队列模式至少需要一个 data_out 下游队列")
    try:
        processor = MediaProcessor(
            {key: component.get_config(key) for key in component.config}
        )
    except (ValueError, TypeError, OverflowError) as exc:
        raise ComponentFailure(f"媒体处理配置无效：{exc}") from exc
    rabbitmq = None
    result = {"processed": 0, "media_stored": 0, "media_failed": 0, "media_skipped": 0}

    def heartbeat() -> None:
        """在主线程检查取消并维持 RabbitMQ 连接心跳。"""
        component.raise_if_cancelled()
        if rabbitmq is not None:
            rabbitmq.process_data_events()
        component.raise_if_cancelled()

    try:
        if input_queues:
            rabbitmq = component.rabbitmq
        files = getattr(component, "files", None)
        for queue in input_queues:
            while True:
                heartbeat()
                message = rabbitmq.get_message(queue)
                if message is None:
                    break
                try:
                    data = processor.process(json.loads(message["body"]), heartbeat, files=files, forward=True)
                except (ValueError, TypeError) as exc:
                    raise ComponentFailure(f"媒体输入或处理结果无效：{exc}") from exc
                heartbeat()
                sent = rabbitmq.send_messages_batch(
                    output_queues, data, message_id=message.get("message_id")
                )
                if sent != len(output_queues):
                    raise ReferenceStreamTransportError(
                        "媒体处理结果未成功发送到全部下游，输入消息未确认"
                    )
                if not rabbitmq.ack_message(message["delivery_tag"]):
                    raise ReferenceStreamTransportError(
                        "媒体处理结果已发送，但输入消息确认失败"
                    )
                component.mark_successful_result()
                result["processed"] += 1
                for state in ("stored", "failed", "skipped"):
                    result[f"media_{state}"] += data["media_summary"][state]
        if has_dict:
            try:
                data = processor.process(inputs["dict_in"].get("value"), heartbeat, files=files)
            except (ValueError, TypeError) as exc:
                raise ComponentFailure(f"媒体输入或处理结果无效：{exc}") from exc
            result["dict_out"] = data
            result["processed"] += 1
            for state in ("stored", "failed", "skipped"):
                result[f"media_{state}"] += data["media_summary"][state]
            component.mark_successful_result()
        logger.info(
            "媒体处理完成：数据 %s 条，媒体成功 %s 项，失败 %s 项，跳过 %s 项",
            result["processed"],
            result["media_stored"],
            result["media_failed"],
            result["media_skipped"],
        )
        return result
    finally:
        processor.close()
