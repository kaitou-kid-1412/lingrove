"""Persistence + governance for long-term project memory.

Long-term memory is scoped to a project and has three types:

* `convention`   - naming/style/framework conventions the agent must follow
* `glossary`     - domain term -> target-language translation (human verified wins)
* `ignore_rule`  - paths or exact text sites that must NOT be internationalised

Governance: a memory inferred automatically can never overwrite one a human verified.
Every value change bumps `version` so the UI/audit trail can tell how the memory evolved.
"""

from __future__ import annotations

import hashlib
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ProjectMemory

MEMORY_TYPES = ("convention", "glossary", "ignore_rule")

# Sources ordered by trust. Unknown sources are treated as machine-inferred.
SOURCE_PRIORITY = {
    "auto_inferred": 1,
    "agent_inferred": 1,
    "human_verified": 2,
}


def normalize_source(source: str | None) -> str:
    value = (source or "auto_inferred").strip().lower()
    return value if value in SOURCE_PRIORITY else "auto_inferred"


def memory_key(memory_type: str, *parts: str) -> str:
    """Stable key for a memory row, truncated to the column width."""
    raw = "|".join(p for p in parts if p is not None)
    if memory_type == "glossary":
        # Keep the term readable: it is what a reviewer searches for.
        key = raw[:200]
    else:
        key = raw
    if len(key) <= 255:
        return key
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
    return raw[:230] + ":" + digest


async def get_memory(session: AsyncSession, memory_id: str) -> ProjectMemory | None:
    return (
        await session.execute(select(ProjectMemory).where(ProjectMemory.id == memory_id))
    ).scalar_one_or_none()


async def upsert_memory(
    session: AsyncSession,
    *,
    project_id: str,
    memory_type: str,
    mem_key: str,
    mem_value: dict[str, Any],
    source: str = "auto_inferred",
) -> ProjectMemory:
    """Insert or update a memory, respecting the confidence hierarchy.

    Returns the winning row (which may be the old human-verified one when the new value is
    machine-inferred: we never silently downgrade a reviewer's decision).
    """
    if memory_type not in MEMORY_TYPES:
        raise ValueError(f"unknown memory_type: {memory_type}")
    incoming = normalize_source(source)
    key = mem_key[:255]
    rows = (
        (
            await session.execute(
                select(ProjectMemory).where(
                    ProjectMemory.project_id == project_id,
                    ProjectMemory.memory_type == memory_type,
                    ProjectMemory.mem_key == key,
                )
            )
        )
        .scalars()
        .all()
    )
    existing = rows[0] if rows else None
    if existing is None:
        row = ProjectMemory(
            project_id=project_id,
            memory_type=memory_type,
            mem_key=key,
            mem_value=mem_value,
            source=incoming,
            is_active=True,
        )
        session.add(row)
        await session.flush()
        return row

    existing_priority = SOURCE_PRIORITY.get(normalize_source(existing.source), 1)
    incoming_priority = SOURCE_PRIORITY[incoming]
    if existing_priority > incoming_priority:
        # Human decision stays authoritative; keep the row active.
        if not existing.is_active:
            existing.is_active = True
        return existing
    if existing_priority == incoming_priority and existing.mem_value == mem_value:
        return existing
    existing.mem_value = mem_value
    existing.source = incoming
    existing.version = (existing.version or 1) + 1
    existing.is_active = True
    await session.flush()
    return existing


async def set_memory_active(
    session: AsyncSession, memory_id: str, active: bool
) -> ProjectMemory | None:
    row = await get_memory(session, memory_id)
    if row is None:
        return None
    row.is_active = active
    await session.flush()
    return row


async def delete_memory(session: AsyncSession, memory_id: str) -> bool:
    row = await get_memory(session, memory_id)
    if row is None:
        return False
    await session.delete(row)
    await session.flush()
    return True


async def load_project_memories(
    session: AsyncSession, project_id: str, *, memory_type: str | None = None
) -> list[ProjectMemory]:
    stmt = select(ProjectMemory).where(
        ProjectMemory.project_id == project_id, ProjectMemory.is_active.is_(True)
    )
    if memory_type:
        stmt = stmt.where(ProjectMemory.memory_type == memory_type)
    ordered = stmt.order_by(ProjectMemory.memory_type, ProjectMemory.mem_key)
    return list((await session.execute(ordered)).scalars())
