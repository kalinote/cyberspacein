import logging
import json
import os
from typing import Callable, TYPE_CHECKING
from dotenv import load_dotenv

load_dotenv()

from csi_base_component_sdk import (
    ComponentCancelled,
    ComponentContext,
    ComponentFailure,
    ComponentTimedOut,
    ReferenceStreamTransportError,
)
from analyzer import html_analyzer
from analyzer.media_localizer import MediaLocalizer, OutputMedia
from csi_base_component_sdk.files import CONTROL, FileProtocolError

if TYPE_CHECKING:
    from csi_base_component_sdk import RabbitMQClient

logger = logging.getLogger("html_analyze")


def create_heartbeat_callback(
    rabbitmq: "RabbitMQClient | None",
    cancel_check: Callable[[], None] | None = None,
) -> Callable[[], None] | None:
    if rabbitmq is None and cancel_check is None:
        return None
    
    def heartbeat_callback():
        if cancel_check:
            cancel_check()
        if rabbitmq:
            rabbitmq.process_data_events()
        if cancel_check:
            cancel_check()
    
    return heartbeat_callback

def _parse_size_limit(size_str: str) -> int | None:
    """解析大小限制字符串，支持 M、MB、K、KB、G、GB 等单位，默认单位为字节"""
    if not size_str or not isinstance(size_str, str):
        return None
    
    size_str = size_str.strip().upper()
    if not size_str:
        return None
    
    try:
        if size_str.endswith('GB'):
            return int(float(size_str[:-2]) * 1024 * 1024 * 1024)
        elif size_str.endswith('G'):
            return int(float(size_str[:-1]) * 1024 * 1024 * 1024)
        elif size_str.endswith('MB'):
            return int(float(size_str[:-2]) * 1024 * 1024)
        elif size_str.endswith('M'):
            return int(float(size_str[:-1]) * 1024 * 1024)
        elif size_str.endswith('KB'):
            return int(float(size_str[:-2]) * 1024)
        elif size_str.endswith('K'):
            return int(float(size_str[:-1]) * 1024)
        else:
            return int(float(size_str))
    except (ValueError, TypeError):
        logger.warning(f"无法解析下载大小限制: {size_str}，将使用默认值")
        return None

def process_single_data(data, process_fields, enable_clean_content, enable_safe_raw_content, 
                        enable_media_localization, base_url_field, download_size_limit,
                        heartbeat_callback: Callable[[], None] | None = None,
                        media_localization_timeout_seconds: float = 600, files=None, forward=False):
    if process_fields not in data:
        raise ValueError(f"数据中未找到字段 '{process_fields}'")
    
    channel = files if getattr(files, "enabled", False) is True else None
    if not forward or not channel or not channel.forward:
        data.pop(CONTROL, None)
    content = data[process_fields]
    
    if not isinstance(content, str):
        raise TypeError(f"字段 '{process_fields}' 不是字符串类型")
    
    base_url = None
    if base_url_field and base_url_field in data:
        base_url = data[base_url_field]
        if base_url and not isinstance(base_url, str):
            logger.warning(f"base_url字段 '{base_url_field}' 的值不是字符串类型，忽略")
            base_url = None
    
    if enable_clean_content:
        try:
            data["clean_content"] = html_analyzer.extract_text(content)
            logger.debug("clean_content 处理完成")
        except Exception as e:
            logger.error(f"clean_content 处理失败: {e}")
            data["clean_content"] = None

    if enable_safe_raw_content:
        try:
            localizer = None
            cleaned_html = html_analyzer.clean_html(content)
            if enable_media_localization:
                links = html_analyzer.extract_resource_links(content)
                localizer = MediaLocalizer(
                    base_url=base_url,
                    download_size_limit=download_size_limit,
                    timeout_seconds=media_localization_timeout_seconds,
                )
                if channel and channel.check_storage(localizer.uploader.endpoint, localizer.uploader.bucket):
                    localizer.uploader.files, localizer.uploader.owner = channel, data
                data["safe_raw_content"] = localizer.localize(
                    cleaned_html, links, heartbeat_callback=heartbeat_callback
                )
                logger.debug("safe_raw_content 处理完成")
            else:
                data["safe_raw_content"] = cleaned_html
                logger.debug("safe_raw_content 处理完成")
            if channel and channel.enabled and data.get("entity_type") in ("article", "forum"):
                positions = OutputMedia(localizer.uploader.uploads if localizer else {}, localizer.attempted if localizer else set())
                try:
                    positions.feed(data["safe_raw_content"])
                    positions.close()
                    channel.publish(data, "collected_html", positions.items, forward=forward)
                except (ValueError, AssertionError, FileProtocolError):
                    if channel.required:
                        raise FileProtocolError("正文文件登记失败，未确认输入") from None
                    logger.warning("正文文件旁路登记失败，保留正文并等待补扫")
        except (ComponentCancelled, ComponentTimedOut, ReferenceStreamTransportError, FileProtocolError):
            raise
        except Exception as e:
            logger.error(f"safe_raw_content 处理失败: {e}")
            data["safe_raw_content"] = None

    return data

