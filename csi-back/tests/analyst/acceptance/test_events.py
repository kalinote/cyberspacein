"""游标交接、慢消费、实时通知降级与固定负载回放。"""

import asyncio
import json
from collections import Counter
from datetime import datetime, timedelta
from statistics import quantiles
from time import monotonic
from uuid import uuid4

import pytest
from redis.asyncio import Redis

from app.core.config import settings
from app.service.analyst import context, event_bus
from app.service.analyst.event_bus import AnalystEventBus, EventQueue
from app.service.analyst.events import append_event
from app.service.analyst.service import AnalystService as Service


async def test_cursor_boundary_ttl_and_overflow(database, runtime, monkeypatch):
    """F02 历史上界固定，新到正文和终态由对账补齐，溢出明确重同步。"""
    ref = await Service.start_agent("agent", "问题", initiator_user_id="user")
    key = ("agent", ref.session_id)
    common = {"agent_id": "agent", "session_id": ref.session_id, "run_id": ref.run_id}
    await Service.broadcast_sse("agent", "stream", {**common, "delta": "开"})
    await Service.broadcast_sse("agent", "stream", {**common, "delta": "始"})
    await Service.broadcast_sse("agent", "stream_end", common)
    await Service.broadcast_sse("agent", "reasoning_stream", {**common, "delta": "不得外发"})
    queue = await Service.subscribe(*key, limit=2, cursor_mode=True)
    try:
        page = [await queue.get() for _ in range(3)]
        assert [e["event"] for e in page] == ["stream", "stream_end", "replay_end"]
        assert page[0]["data"]["delta"] == "开始" and page[0]["id"] == 3
        marker = page[2]["data"]
        assert marker["through_seq"] == 4 and marker["has_older"]
        await append_event(*key, "result", {**common, "status": "completed"}, False)
        await append_event(*key, "result", {**common, "status": "completed"}, False)
        live = await asyncio.wait_for(queue.get(), timeout=3)
        assert live["id"] == 5 and live["event"] == "result"
        earlier = await Service.subscribe(*key, before_seq=marker["first_seq"], through_seq=marker["through_seq"],
                                          limit=2, cursor_mode=True)
        assert [(await earlier.get())["id"] for _ in range(2)] == [1, 2]
        assert not (await earlier.get())["data"]["has_older"]
    finally:
        await Service.unsubscribe(*key, queue)
    queue = await Service.subscribe(*key, cursor_mode=True, after_seq=3)
    try:
        assert [(await queue.get())["id"] for _ in range(2)] == [4, 5]
        assert (await queue.get())["event"] == "replay_end" and queue.empty()
    finally:
        await Service.unsubscribe(*key, queue)
    await database.nanobot_agent_sse_events.delete_many({"session_id": ref.session_id, "seq": {"$lte": 3}})
    queue = await Service.subscribe(*key, cursor_mode=True, after_seq=1)
    try:
        snapshot = await queue.get()
        assert snapshot["event"] == "snapshot" and snapshot["data"]["expired"]
        assert snapshot["data"]["through_seq"] == 5
    finally:
        await Service.unsubscribe(*key, queue)
    monkeypatch.setattr(settings, "NANOBOT_SSE_QUEUE_CAPACITY", 16)
    queue = await Service.subscribe(*key, cursor_mode=True, after_seq=5)
    try:
        for n in range(18):
            await Service.broadcast_sse("agent", "progress", {**common, "index": n})
        assert queue.peak == 16 and queue.resync
        assert (await queue.get())["event"] == "resync"
    finally:
        await Service.unsubscribe(*key, queue)


