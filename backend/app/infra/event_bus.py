"""Task event bus: persist-then-publish so SSE subscribers can replay via Last-Event-ID."""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from typing import Any

logger = logging.getLogger(__name__)


class EventBus:
    """In-process pub/sub keyed by task id.

    Durability comes from the `task_events` table (written by the caller before publishing);
    this bus only wakes live subscribers. Swap for Redis Pub/Sub when running multiple instances.
    """

    def __init__(self) -> None:
        self._queues: dict[str, set[asyncio.Queue]] = defaultdict(set)

    def subscribe(self, task_id: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self._queues[task_id].add(q)
        return q

    def unsubscribe(self, task_id: str, q: asyncio.Queue) -> None:
        self._queues[task_id].discard(q)
        if not self._queues[task_id]:
            self._queues.pop(task_id, None)

    async def publish(self, task_id: str, event: dict[str, Any]) -> None:
        self.publish_nowait(task_id, event)

    def publish_nowait(self, task_id: str, event: dict[str, Any]) -> None:
        """Sync variant for callers already inside the event loop (put_nowait never blocks)."""
        for q in list(self._queues.get(task_id, ())):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:  # pragma: no cover - slow consumer; it can replay from DB
                logger.warning("event queue full for task %s; subscriber must replay", task_id)


_bus: EventBus | None = None


def get_event_bus() -> EventBus:
    global _bus
    if _bus is None:
        _bus = EventBus()
    return _bus
