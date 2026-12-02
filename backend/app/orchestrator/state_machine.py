"""Task state machine: allowed transitions and CAS-guarded status updates."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import I18nTask

# Anything not listed here is rejected at the boundary (same discipline as a workflow engine).
TRANSITIONS: dict[str, set[str]] = {
    "PENDING": {"CLONING", "FAILED", "CANCELLED"},
    "CLONING": {"PLANNING", "FAILED", "CANCELLED"},
    "PLANNING": {"PROCESSING", "FAILED", "CANCELLED"},
    "PROCESSING": {"VERIFYING", "WAITING_APPROVAL", "FAILED", "CANCELLED"},
    # PUSHING is reachable only on the post-approval re-verify path (human edits applied).
    "VERIFYING": {"WAITING_APPROVAL", "PUSHING", "PROCESSING", "FAILED", "CANCELLED"},
    # VERIFYING is allowed after approval because human edits are re-validated before pushing.
    "WAITING_APPROVAL": {"VERIFYING", "PUSHING", "PROCESSING", "FAILED", "CANCELLED"},
    "PUSHING": {"SUCCEEDED", "FAILED", "CANCELLED"},
}
TERMINAL_STATES = {"SUCCEEDED", "FAILED", "CANCELLED"}


class InvalidTransition(Exception):
    pass


def can_transition(current: str, target: str) -> bool:
    if current == target:
        return True
    return target in TRANSITIONS.get(current, set())


async def set_status(
    session: AsyncSession,
    task: I18nTask,
    status: str,
    *,
    stage: str | None = None,
    error_code: str = "",
    error_msg: str = "",
) -> bool:
    """CAS update: succeeds only if the row still has the status we read.

    Returns False when another worker moved the task first (lost the race).
    """
    if not can_transition(task.status, status):
        raise InvalidTransition(f"{task.status} -> {status} is not allowed")
    # Naive local time, matching the DB's NOW() defaults (created_at/updated_at).
    now = datetime.now()
    values: dict = {"status": status, "version": task.version + 1}
    if stage:
        values["current_stage"] = stage
    if status == "FAILED":
        values["error_code"] = error_code
        values["error_msg"] = error_msg[:2000]
        values["finished_at"] = now
    elif status in TERMINAL_STATES:
        values["finished_at"] = now
    if status == "CLONING" and not task.started_at:
        values["started_at"] = now

    result = await session.execute(
        update(I18nTask).where(I18nTask.id == task.id, I18nTask.version == task.version).values(**values)
    )
    if result.rowcount == 0:
        return False
    task.status = status
    task.version += 1
    if stage:
        task.current_stage = stage
    if status == "FAILED":
        task.error_code = error_code
        task.error_msg = values["error_msg"]
        task.finished_at = now
    elif status in TERMINAL_STATES:
        task.finished_at = now
    if status == "CLONING" and not task.started_at:
        task.started_at = now
    return True


async def claim_task(session: AsyncSession, task_id: str) -> I18nTask | None:
    """Atomically move PENDING -> CLONING so only one worker picks the task up."""
    from sqlalchemy import select

    task = (await session.execute(select(I18nTask).where(I18nTask.id == task_id))).scalar_one_or_none()
    if task is None or task.status != "PENDING":
        return None
    ok = await set_status(session, task, "CLONING", stage="CLONE")
    await session.commit()
    return task if ok else None