async def test_redis_notifications_private_and_reconciled(database, runtime, monkeypatch):
    """真实 Redis 只保存通知；中断后另一实例写入仍可补发。"""
    namespace = "csi:analysis:test:" + uuid4().hex
    client = Redis.from_url(settings.REDIS_URL, password=settings.REDIS_PASSWORD or None,
                            decode_responses=True, socket_connect_timeout=3)
    ref = await Service.start_agent("agent", "测试", initiator_user_id="user")
    key = ("agent", ref.session_id)
    monkeypatch.setattr(AnalystEventBus, "_namespace", namespace)
    monkeypatch.setattr(event_bus, "get_redis", lambda: client)
    redis_key = AnalystEventBus.stream_key(*key)
    assert not await client.exists(redis_key)
    queue = await Service.subscribe(*key, cursor_mode=True, after_seq=2)
    try:
        assert (await queue.get())["event"] == "replay_end"
        payload = {"session_id": ref.session_id, "approval_request_id": "first", "payload": {"secret": "受限数据"}}
        seq = await append_event(*key, "approval_required", payload, False)
        assert await AnalystEventBus.publish(agent_id=key[0], session_id=key[1], event="approval_required",
                                              data=payload, seq=seq)
        live = await asyncio.wait_for(queue.get(), timeout=4)
        assert live["data"] == payload
        assert not await AnalystEventBus.publish(agent_id=key[0], session_id=key[1], event="debug_prompt",
                                                 data=payload, seq=90)
        records = await client.xrange(redis_key)
        assert len(records) == 1 and set(records[0][1]) == {"event", "seq"} and "受限数据" not in str(records)
        monkeypatch.setattr(event_bus, "get_redis", lambda: None)
        end = await append_event(*key, "result", {"run_id": ref.run_id, "status": "failed"}, False)
        assert (await asyncio.wait_for(queue.get(), timeout=4))["id"] == end
        assert queue.empty()
    finally:
        await Service.unsubscribe(*key, queue)
        if redis_key.startswith(namespace + ":"):
            await client.delete(redis_key)
        await client.aclose()


@pytest.mark.parametrize("trial", range(1, 4))
async def test_fixed_output_benchmark(trial, monkeypatch):
    """F03 同速发送二十路各一千个短增量，计数存储调用并测量本地排队延迟。"""
    counters = Counter()
    first, started, queues, old_first = {}, {}, {}, {}
    baseline = Counter()

    async def persist(*, session_id, data, event, **kwargs):
        """把网络存储替换为计数器，测量合并器自身开销。"""
        counters[session_id] += 1
        if event == "stream":
            first.setdefault(session_id, (monotonic() - started[session_id]) * 1000)
        return counters[session_id]

    async def notify(**kwargs):
        """记录每次通知与持久事件相同的序号。"""
        assert kwargs["seq"] == counters[kwargs["session_id"]]
        return False

    async def emit(session_id):
        """按固定速率输入相同内容，同时按旧分配规则计算基线。"""
        start = last_flush = started[session_id] = monotonic()
        size = 0
        for i in range(1000):
            if i % 10 == 0:
                await asyncio.sleep(max(0, start + i / 2000 - monotonic()))
            baseline[session_id] += 1
            old_first.setdefault(session_id, (monotonic() - start) * 1000)
            size += 1
            if size >= 2048 or monotonic() - last_flush >= 0.2:
                baseline[session_id] += 1
                size = 0
                last_flush = monotonic()
            await Service.broadcast_sse("test", "stream", {"session_id": session_id, "delta": "文"},
                                        first_delta=i == 0)
        baseline[session_id] += int(size > 0)
        await Service._flush_stream_buffer("test", session_id)

    monkeypatch.setattr(Service, "_persist_sse_event", persist)
    monkeypatch.setattr(AnalystEventBus, "publish", notify)
    for number in range(20):
        queues[str(number)] = EventQueue()
    monkeypatch.setattr(Service, "_sse_subscribers", {("test", key): [queue] for key, queue in queues.items()})
    await asyncio.gather(*(emit(key) for key in queues))
    for queue in queues.values():
        assert not queue.resync
        assert "".join(queue.get_nowait()["data"]["delta"] for _ in range(queue.qsize())) == "文" * 1000
    p95 = quantiles(first.values(), n=100, method="inclusive")[94]
    old_p95 = quantiles(old_first.values(), n=100, method="inclusive")[94]
    peak = max(q.peak for q in queues.values())
    print(json.dumps({"trial": trial, "baseline": sum(baseline.values()), "candidate": sum(counters.values()),
                      "baseline_p95_ms": round(old_p95, 2), "first_p95_ms": round(p95, 2), "peak": peak, "capacity": settings.NANOBOT_SSE_QUEUE_CAPACITY}))
    assert len(first) == 20 and p95 - old_p95 <= 200
    assert sum(counters.values()) <= sum(baseline.values()) * 0.2
    assert peak <= settings.NANOBOT_SSE_QUEUE_CAPACITY


