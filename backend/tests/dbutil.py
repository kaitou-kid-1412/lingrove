"""Shared test helpers.

The suite defaults to a throwaway SQLite file per test. When `TEST_DB_URL` points at a
MySQL schema (parity check), the schema is reused across tests, so every table must be
cleared between them — otherwise `select(...).scalar_one()` finds rows from earlier tests.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

# Child tables first; TRUNCATE is refused while a FK still references a row, and
# MySQL's FOREIGN_KEY_CHECKS toggle is the only portable way to reset everything.
_ORDER = (
    "trace_spans",
    "agent_steps",
    "task_events",
    "task_batches",
    "task_checkpoints",
    "i18n_tasks",
    "project_memories",
    "episodic_memories",
    "eval_results",
    "eval_runs",
    "projects",
)


async def reset_tables(engine: AsyncEngine) -> None:
    """Delete every row so each test starts from a clean schema."""
    if engine.dialect.name == "sqlite":
        async with engine.begin() as conn:
            for table in _ORDER:
                await conn.execute(text(f"DELETE FROM {table}"))
        return
    async with engine.begin() as conn:
        await conn.execute(text("SET FOREIGN_KEY_CHECKS=0"))
        try:
            for table in _ORDER:
                await conn.execute(text(f"TRUNCATE TABLE {table}"))
        finally:
            await conn.execute(text("SET FOREIGN_KEY_CHECKS=1"))
