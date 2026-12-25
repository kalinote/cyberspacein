# inputs.conditions 条件查询语法（用于 MongoDB / Elasticsearch 查询及 storage_filter 内存过滤）
#
# 逻辑组合：
#   { "$and": [ 条件1, 条件2, ... ] }
#   { "$or":  [ 条件1, 条件2, ... ] }
#
# 单条条件：{ "field": "字段名", "op": "操作符", "value": <值> }
#   exists / not_exists 无需 value
#
# 支持的操作符：
#   eq        等于
#   ne        不等于
#   gt        大于
#   lt        小于
#   gte       大于等于
#   lte       小于等于
#   in        在列表中（value 为数组）
#   contains  字符串包含（不区分大小写，MongoDB 为正则）
#   exists    字段存在（文档中含该字段）
#   not_exists 字段不存在
#
# 示例：筛选 snapshot 字段不存在的文档
#   { "$and": [ { "field": "snapshot", "op": "not_exists" } ] }

import logging
from typing import List, Dict, Any
from dotenv import load_dotenv

load_dotenv()

from csi_base_component_sdk import ComponentContext, ComponentFailure, RabbitMQClient
from csi_base_component_sdk.files import validate_target, without_manifests
from mongodb import MongoDBStorage
from elasticsearch_storage import ElasticsearchStorage
from redis_storage import RedisStorage
from file_storage import FileStorage

logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s] [%(levelname)s] %(message)s',
    datefmt='%H:%M:%S'
)
logger = logging.getLogger(__name__)

BATCH_SIZE = 100

_CONDITION_OPS = frozenset([
    'eq', 'ne', 'gt', 'lt', 'gte', 'lte', 'in', 'contains', 'exists', 'not_exists',
])
_CONDITION_OPS_NO_VALUE = frozenset(['exists', 'not_exists'])


def get_mongodb_config():
    import os
    return {
        'host': os.getenv('MONGODB_HOST', 'localhost'),
        'port': int(os.getenv('MONGODB_PORT', '27017')),
        'username': os.getenv('MONGODB_USERNAME', ''),
        'password': os.getenv('MONGODB_PASSWORD', ''),
        'database': os.getenv('MONGODB_DATABASE', 'default_db')
    }


def get_elasticsearch_config():
    import os
    return {
        'hosts': os.getenv('ELASTICSEARCH_HOSTS', 'http://localhost:9200'),
        'username': os.getenv('ELASTICSEARCH_USERNAME', ''),
        'password': os.getenv('ELASTICSEARCH_PASSWORD', '')
    }


def get_redis_config():
    import os
    return {
        'host': os.getenv('REDIS_HOST', 'localhost'),
        'port': int(os.getenv('REDIS_PORT', '6379')),
        'password': os.getenv('REDIS_PASSWORD', ''),
        'db': int(os.getenv('REDIS_DB', '0'))
    }


def get_input_queues(inputs: Dict[str, Any]) -> List[str]:
    data_in = inputs.get('data_in', {})
    if isinstance(data_in, dict) and data_in.get('type') == 'reference':
        value = data_in.get('value', [])
        if isinstance(value, list):
            return value
        elif isinstance(value, str):
            return [value]
    return []


def get_output_queues(outputs: Dict[str, Any]) -> List[str]:
    direct_out = outputs.get('direct_out', {})
    if isinstance(direct_out, dict) and direct_out.get('type') == 'reference':
        value = direct_out.get('value', [])
        if isinstance(value, list):
            return value
        elif isinstance(value, str):
            return [value]
    return []


def get_data_output_queues(outputs: Dict[str, Any]) -> List[str]:
    data_out = outputs.get('data_out', {})
    if isinstance(data_out, dict) and data_out.get('type') == 'reference':
        value = data_out.get('value', [])
        if isinstance(value, list):
            return value
        elif isinstance(value, str):
            return [value]
    return []


def get_conditions_from_inputs(inputs: Dict[str, Any]) -> Dict[str, Any]:
    conditions = inputs.get('conditions', {})
    if isinstance(conditions, dict):
        return conditions
    return {}