@pytest.mark.parametrize("remote", [False, True], ids=["local", "separate"])
async def test_fixed_output_storage_benchmark(database, monkeypatch, remote):
    """用真实存储核对三轮合并写入、通知数、首段入队延迟和回放完整性。"""
    prefix = "csi:analysis:test:" + uuid4().hex
    client = Redis.from_url(settings.REDIS_URL, password=settings.REDIS_PASSWORD or None,
                            decode_responses=True, socket_connect_timeout=3)
    monkeypatch.setattr(AnalystEventBus, "_namespace", prefix)
    monkeypatch.setattr(event_bus, "get_redis", lambda: client)
    queues, listeners = {}, {}
    monkeypatch.setattr(Service, "_sse_subscribers", queues)
    monkeypatch.setattr(Service, "_owned_run_leases", {})
    keys = []
    starts, first, allocated_at, saved_at, notified_at = {}, {}, {}, {}, {}
    persist = Service._persist_sse_event
    publish = AnalystEventBus.publish

    async def timed_write(**kwargs):
        """记录进入存储和完成持久化的首段时刻。"""
        sid = kwargs["session_id"]
        allocated_at.setdefault(sid, (monotonic() - starts[sid]) * 1000)
        seq = await persist(**kwargs)
        saved_at.setdefault(sid, (monotonic() - starts[sid]) * 1000)
        return seq

    async def timed_notice(**kwargs):
        """记录首个通知应答，分离数据持久化与通知开销。"""
        result = await publish(**kwargs)
        sid = kwargs["session_id"]
        notified_at.setdefault(sid, (monotonic() - starts[sid]) * 1000)
        return result

    monkeypatch.setattr(Service, "_persist_sse_event", timed_write)
    monkeypatch.setattr(AnalystEventBus, "publish", timed_notice)

    async def old_first_chunk(sid):
        """复现 96ffbf6 的首增量路径，后续增量不影响首段耗时，避免向测试服务写入六万次。"""
        key = AnalystEventBus.stream_key("legacy", sid)
        keys.append(key)
        if remote:
            received = asyncio.create_task(client.xread({key: "0-0"}, count=1, block=4000))
        start = monotonic()
        row = await database.nanobot_agent_sse_event_state.find_one_and_update(
            {"_id": f"legacy:{sid}"}, {"$inc": {"last_seq": 1}, "$set": {"updated_at": datetime.now()}},
            upsert=True, return_document=True,
        )
        await client.xadd(key, {"event": "stream", "seq": str(row["last_seq"]),
                                "data": json.dumps({"session_id": sid, "delta": "文"}, ensure_ascii=False)},
                          maxlen=settings.NANOBOT_EVENT_STREAM_MAXLEN, approximate=True)
        await client.expire(key, settings.NANOBOT_EVENT_STREAM_TTL_SECONDS)
        if remote:
            assert await received
        return (monotonic() - start) * 1000

    async def first_event(queue, sid):
        """独立读取首段，避免将生产者等待后续通知的耗时计入首段入队时间。"""
        record = await asyncio.wait_for(queue.get(), timeout=5)
        first[sid] = (monotonic() - starts[sid]) * 1000
        return record

    async def produce(session_id):
        """使用与内存对照组完全相同的定时与负载。"""
        key = ("bench", session_id)
        if remote:
            queue = listeners[session_id].queue
            context.current_run_id.set(session_id)
            context.current_run_lease_token.set("sample")
        else:
            queue = EventQueue()
            queues[key] = [queue]
        started = starts[session_id] = monotonic()
        consumer = asyncio.create_task(first_event(queue, session_id))
        for i in range(1000):
            if i % 10 == 0:
                await asyncio.sleep(max(0, started + i / 2000 - monotonic()))
            await Service.broadcast_sse("bench", "stream", {"session_id": session_id, "delta": "文"},
                                        first_delta=i == 0)
        await Service._flush_stream_buffer(*key)
        if remote:
            expected = await client.xlen(AnalystEventBus.stream_key(*key))
            async with asyncio.timeout(8):
                while queue.last_seq < expected:
                    await asyncio.sleep(0.01)
        assert not queue.resync
        records = [await consumer] + [queue.get_nowait() for _ in range(queue.qsize())]
        assert "".join(row["data"]["delta"] for row in records) == "文" * 1000
        return [row["id"] for row in records], queue.peak

    try:
        for trial in range(1, 4):
            sessions = [f"round-{trial}-{n}" for n in range(20)]
            trial_keys = [AnalystEventBus.stream_key("bench", sid) for sid in sessions]
            keys.extend(trial_keys)
            assert not await client.exists(*trial_keys)
            # 两组均使用同一池，预热与真实的用户输入和排队事件相同。
            await asyncio.gather(*(database.nanobot_agent_sse_event_state.find_one(
                {"_id": f"warm:{sid}"}) for sid in sessions))
            await asyncio.gather(*(client.ping() for _ in sessions))
            legacy = await asyncio.gather(*(old_first_chunk(sid) for sid in sessions))
            baseline_p95 = quantiles(legacy, n=100, method="inclusive")[94]
            if remote:
                # 独立 Worker 数据路径不共享订阅表，必须经过租约检查、Redis 通知和读端回查。
                await database.nanobot_runs.insert_many([
                    {"_id": sid, "agent_id": "bench", "session_id": sid, "generation": 1, "active": True,
                     "status": "running", "desired_state": "running", "lease_token": "sample",
                     "lease_expires_at": datetime.now() + timedelta(minutes=2)} for sid in sessions
                ])
                Service._owned_run_leases.update(dict.fromkeys(sessions, "sample"))
                subscriptions = await asyncio.gather(*(
                    AnalystEventBus.prepare_subscription("bench", sid, EventQueue()) for sid in sessions
                ))
                for sub in subscriptions:
                    listeners[sub.session_id] = sub
                    AnalystEventBus.start_subscription(sub, [])
                await asyncio.sleep(0.2)
            results = await asyncio.gather(*(produce(sid) for sid in sessions))
            saved = await database.nanobot_agent_sse_events.find({
                "session_id": {"$in": sessions}
            }).sort("seq", 1).to_list(None)
            sequences = await database.nanobot_agent_sse_event_state.find({
                "_id": {"$in": [f"bench:{sid}" for sid in sessions]}
            }).to_list(None)
            notices = await asyncio.gather(*(client.xlen(key) for key in trial_keys))
            assert len(sequences) == 20
            allocated = sum(row["last_seq"] for row in sequences)
            assert allocated == len(saved) == sum(notices) <= 20_000 * 0.2
            for sid, (seqs, _), count in zip(sessions, results, notices, strict=True):
                rows = [row for row in saved if row["session_id"] == sid]
                assert seqs == [row["seq"] for row in rows] == list(range(1, count + 1))
                assert "".join(row["data"]["delta"] for row in rows) == "文" * 1000
            p95 = quantiles([first[sid] for sid in sessions], n=100, method="inclusive")[94]
            peak = max(row[1] for row in results)
            timings = {key: round(quantiles([series[sid] for sid in sessions], n=100, method="inclusive")[94], 2)
                       for key, series in (("started", allocated_at), ("saved", saved_at), ("notified", notified_at))}
            print(json.dumps({"storage_trial": trial, "separate": remote, "allocations": allocated,
                              "notifications": sum(notices),
                              "baseline_p95_ms": round(baseline_p95, 2), "milestones_ms": timings,
                              "first_p95_ms": round(p95, 2), "peak": peak, "capacity": settings.NANOBOT_SSE_QUEUE_CAPACITY}))
            assert p95 - baseline_p95 <= 200 and peak <= settings.NANOBOT_SSE_QUEUE_CAPACITY
            queues.clear()
            await asyncio.gather(*(sub.close() for sub in listeners.values()))
            listeners.clear()
    finally:
        await asyncio.gather(*(sub.close() for sub in listeners.values()))
        if keys and all(key.startswith(prefix + ":") for key in keys):
            await client.delete(*keys)
        await client.aclose()


