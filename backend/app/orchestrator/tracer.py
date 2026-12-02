"""Minimal tracer: parent/child spans with latency + token accounting, persisted to trace_spans."""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tokens import TokenUsage
from app.db.models import TraceSpan

logger = logging.getLogger(__name__)


@dataclass
class Span:
    span_id: int | None
    name: str
    span_type: str
    parent_id: int | None
    started: float
    model_name: str = ""
    usage: TokenUsage = field(default_factory=TokenUsage)
    status: str = "ok"
    metadata: dict[str, Any] = field(default_factory=dict)
    latency_ms: int = 0

    def to_dict(self) -> dict:
        return {
            "id": self.span_id,
            "name": self.name,
            "type": self.span_type,
            "parent_id": self.parent_id,
            "latency_ms": self.latency_ms,
            "prompt_tokens": self.usage.prompt_tokens,
            "completion_tokens": self.usage.completion_tokens,
            "cached_tokens": self.usage.cached_tokens,
            "cost_usd": round(self.usage.cost_usd, 6),
            "status": self.status,
            "metadata": self.metadata,
        }


class Tracer:
    """Thread-free, async-safe-enough tracer bound to one task run.

    Spans are inserted as they finish, so the trace is queryable while the task is running.
    """

    def __init__(
        self, trace_id: str, task_id: str, session: AsyncSession, lock: asyncio.Lock | None = None
    ) -> None:
        self.trace_id = trace_id
        self.task_id = task_id
        self.session = session
        self.total = TokenUsage()
        self.lock = lock or asyncio.Lock()

    async def _persist(self, span: Span) -> None:
        row = TraceSpan(
            trace_id=self.trace_id,
            task_id=self.task_id,
            parent_id=span.parent_id,
            span_name=span.name,
            span_type=span.span_type,
            model_name=span.model_name,
            prompt_tokens=span.usage.prompt_tokens,
            completion_tokens=span.usage.completion_tokens,
            cached_tokens=span.usage.cached_tokens,
            cost_usd=span.usage.cost_usd,
            latency_ms=span.latency_ms,
            status=span.status,
            metadata_=span.metadata,
        )
        try:
            async with self.lock:
                self.session.add(row)
                await self.session.flush()
            span.span_id = row.id
        except Exception:  # pragma: no cover - observability must never break the task
            logger.exception("failed to persist span %s", span.name)

    @asynccontextmanager
    async def span(
        self,
        name: str,
        span_type: str = "stage",
        parent: Span | None = None,
        model_name: str = "",
        metadata: dict[str, Any] | None = None,
    ):
        span = Span(
            span_id=None,
            name=name,
            span_type=span_type,
            parent_id=parent.span_id if parent else None,
            started=time.monotonic(),
            model_name=model_name,
            metadata=metadata or {},
        )
        try:
            yield span
        except Exception as exc:
            span.status = "error"
            span.metadata["error"] = type(exc).__name__
            raise
        finally:
            span.latency_ms = int((time.monotonic() - span.started) * 1000)
            self.total.add(span.usage)
            await self._persist(span)