def _build_elasticsearch_condition(condition: Dict[str, Any]) -> Dict[str, Any]:
    if '$and' in condition:
        clauses = []
        for item in condition['$and']:
            clause = _build_elasticsearch_condition(item)
            if clause:
                clauses.append(clause)
        if clauses:
            return {"bool": {"must": clauses}}
        return None
    elif '$or' in condition:
        clauses = []
        for item in condition['$or']:
            clause = _build_elasticsearch_condition(item)
            if clause:
                clauses.append(clause)
        if clauses:
            return {"bool": {"should": clauses, "minimum_should_match": 1}}
        return None
    else:
        field = condition.get('field', '')
        op = condition.get('op', '')
        value = condition.get('value')
        
        if not field or op not in _CONDITION_OPS:
            return None
        
        if op == 'eq':
            return {"term": {field: value}}
        elif op == 'ne':
            return {"bool": {"must_not": [{"term": {field: value}}]}}
        elif op == 'gt':
            return {"range": {field: {"gt": value}}}
        elif op == 'lt':
            return {"range": {field: {"lt": value}}}
        elif op == 'gte':
            return {"range": {field: {"gte": value}}}
        elif op == 'lte':
            return {"range": {field: {"lte": value}}}
        elif op == 'in':
            if isinstance(value, list):
                return {"terms": {field: value}}
            else:
                return {"term": {field: value}}
        elif op == 'contains':
            return {"match": {field: value}}
        elif op == 'exists':
            return {"exists": {"field": field}}
        elif op == 'not_exists':
            return {"bool": {"must_not": [{"exists": {"field": field}}]}}
    
    return None


def build_elasticsearch_query(conditions: Dict[str, Any] = None) -> Dict[str, Any]:
    if not conditions:
        return {"match_all": {}}
    
    query = _build_elasticsearch_condition(conditions)
    if query:
        return query
    return {"match_all": {}}


def _build_mongodb_condition(condition: Dict[str, Any]) -> Dict[str, Any]:
    if '$and' in condition:
        clauses = []
        for item in condition['$and']:
            clause = _build_mongodb_condition(item)
            if clause:
                clauses.append(clause)
        if clauses:
            return {"$and": clauses}
        return {}
    elif '$or' in condition:
        clauses = []
        for item in condition['$or']:
            clause = _build_mongodb_condition(item)
            if clause:
                clauses.append(clause)
        if clauses:
            return {"$or": clauses}
        return {}
    else:
        field = condition.get('field', '')
        op = condition.get('op', '')
        value = condition.get('value')
        
        if not field or op not in _CONDITION_OPS:
            return {}
        
        if op == 'eq':
            return {field: value}
        elif op == 'ne':
            return {field: {"$ne": value}}
        elif op == 'gt':
            return {field: {"$gt": value}}
        elif op == 'lt':
            return {field: {"$lt": value}}
        elif op == 'gte':
            return {field: {"$gte": value}}
        elif op == 'lte':
            return {field: {"$lte": value}}
        elif op == 'in':
            if isinstance(value, list):
                return {field: {"$in": value}}
            else:
                return {field: value}
        elif op == 'contains':
            return {field: {"$regex": str(value), "$options": "i"}}
        elif op == 'exists':
            return {field: {"$exists": True}}
        elif op == 'not_exists':
            return {field: {"$exists": False}}
    
    return {}


def build_mongodb_query(conditions: Dict[str, Any] = None) -> Dict[str, Any]:
    if not conditions:
        return {}
    
    query = _build_mongodb_condition(conditions)
    return query


