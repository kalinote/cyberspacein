"""Redis 只传送会话通知，订阅端按 MongoDB 游标读取真实事件。"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from loguru import logger

from app.core.config import settings
from app.db.redis import get_redis
from app.models.agent.sse_event import NanobotAgentSseEventModel
from app.service.analyst.events import PRIVATE_EVENTS, public_event


class EventQueue(asyncio.Queue):
    """有界订阅队列。慢消费者收到明确的重新同步通知。"""

    def __init__(self):
        super().__init__(maxsize=settings.NANOBOT_SSE_QUEUE_CAPACITY)
        self.last_seq = 0
        self.replaying = False
        self.resync = False
        self.peak = 0

    def offer(self, payload: dict) -> bool:
        """已入队的相同序号不重复分发，积压时丢弃未确认副本并请求重新读取。"""
        seq = payload.get("id")
        if self.resync or (type(seq) is int and seq <= self.last_seq):
            return False
        if self.full():
            while not self.empty():
                self.get_nowait()
            self.resync = True
            self.put_nowait({"event": "resync", "data": {"reason": "overflow"}})
            return False
        self.put_nowait(payload)
        self.peak = max(self.peak, self.qsize())
        if type(seq) is int:
            self.last_seq = seq
        return True


@dataclass
class AnalystEventSubscription:
    """一个独立的事件订阅，游标始终对应本会话。"""

    key: str
    cursor: str
    queue: EventQueue
    agent_id: str
    session_id: str
    task: asyncio.Task | None = None

    async def close(self) -> None:
        """取消阻塞读取并释放连接。"""
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
            self.task = None


class AnalystEventBus:
    """按会话发通知，Redis 断连或通知丢失时定期从 MongoDB 补齐。"""

    _namespace = "csi:analyst:events"
    _batches: dict[tuple, tuple[list, asyncio.Task]] = {}

    @classmethod
    def stream_key(cls, agent_id: str, session_id: str) -> str:
        """构造按会话隔离的 Redis Stream key。"""
        return f"{cls._namespace}:{agent_id}:{session_id}"

    @classmethod
    async def publish(cls, *, agent_id: str, session_id: str, event: str, data: Any, seq: int | None = None) -> bool:
        """禁止将正文、审批参数及内部推理复制到 Redis。"""
        redis = get_redis()
        if redis is None or not seq or event in PRIVATE_EVENTS:
            return False
        owner = (asyncio.get_running_loop(), id(redis))
        if owner not in cls._batches:
            items = []
            cls._batches[owner] = (items, asyncio.create_task(
                cls._publish_batch(redis, owner, items), name="批量发送分析事件通知",
            ))
        items, task = cls._batches[owner]
        items.append((cls.stream_key(agent_id, session_id), event, seq))
        if len(items) >= 64:
            cls._batches.pop(owner)
        return await asyncio.shield(task)

    @classmethod
    async def _publish_batch(cls, redis, owner: tuple, items: list) -> bool:
        """聚合同时就绪的通知，取消某一订阅不影响其他会话的持久化通知。

        Args:
            redis: 当前连接池。
            owner: 事件循环和连接池的组合标识。
            items: 只含会话键、事件类型和已提交序号的待发送记录。

        Returns:
            当前批次的 Redis 应答是否成功，失败时仍由数据库对账。
        """
        try:
            await asyncio.sleep(0.003)
        finally:
            if owner in cls._batches and cls._batches[owner][0] is items:
                cls._batches.pop(owner)
        try:
            async with asyncio.timeout(1), redis.pipeline(transaction=False) as batch:
                for key, event, seq in items:
                    batch.xadd(key, {"event": event, "seq": str(seq)},
                               maxlen=settings.NANOBOT_EVENT_STREAM_MAXLEN, approximate=True)
                    batch.expire(key, settings.NANOBOT_EVENT_STREAM_TTL_SECONDS)
                await batch.execute()
            return True
        except Exception:
            logger.warning("实时通知暂不可用，将按会话游标补发")
            return False

    @classmethod
    async def prepare_subscription(cls, agent_id: str, session_id: str, queue: EventQueue) -> AnalystEventSubscription:
        """先捕获通知上界，首次对账不依赖 Redis 可达性。"""
        key = cls.stream_key(agent_id, session_id)
        cursor = "0-0"
        redis = get_redis()
        if redis is not None:
            try:
                async with asyncio.timeout(1):
                    latest = await redis.xrevrange(key, count=1)
                    if latest:
                        cursor = latest[0][0]
            except Exception:
                logger.warning("读取实时游标失败，改用持久记录")
        return AnalystEventSubscription(key, cursor, queue, agent_id, session_id)

    @classmethod
    def start_subscription(cls, subscription: AnalystEventSubscription, backlog: list) -> None:
        """订阅交接时立即按已确认上界对账。"""
        subscription.task = asyncio.create_task(cls._pump(subscription, backlog), name=f"分析事件订阅:{subscription.key}")

    @classmethod
    async def _pump(cls, subscription: AnalystEventSubscription, backlog: list) -> None:
        """按持久序号顺序读取，消费缓慢时通过客户端最后确认的游标恢复。"""
        queue = subscription.queue
        for item in backlog:
            await queue.put(item)
        backlog.clear()
        queue.replaying = False
        while not queue.resync:
            try:
                query = {"agent_id": subscription.agent_id, "session_id": subscription.session_id,
                         "seq": {"$gt": queue.last_seq}, "event": {"$nin": list(PRIVATE_EVENTS)}}
                rows = await NanobotAgentSseEventModel.find(query).sort("+seq").limit(64).to_list()
                for row in rows:
                    if queue.resync:
                        return
                    if row.seq <= queue.last_seq:
                        continue
                    item = {"event": row.event, "data": public_event(row.event, row.data), "id": row.seq}
                    if not queue.full():
                        queue.offer(item)
                        continue
                    # 独立补发协程可以等待读取，避免大段历史在第一条到达客户端前反复溢出。
                    queue.replaying = True
                    try:
                        async with asyncio.timeout(15):
                            await queue.put(item)
                        queue.last_seq = row.seq
                    except TimeoutError:
                        queue.offer(item)
                    finally:
                        queue.replaying = False
                if len(rows) == 64:
                    continue
            except Exception:
                logger.warning("会话事件对账暂时失败，稍后重试")
                await asyncio.sleep(1)
                continue
            redis = get_redis()
            if redis is None:
                await asyncio.sleep(0.5)
                continue
            try:
                async with asyncio.timeout(3):
                    batches = await redis.xread({subscription.key: subscription.cursor}, count=128, block=1500)
                for _, records in batches or []:
                    if records:
                        subscription.cursor = records[-1][0]
            except Exception:
                logger.warning("实时通知服务不可用，继续按持久序号对账")
                await asyncio.sleep(0.5)
