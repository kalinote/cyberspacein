"""在 message_scale 合成索引上压测实际检索、首屏和上下文服务，不含附件传输。"""

import asyncio
import hashlib
import json
import math
import os
import resource
from time import perf_counter
from types import SimpleNamespace

from elasticsearch import AsyncElasticsearch
from motor.motor_asyncio import AsyncIOMotorClient

from app.db import elasticsearch, mongodb
from app.schemas.search import EntitySearchRequestSchema
from app.service.message import search_with_messages, stream
from app.service.message_window import close_window


async def benchmark():
    """预热后分场景运行十并发，记录服务延迟、内存和回收情况，失败时不跳过样本。"""
    mongo = AsyncIOMotorClient("mongodb://127.0.0.1:27017", serverSelectionTimeoutMS=3000)
    db = mongodb.mongodb_db = mongo.test_tg56_scale
    client = elasticsearch.es_client = AsyncElasticsearch("http://127.0.0.1:9200", request_timeout=20)
    try:
        token = os.environ["CSI_TEST_MESSAGE_CLUSTER"]
        if (not token or (await client.info())["cluster_uuid"] != token
                or not await client.indices.exists(index="tg56_test_only")
                or set(await client.indices.get_alias(name="message")) != {"message_v1"}
                or (await client.count(index="message"))["count"] != 1000100):
            raise SystemExit("缺少隔离集群标识或合成样本量不匹配")
        if not await db.tg56_test_only.find_one({"_id": token}):
            raise SystemExit("请先核实本机专用测试库，并预置相同哨兵")
        for n in range(100):
            await db.message_sources.update_one({"_id": f"telegram:{-70000-n}"}, {
                "$setOnInsert": {"user_id": "1", "account_id": "benchmark"},
            }, upsert=True)
        await db.message_windows.create_index("expires_at", expireAfterSeconds=0)
        await db.message_windows.create_index([("user", 1), ("expires_at", 1)])

        async def metrics():
            """读取当前测试别名的活跃检索上下文和 JVM 占用。"""
            index = (await client.indices.stats(index="message", metric="search"))["_all"]["total"]["search"]
            node = next(iter((await client.nodes.stats(metric="jvm,process"))["nodes"].values()))
            return {"contexts": index["open_contexts"], "heap_mib": node["jvm"]["mem"]["heap_used_in_bytes"] >> 20,
                    "api_max_rss_mib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024}

        async def worker(kind, i, count):
            """使用独立用户及窗口模拟顺序请求，每个首屏和检索都计入申请快照耗时。"""
            who = SimpleNamespace(id=f"test-{i}", is_system=True)
            times = []
            for j in range(count):
                start = perf_counter()
                if kind == "keyword":
                    params = EntitySearchRequestSchema(
                        entity_type=["message"], keywords=f"tag{(i + j * 10) % 250:03d}",
                        page_size=5, snapshot="start", sort_by="relevance",
                    )
                    page = await search_with_messages(client, params, who)
                    handle = page.snapshot
                    assert page.total == 4000 and len(page.items) == 5
                else:
                    position = 50000 + j * 700 + 17 * i
                    anchor = hashlib.md5(f"message:telegram:-70000:{position}".encode()).hexdigest()
                    page = await stream(who, "-70000", anchor=anchor if kind == "anchor" else None,
                                        limit=50, snapshot="start")
                    handle = page["snapshot"]
                    assert len(page["items"]) == 50
                    if kind == "anchor":
                        assert page["items"][25]["uuid"] == anchor
                    else:
                        assert page["items"][-1]["sequence"] == 100000
                times.append(round((perf_counter() - start) * 1000, 1))
                await close_window(client, who, handle)
            return times

        before = await metrics()
        print(json.dumps({"start": before}), flush=True)
        for kind, target in (("keyword", 1000), ("first", 800), ("anchor", 800)):
            await asyncio.gather(*(worker(kind, i, 2) for i in range(10)))
            trials = await asyncio.gather(*(worker(kind, i, 15) for i in range(10)))
            ordered = sorted(t for series in trials for t in series)
            p95 = ordered[math.ceil(len(ordered) * .95) - 1]
            print(json.dumps({"kind": kind, "count": len(ordered), "errors": 0, "median": ordered[len(ordered)//2],
                              "p95_ms": p95, "max": max(ordered), "target_met": p95 <= target,
                              **await metrics()}), flush=True)
        reader = SimpleNamespace(id="test-continuous", is_system=True)
        handle, edge = "start", None
        try:
            for turn in range(101):
                page = await stream(reader, "-70000", before=edge, limit=50, snapshot=handle)
                if turn:
                    assert handle == page["snapshot"]
                handle = page["snapshot"]
                edge = page["items"][0]["uuid"]
                end = 100000 - turn * 50
                assert [row["sequence"] for row in page["items"]] == list(range(end - 49, end + 1))
                if turn in (0, 10, 25, 50, 75, 100):
                    print(json.dumps({"turn": turn, "rows": (turn + 1) * 50, **await metrics()}), flush=True)
        finally:
            if handle != "start":
                await close_window(client, reader, handle)
        assert not await db.message_windows.count_documents({})
        final = await metrics()
        print(json.dumps({"closed": final}))
        assert final["contexts"] <= before["contexts"]
    finally:
        await client.close()
        mongo.close()


if __name__ == "__main__":
    asyncio.run(benchmark())
