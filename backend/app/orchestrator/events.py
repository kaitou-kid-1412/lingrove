"""Durable task events: write-through to MySQL, then fan-out to live SSE subscribers."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import redact
from app.db.models import TaskEvent
from app.infra.event_bus import get_event_bus

logger = logging.getLogger(__name__)


class EventSink:
    """Bound to one task. Every event is persisted first (so Last-Event-ID replay works),
    then published to the in-process bus for live viewers."""

    def __init__(self, session: AsyncSession, task_id: str, lock: asyncio.Lock | None = None) -> None:
        self.session = session
        self.task_id = task_id
        # AsyncSession is not concurrency-safe; concurrent batches funnel writes through this.
        self.lock = lock or asyncio.Lock()

    async def emit(self, event_type: str, payload: dict[str, Any] | None = None) -> TaskEvent:
        safe_payload = _redact_payload(payload or {})
        async with self.lock:
            row = TaskEvent(task_id=self.task_id, event_type=event_type, payload=safe_payload)
            self.session.add(row)
            await self.session.flush()
        get_event_bus().publish_nowait(
            self.task_id, {"id": row.id, "type": event_type, "payload": safe_payload}
        )
        return row


def _redact_payload(payload: Any) -> Any:
    if isinstance(payload, str):
        return redact(payload)
    if isinstance(payload, dict):
        return {k: _redact_payload(v) for k, v in payload.items()}
    if isinstance(payload, list):
        return [_redact_payload(v) for v in payload]
    return payload