@pytest.mark.parametrize("from_subscription", [False, True])
async def test_lost_lease_cannot_emit_buffered_body(database, runtime, monkeypatch, from_subscription):
    """租约刚好在正文合并期间过期时，旧进程不再发出迟到片段。"""
    from app.service.analyst.runtime_store import AnalystRuntimeStore

    ref = await Service.start_agent("agent", "验证迟到事件", initiator_user_id="user")
    run = await AnalystRuntimeStore.claim_next("old")
    monkeypatch.setitem(Service._owned_run_leases, run.id, run.lease_token)
    run_token = context.current_run_id.set(run.id)
    lease = context.current_run_lease_token.set(run.lease_token)
    monkeypatch.setattr(settings, "NANOBOT_SSE_FLUSH_MS", 1000)
    try:
        assert await Service.broadcast_sse("agent", "stream", {"session_id": ref.session_id, "delta": "旧输出"})
        await database.nanobot_runs.update_one({"_id": run.id}, {"$set": {"lease_token": "new"}})
        if from_subscription:
            run_context = context.current_run_id.set(None)
            lease_context = context.current_run_lease_token.set(None)
            try:
                queue = await Service.subscribe("agent", ref.session_id, cursor_mode=True, before_seq=99)
                assert queue.qsize() == 3
            finally:
                context.current_run_id.reset(run_context)
                context.current_run_lease_token.reset(lease_context)
        else:
            await Service._flush_stream_buffer("agent", ref.session_id)
        assert not await Service.broadcast_sse("agent", "progress", {"session_id": ref.session_id})
        assert not await database.nanobot_agent_sse_events.find_one({"event": {"$in": ["progress", "stream"]}})
    finally:
        context.current_run_lease_token.reset(lease)
        context.current_run_id.reset(run_token)