def _evaluate_condition(doc: Dict[str, Any], condition: Dict[str, Any]) -> bool:
    if '$and' in condition:
        for item in condition['$and']:
            if not _evaluate_condition(doc, item):
                return False
        return True
    elif '$or' in condition:
        for item in condition['$or']:
            if _evaluate_condition(doc, item):
                return True
        return False
    else:
        field = condition.get('field', '')
        op = condition.get('op', '')
        value = condition.get('value')
        
        if not field or op not in _CONDITION_OPS:
            return True
        
        if op in _CONDITION_OPS_NO_VALUE:
            if op == 'exists':
                return field in doc
            return field not in doc
        
        doc_value = doc.get(field)
        
        if op == 'eq':
            return doc_value == value
        elif op == 'ne':
            return doc_value != value
        elif op == 'gt':
            return isinstance(doc_value, (int, float)) and isinstance(value, (int, float)) and doc_value > value
        elif op == 'lt':
            return isinstance(doc_value, (int, float)) and isinstance(value, (int, float)) and doc_value < value
        elif op == 'gte':
            return isinstance(doc_value, (int, float)) and isinstance(value, (int, float)) and doc_value >= value
        elif op == 'lte':
            return isinstance(doc_value, (int, float)) and isinstance(value, (int, float)) and doc_value <= value
        elif op == 'in':
            if isinstance(value, list):
                return doc_value in value
            else:
                return doc_value == value
        elif op == 'contains':
            return isinstance(doc_value, str) and isinstance(value, str) and value in doc_value
        
        return True


def build_redis_filter(conditions: Dict[str, Any]):
    if not conditions:
        return None
    
    def filter_func(doc: Dict[str, Any]) -> bool:
        return _evaluate_condition(doc, conditions)
    
    return filter_func


def build_file_filter(conditions: Dict[str, Any]):
    return build_redis_filter(conditions)


def filter_documents(documents: List[Dict[str, Any]], conditions: Dict[str, Any]) -> List[Dict[str, Any]]:
    if not conditions:
        return documents
    
    filter_func = build_redis_filter(conditions)
    if filter_func:
        return [doc for doc in documents if filter_func(doc)]
    return documents


def process_messages(
    rabbitmq: RabbitMQClient,
    messages: List[Dict[str, Any]],
    target: str,
    target_name: str,
    output_queues: List[str],
    conditions: Dict[str, Any] = None,
    storage_filter: bool = False
):
    mongodb_config = get_mongodb_config()
    elasticsearch_config = get_elasticsearch_config()
    redis_config = get_redis_config()
    
    validate_target(target, target_name)
    selected_messages = messages
    if storage_filter and conditions:
        filter_func = build_redis_filter(conditions)
        if filter_func:
            selected_messages = [
                item for item in messages if filter_func(item['body'])
            ]

    message_bodies = [without_manifests(item['body']) for item in selected_messages]
    message_ids = [item.get('message_id') for item in selected_messages]
    
    if not message_bodies:
        return 0, 0
    
    try:
        if target == 'rabbitmq':
            pass
        elif target == 'mongodb':
            storage = MongoDBStorage(**mongodb_config)
            try:
                storage.connect()
                storage.insert_documents(target_name, message_bodies)
            finally:
                storage.close()
        
        elif target == 'elasticsearch':
            storage = ElasticsearchStorage(**elasticsearch_config)
            try:
                storage.connect()
                storage.index_documents(target_name, message_bodies)
            finally:
                storage.close()
        
        elif target == 'redis':
            storage = RedisStorage(**redis_config)
            try:
                storage.connect()
                storage.set_documents(target_name, message_bodies)
            finally:
                storage.close()
        
        elif target == 'file':
            storage = FileStorage()
            storage.append_documents(target_name, message_bodies)
        
        else:
            logger.warning(f"未知的目标类型: {target}")
            return 0, len(message_bodies)
        
        publish_queues = list(output_queues)
        if target == 'rabbitmq':
            publish_queues.insert(0, target_name)
        if publish_queues and not rabbitmq.publish_messages(
            list(dict.fromkeys(publish_queues)),
            message_bodies,
            message_ids=message_ids,
        ):
            raise RuntimeError("RabbitMQ 批量发布未获得确认")
        
        return len(message_bodies), 0
    
    except Exception as e:
        logger.error(f"批量处理消息失败: {e}")
        return 0, len(message_bodies)


