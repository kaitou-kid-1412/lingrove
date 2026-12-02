"""Task worker: picks up PENDING tasks (CAS claim) and runs the Hybrid workflow in-process.

Single-instance friendly: a background asyncio task polls the DB. Multi-instance safe because
claim_task only succeeds for one worker per task (optimistic-lock on version).
"""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.core.llm import get_llm
from app.db.base import get_session_factory
from app.db.models import I18nTask
from app.orchestrator.state_machine import claim_task
from app.orchestrator.workflow import I18nWorkflow

logger = logging.getLogger(__name__)
POLL_SECONDS = 2.0


class TaskWorker:
    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self.running: set[str] = set()

    async def start(self) -> None:
        self._stop.clear()
        await recover_interrupted_tasks()
        self._task = asyncio.create_task(self._loop(), name="i18n-task-worker")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self._poll_once()
            except Exception:  # pragma: no cover - worker must survive anything
                logger.exception("worker poll failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=POLL_SECONDS)
            except asyncio.TimeoutError:
                pass

    async def _poll_once(self) -> None:
        async with get_session_factory()() as session:
            rows = (
                await session.execute(select(I18nTask.id).where(I18nTask.status == "PENDING").limit(5))
            ).all()
        for (task_id,) in rows:
            if task_id in self.running:
                continue
            asyncio.create_task(self._run_one(task_id), name=f"i18n-task-{task_id[:8]}")

    async def _run_one(self, task_id: str) -> None:
        self.running.add(task_id)
        try:
            async with get_session_factory()() as session:
                task = await claim_task(session, task_id)
                if task is None:
                    return
                # Re-fetch with the project relation eager-loaded (async SQLAlchemy forbids lazy loads).
                task = (
                    await session.execute(
                        select(I18nTask).options(selectinload(I18nTask.project)).where(I18nTask.id == task_id)
                    )
                ).scalar_one()
                wf = I18nWorkflow(session, task, get_llm(), project=task.project)
                result = await wf.run()
                logger.info("task %s -> %s at %s", task_id, result.status, result.stage)
        except Exception as exc:
            # An unexpected exception must never leave the task stuck in a running state: it
            # would be un-retryable and invisible to the UI. Mark it FAILED so the user can retry.
            logger.exception("task %s crashed", task_id)
            await _mark_crashed(task_id, exc)
        finally:
            self.running.discard(task_id)


# States a task can only be in while a worker is actively driving it.
ACTIVE_STATES = ("CLONING", "PLANNING", "PROCESSING", "VERIFYING", "PUSHING")


async def _mark_crashed(task_id: str, exc: Exception) -> None:
    """Best-effort FAILED marker for a task whose worker coroutine crashed."""
    try:
        async with get_session_factory()() as session:
            task = (
                await session.execute(select(I18nTask).where(I18nTask.id == task_id))
            ).scalar_one_or_none()
            if task is None or task.status not in ACTIVE_STATES:
                return  # already terminal, or waiting for a human
            from app.orchestrator.state_machine import set_status

            await set_status(
                session,
                task,
                "FAILED",
                error_code="WORKER_CRASHED",
                error_msg=f"{type(exc).__name__}: {exc}"[:2000],
            )
            await session.commit()
    except Exception:  # pragma: no cover - nothing more we can do
        logger.exception("could not mark crashed task %s as FAILED", task_id)


async def recover_interrupted_tasks() -> int:
    """On worker start, fail tasks left mid-flight by a previous process (crash / restart).

    They cannot resume in-process (their in-memory state is gone), so the honest state is
    FAILED with a precise code; `POST /tasks/{id}/retry` re-runs them from scratch. Tasks in
    WAITING_APPROVAL are waiting on a human, not on a worker, and are left untouched.
    """
    from app.orchestrator.state_machine import set_status

    recovered = 0
    async with get_session_factory()() as session:
        rows = (
            (await session.execute(select(I18nTask).where(I18nTask.status.in_(ACTIVE_STATES))))
            .scalars()
            .all()
        )
        for task in rows:
            try:
                await set_status(
                    session,
                    task,
                    "FAILED",
                    error_code="WORKER_RESTARTED",
                    error_msg=f"worker restarted while the task was in {task.status} "
                    f"(stage {task.current_stage}); retry to re-run",
                )
                recovered += 1
            except Exception:
                logger.exception("could not recover task %s", task.id)
        await session.commit()
    if recovered:
        logger.warning("recovered %d interrupted task(s) on worker start", recovered)
    return recovered


_worker: TaskWorker | None = None


def get_worker() -> TaskWorker:
    global _worker
    if _worker is None:
        _worker = TaskWorker()
    return _worker


async def run_task_now(task_id: str) -> None:
    """Run a single task immediately (used by tests / the API when the worker is not running)."""
    await get_worker()._run_one(task_id)