async def test_reconnect_backlog_larger_than_queue(database, runtime, monkeypatch):
    """丢失多页大于队列容量的历史时，首次恢复应能持续取得进展且事件保持有序。"""
    monkeypatch.setattr(settings, "NANOBOT_SSE_QUEUE_CAPACITY", 16)
    ref = await Service.start_agent("agent", "恢复长历史", initiator_user_id="user")
    key = ("agent", ref.session_id)
    await database.nanobot_agent_sse_events.insert_many([
        {"agent_id": "agent", "session_id": ref.session_id, "event": "stream", "seq": n,
         "created_at": datetime.now(), "data": {"session_id": ref.session_id, "delta": str(n)}}
        for n in range(3, 100)
    ])
    queue = await Service.subscribe(*key, cursor_mode=True, after_seq=2, limit=8)
    try:
        async with asyncio.timeout(8):
            while not queue.full():
                await asyncio.sleep(0.01)
            ids = []
            while len(ids) < 97:
                event = await queue.get()
                assert event["event"] != "resync"
                if event["event"] == "replay_end":
                    assert event["data"]["catching_up"] and event["data"]["through_seq"] == 99
                else:
                    ids.append(event["id"])
                await asyncio.sleep(0)
            assert ids == list(range(3, 100)) and queue.peak == queue.maxsize
    finally:
        await Service.unsubscribe(*key, queue)


async def test_redis_notice_batch_is_bounded_and_survives_cancellation(monkeypatch):
    """同时发送超过一个批次的通知，单个调用取消不影响同批其他会话。"""
    from unittest.mock import AsyncMock, MagicMock

    redis = MagicMock()
    pipeline = MagicMock(execute=AsyncMock())
    redis.pipeline.return_value.__aenter__.return_value = pipeline
    monkeypatch.setattr(event_bus, "get_redis", lambda: redis)
    tasks = [asyncio.create_task(AnalystEventBus.publish(
        agent_id="agent", session_id=str(n), event="status", data={"private": "不应出现"}, seq=1,
    )) for n in range(70)]
    await asyncio.sleep(0)
    tasks[0].cancel()
    outcomes = await asyncio.gather(*tasks, return_exceptions=True)
    assert isinstance(outcomes[0], asyncio.CancelledError)
    assert outcomes[1:] == [True] * 69
    assert redis.pipeline.call_count == 2 and not AnalystEventBus._batches
    assert pipeline.xadd.call_count == pipeline.expire.call_count == 70
    assert "不应出现" not in str(pipeline.xadd.call_args_list)