def read_from_storage(
    rabbitmq: RabbitMQClient,
    target: str,
    target_name: str,
    conditions: Dict[str, Any] = None,
    batch_size: int = 0,
    include_message_ids: bool = False,
    include_delivery_tags: bool = False,
) -> (
    List[Dict[str, Any]]
    | tuple[List[Dict[str, Any]], List[str | None]]
    | tuple[List[Dict[str, Any]], List[str | None], List[int]]
):
    """从目标存储读取数据。

    RabbitMQ 来源可选择返回未确认的 delivery tag，由调用方在下游
    fan-out 获得 Publisher Confirm 后统一 ACK；失败时则重新入队。
    """
    mongodb_config = get_mongodb_config()
    elasticsearch_config = get_elasticsearch_config()
    redis_config = get_redis_config()
    
    validate_target(target, target_name)
    documents = []
    message_ids: List[str | None] = []
    pending_delivery_tags: List[int] = []
    
    try:
        if target == 'rabbitmq':
            all_messages = []
            while True:
                messages = rabbitmq.read_messages(target_name, BATCH_SIZE)
                if not messages:
                    break
                all_messages.extend([msg['body'] for msg in messages])
                message_ids.extend(msg.get('message_id') for msg in messages)
                delivery_tags = [msg['delivery_tag'] for msg in messages]
                if include_delivery_tags:
                    pending_delivery_tags.extend(delivery_tags)
                else:
                    rabbitmq.ack_all_message(delivery_tags)
            documents = all_messages
        
        elif target == 'mongodb':
            storage = MongoDBStorage(**mongodb_config)
            try:
                storage.connect()
                query = build_mongodb_query(conditions)
                documents = storage.query_documents(target_name, query, batch_size)
            finally:
                storage.close()
        
        elif target == 'elasticsearch':
            storage = ElasticsearchStorage(**elasticsearch_config)
            try:
                storage.connect()
                query = build_elasticsearch_query(conditions)
                documents = storage.query_documents(target_name, query, batch_size)
            finally:
                storage.close()
        
        elif target == 'redis':
            storage = RedisStorage(**redis_config)
            try:
                storage.connect()
                filter_func = None
                documents = storage.query_documents(target_name, filter_func, batch_size)
            finally:
                storage.close()
        
        elif target == 'file':
            storage = FileStorage()
            filter_func = None
            documents = storage.query_documents(target_name, filter_func, batch_size)
        
        else:
            logger.warning(f"未知的目标类型: {target}")
            if include_delivery_tags:
                return [], [], []
            return ([], []) if include_message_ids else []
    
    except Exception as e:
        logger.error(f"从存储读取数据失败: {e}")
        raise
    
    documents = without_manifests(documents)
    if include_delivery_tags:
        if len(message_ids) != len(documents):
            message_ids = [None] * len(documents)
        return documents, message_ids, pending_delivery_tags
    if include_message_ids:
        if len(message_ids) != len(documents):
            message_ids = [None] * len(documents)
        return documents, message_ids
    return documents


