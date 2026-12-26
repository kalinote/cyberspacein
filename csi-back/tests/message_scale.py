"""TG-6 专用无网络容器的合成数据。仅向显式核实的空测试别名写入，禁止接入业务库。"""

import hashlib
import os
from datetime import datetime, timedelta, timezone

from elasticsearch import Elasticsearch
from elasticsearch.helpers import streaming_bulk


def samples():
    """生成 100 个会话和 100 万条消息，包含同秒、回复、重复裸编号和媒体样例。"""
    for n in range(100):
        cid = str(-70000 - n)
        start = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(days=n)
        size = 100000 if not n else 9000 if n <= 90 else 10000
        shared = dict(platform="Telegram", spider_name="telegram", entity_type="message", conversation_id=cid,
                      conversation_name=f"隔离会话 {n}", conversation_type="group", data_version=1)
        for i in range(size + 1):
            key = f"telegram:{cid}:{i}" if i else f"telegram:conversation:{cid}"
            uid = hashlib.md5(("message:" + key).encode()).hexdigest()
            dt = start + timedelta(seconds=i // 2)
            clock = int(dt.timestamp() * 1_000_000)
            text = f"合成样本 {n} 序号 {i} 主题 tag{i % 250:03d}" if i else "隔离压测"
            doc = dict(shared, uuid=uid, record_type="message" if i else "conversation", source_id=key,
                       crawled_at=dt.isoformat(), clean_content=text, content_clock=clock, observation_clock=clock,
                       content_hash=hashlib.sha256(text.encode()).hexdigest(), highlight=i == 101, nsfw=False)
            if i:
                doc.update(message_id=str(i), sequence=i, publish_at=dt.isoformat(), message_type="text",
                           sender_type="user", sender_id=str(100 + i % 200), sender_name=f"样本账号{i % 200}",
                           content_blocks=[{"type": "text", "text": text}])
                if i % 10 == 2:
                    doc["reply_to"] = {"source_id": f"telegram:{cid}:{i-1}"}
                if i % 20 == 3:
                    doc.update(message_type="file", media_resources=[{
                        "type": "file", "role": "attachment", "size": 4096, "file_name": f"sample-{i}.pdf",
                        "media_id": str(i), "mime_type": "application/pdf",
                    }])
            yield {"_op_type": "create", "_index": "message", "_id": uid, "_source": doc}


if __name__ == "__main__":
    # 必须先由独立测试环境按存储组件的真实映射创建空别名和哨兵。
    with Elasticsearch("http://127.0.0.1:9200", request_timeout=60) as client:
        token = os.environ["CSI_TEST_MESSAGE_CLUSTER"]
        if (not token or client.info()["cluster_uuid"] != token or not client.indices.exists(index="tg56_test_only")
                or set(client.indices.get_alias(name="message")) != {"message_v1"} or client.count(index="message")["count"]):
            raise SystemExit("仅允许在已确认且为空的本机隔离测试索引运行")
        count = 0
        for ok, _ in streaming_bulk(client, samples(), chunk_size=1000, require_alias=True, raise_on_error=False):
            if not ok:
                raise RuntimeError("合成数据写入失败")
            count += 1
            if count % 100000 == 0:
                print("已写入", count, flush=True)
        client.indices.refresh(index="message")
        assert count == client.count(index="message")["count"] == 1000100
        print("合成会话和消息总数", count, flush=True)
