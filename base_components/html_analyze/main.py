"""仅分析指定的正文字段，附加纯文本与净化后的 HTML。"""

import json
import logging

from dotenv import load_dotenv

from csi_base_component_sdk import (
    ComponentCancelled,
    ComponentContext,
    ComponentFailure,
    ComponentTimedOut,
    ReferenceStreamTransportError,
)
from csi_base_component_sdk.files import CONTROL
from analyzer import html_analyzer

load_dotenv()
logger = logging.getLogger("html_analyze")


def process_single_data(data, process_fields, enable_clean_content, enable_safe_raw_content):
    """从一个正文字段生成所选分析结果，保留原文和其余业务字段。

    Args:
        data: 上游实体字典。
        process_fields: 正文来源字段名。
        enable_clean_content: 是否提取纯文本。
        enable_safe_raw_content: 是否净化 HTML。
    """
    if not isinstance(data, dict) or process_fields not in data:
        raise ValueError(f"数据中未找到字段 '{process_fields}'")
    content = data[process_fields]
    if not isinstance(content, str):
        raise TypeError(f"字段 '{process_fields}' 不是字符串类型")
    output = dict(data)
    output.pop(CONTROL, None)
    for enabled, field, analyze in (
        (enable_clean_content, "clean_content", html_analyzer.extract_text),
        (enable_safe_raw_content, "safe_raw_content", html_analyzer.clean_html),
    ):
        if enabled:
            try:
                output[field] = analyze(content)
            except Exception as exc:
                logger.error("%s 处理失败，错误类型为 %s", field, type(exc).__name__)
                output[field] = None
    return output


def run(component: ComponentContext) -> dict:
    """对队列和字典使用相同的正文分析配置。

    Args:
        component: SDK 提供的接口、队列与取消信号。
    """
    enable_clean_content = component.get_config("clean_content", False)
    enable_safe_raw_content = component.get_config("safe_raw_content", False)
    process_fields = component.get_config("process_fields", "raw_content")
    queue_name = component.inputs.get("data_in", {}).get("value")
    if queue_name is not None and isinstance(queue_name, str):
        queue_names = [queue_name]
    elif isinstance(queue_name, list):
        queue_names = [q for q in queue_name if isinstance(q, str) and q]
    else:
        queue_names = []
    dict_value = component.inputs.get("dict_in", {}).get("value")

    has_queue_input = bool(queue_names)
    has_dict_input = bool(dict_value)

    processed_count = 0
    failed_count = 0
    handled_dict = None
    dict_error = None

    try:
        if has_queue_input:
            outputs = component.outputs.get("data_out")
            if not outputs.get("type") == "reference":
                raise ComponentFailure("输出数据类型错误")
            output_queue_names = outputs.get("value")
            if not output_queue_names:
                raise ComponentFailure("未找到输出数据")
            if isinstance(output_queue_names, str):
                output_queue_names = [output_queue_names]

            for queue_name in queue_names:
                logger.info(f"开始处理队列: {queue_name}")

                while True:
                    component.raise_if_cancelled()
                    message = component.rabbitmq.get_message(queue_name)
                    if not message:
                        break

                    try:
                        data = json.loads(message['body'])

                        try:
                            data = process_single_data(data, process_fields, enable_clean_content, enable_safe_raw_content)
                        except (ValueError, TypeError) as e:
                            logger.warning(f"{e}，跳过处理")
                            component.rabbitmq.ack_message(message['delivery_tag'])
                            continue

                        component.rabbitmq.process_data_events()
                        component.raise_if_cancelled()
                        success_count = component.rabbitmq.send_messages_batch(
                            output_queue_names,
                            data,
                            message_id=message.get("message_id"),
                        )

                        if success_count == len(output_queue_names):
                            component.rabbitmq.ack_message(message['delivery_tag'])
                            processed_count += 1
                            if processed_count % 10 == 0:
                                logger.info(f"已处理 {processed_count} 条消息")
                        else:
                            logger.error(f"发送消息失败，成功: {success_count}/{len(output_queue_names)}")
                            component.rabbitmq.nack_message(message['delivery_tag'], requeue=True)
                            failed_count += 1

                    except (ComponentCancelled, ComponentTimedOut, ReferenceStreamTransportError):
                        raise
                    except json.JSONDecodeError as e:
                        logger.error(f"消息解析失败: {e}")
                        component.rabbitmq.nack_message(message['delivery_tag'], requeue=False)
                        failed_count += 1
                    except Exception as e:
                        logger.error(f"处理消息时发生错误: {e}")
                        component.rabbitmq.nack_message(message['delivery_tag'], requeue=True)
                        failed_count += 1

            logger.info(f"队列处理完成，成功: {processed_count}，失败: {failed_count}")

        if has_dict_input:
            logger.info("开始处理字典输入")
            try:
                component.raise_if_cancelled()
                handled_dict = process_single_data(
                    dict_value, process_fields, enable_clean_content, enable_safe_raw_content
                )
                logger.info("字典处理完成")
            except (ComponentCancelled, ComponentTimedOut, ReferenceStreamTransportError):
                raise
            except Exception as e:
                logger.error(f"字典处理失败: {e}")
                dict_error = str(e)

        if has_queue_input and has_dict_input:
            if processed_count == 0 and dict_error:
                raise ComponentFailure(f"处理失败: 队列成功0条，字典处理失败: {dict_error}")
            else:
                result = {
                    "processed": processed_count,
                    "failed": failed_count
                }
                if handled_dict is not None:
                    result["dict_out"] = handled_dict
                return result
        elif has_queue_input:
            if processed_count == 0:
                raise ComponentFailure(f"队列处理失败: 成功0条，失败{failed_count}条")
            else:
                return {
                    "processed": processed_count,
                    "failed": failed_count
                }
        elif has_dict_input:
            if dict_error:
                raise ComponentFailure(f"字典处理失败: {dict_error}")
            else:
                return {
                    "dict_out": handled_dict
                }
        else:
            raise ComponentFailure("未提供任何输入数据")

    except (ComponentFailure, ComponentCancelled, ComponentTimedOut, ReferenceStreamTransportError):
        raise
    except Exception as e:
        logger.error(f"处理过程发生错误: {e}")
        raise ComponentFailure(f"处理过程发生错误: {str(e)}") from e