def run(base_component: ComponentContext) -> dict:
    try:
        if True:
            config = base_component.config
            inputs = base_component.inputs if hasattr(base_component, 'inputs') else {}
            outputs = base_component.outputs if hasattr(base_component, 'outputs') else {}
            
            target = config.get('target', '')
            target_name = config.get('target_name', '')
            
            validate_target(target, target_name)
            if not target or not target_name:
                raise ComponentFailure("配置缺少target或target_name")
            
            input_queues = get_input_queues(inputs)
            direct_output_queues = get_output_queues(outputs)
            data_output_queues = get_data_output_queues(outputs)
            conditions = get_conditions_from_inputs(inputs)
            storage_filter = config.get('storage_filter', False)
            
            logger.info(f"目标类型: {target}, 目标名称: {target_name}")
            if input_queues:
                logger.info(f"输入队列: {input_queues}")
            if direct_output_queues:
                logger.info(f"直接输出队列: {direct_output_queues}")
            if data_output_queues:
                logger.info(f"数据输出队列: {data_output_queues}")
            if conditions:
                logger.info("查询条件已配置")
            if storage_filter:
                logger.info("存储过滤已启用")
            
            total_processed = 0
            total_success = 0
            total_errors = 0
            
            if input_queues:
                batch_number = 0
                
                for queue_name in input_queues:
                    logger.info(f"开始处理队列: {queue_name}")
                    
                    while True:
                        messages = base_component.rabbitmq.read_messages(queue_name, BATCH_SIZE)
                        
                        if not messages:
                            logger.info(f"队列 {queue_name} 处理完成")
                            break
                        
                        batch_number += 1
                        logger.info(f"批次 {batch_number}: 读取到 {len(messages)} 条消息")
                        
                        success_count, error_count = process_messages(
                            base_component.rabbitmq,
                            messages,
                            target,
                            target_name,
                            direct_output_queues,
                            conditions if conditions else None,
                            storage_filter
                        )
                        
                        delivery_tags = [msg['delivery_tag'] for msg in messages]
                        if error_count > 0:
                            for tag in delivery_tags:
                                base_component.rabbitmq.nack_message(tag, requeue=True)
                        else:
                            base_component.rabbitmq.ack_all_message(delivery_tags)
                        
                        total_processed += success_count + error_count
                        total_success += success_count
                        total_errors += error_count
                        if success_count:
                            base_component.mark_successful_result()
                        
                        progress = min(90, batch_number * 10)
                        base_component.report_progress(
                            progress,
                            f"已处理 {total_processed} 条消息，成功 {total_success} 条，失败 {total_errors} 条"
                        )
            
            if data_output_queues:
                logger.info("开始从存储读取数据")

                batch_size = config.get('batch_size', 0)
                
                query_conditions = None
                if conditions and target in ['mongodb', 'elasticsearch']:
                    query_conditions = conditions
                elif target in ['rabbitmq', 'redis', 'file']:
                    logger.info(f"目标类型 {target} 不支持条件查询，将读取全部数据")
                    query_conditions = None
                
                try:
                    documents, message_ids, delivery_tags = read_from_storage(
                        base_component.rabbitmq,
                        target,
                        target_name,
                        query_conditions,
                        batch_size if batch_size > 0 else 0,
                        include_message_ids=True,
                        include_delivery_tags=True,
                    )
                    
                    logger.info(f"从存储读取到 {len(documents)} 条数据")
                    
                    if documents:
                        if not base_component.rabbitmq.publish_messages(
                            data_output_queues,
                            documents,
                            message_ids=message_ids,
                        ):
                            for tag in delivery_tags:
                                base_component.rabbitmq.nack_message(
                                    tag,
                                    requeue=True,
                                )
                            raise ComponentFailure("数据输出未获得 RabbitMQ 确认")
                        if delivery_tags:
                            base_component.rabbitmq.ack_all_message(
                                delivery_tags
                            )
                        for queue_name in data_output_queues:
                            logger.info(f"已将 {len(documents)} 条数据输出到队列: {queue_name}")
                    
                    total_processed += len(documents)
                    total_success += len(documents)
                
                except Exception as e:
                    logger.error(f"从存储读取数据失败: {e}")
                    total_errors += 1
                    raise
            
            if not input_queues and not data_output_queues:
                raise ComponentFailure("未配置输入队列或数据输出队列")
            
            logger.info(f"处理完成: 总计 {total_processed} 条，成功 {total_success} 条，失败 {total_errors} 条")
            
            return {
                "total_processed": total_processed,
                "total_success": total_success,
                "total_errors": total_errors
            }
    
    except ComponentFailure:
        raise
    except KeyboardInterrupt as exc:
        raise ComponentFailure("组件运行已被中断") from exc
    except Exception as e:
        logger.error(f"程序执行失败: {e}", exc_info=True)
        raise ComponentFailure(f"程序执行失败: {e}") from e