def run(component: ComponentContext) -> dict:
    if True:
        enable_clean_content = component.get_config("clean_content", False)
        enable_safe_raw_content = component.get_config("safe_raw_content", False)
        enable_media_localization = component.get_config("media_localization", False)
        process_fields = component.get_config("process_fields", "raw_content")
        base_url_field = component.get_config("base_url_field", None)
        
        download_size_limit_str = component.get_config("download_size_limit", "50M")
        download_size_limit = _parse_size_limit(download_size_limit_str)
        media_localization_timeout_seconds = float(
            component.get_config(
                "media_localization_timeout_seconds",
                os.getenv("MEDIA_LOCALIZATION_TIMEOUT_SECONDS", "600"),
            )
        )
        if media_localization_timeout_seconds <= 0:
            logger.warning("媒体本地化时间预算必须大于0秒，使用默认值600秒")
            media_localization_timeout_seconds = 600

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
                
                heartbeat_callback = create_heartbeat_callback(
                    component.rabbitmq,
                    component.raise_if_cancelled,
                )
                
                for queue_name in queue_names:
                    logger.info(f"开始处理队列: {queue_name}")
                    
                    while True:
                        message = component.rabbitmq.get_message(queue_name)
                        if not message:
                            break
                        
                        try:
                            data = json.loads(message['body'])
                            
                            try:
                                data = process_single_data(data, process_fields, enable_clean_content, enable_safe_raw_content,
                                                          enable_media_localization, base_url_field, download_size_limit,
                                                          heartbeat_callback=heartbeat_callback,
                                                          media_localization_timeout_seconds=media_localization_timeout_seconds,
                                                          files=getattr(component, "files", None), forward=True)
                            except (ValueError, TypeError) as e:
                                logger.warning(f"{e}，跳过处理")
                                component.rabbitmq.ack_message(message['delivery_tag'])
                                continue
                            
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
                                
                        except (ComponentCancelled, ComponentTimedOut, ReferenceStreamTransportError, FileProtocolError):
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
                    handled_dict = process_single_data(dict_value, process_fields, enable_clean_content, enable_safe_raw_content,
                                                       enable_media_localization, base_url_field, download_size_limit,
                                                       heartbeat_callback=create_heartbeat_callback(
                                                           None,
                                                           component.raise_if_cancelled,
                                                       ),
                                                       media_localization_timeout_seconds=media_localization_timeout_seconds,
                                                       files=getattr(component, "files", None))
                    logger.info("字典处理完成")
                except (ComponentCancelled, ComponentTimedOut, ReferenceStreamTransportError, FileProtocolError):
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
                
        except ComponentFailure:
            raise
        except ReferenceStreamTransportError:
            raise
        except Exception as e:
            logger.error(f"处理过程发生错误: {e}")
            raise ComponentFailure(f"处理过程发生错误: {str(e)}") from e
