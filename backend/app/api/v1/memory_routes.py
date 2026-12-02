"""REST endpoints for long-term project memory and episodic experience (M3)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import get_session
from app.db.models import EpisodicMemory, Project, ProjectMemory
from app.memory.retrieval import (
    list_episodic_memories,
    record_episodic,
)
from app.memory.store import (
    MEMORY_TYPES,
    delete_memory,
    get_memory,
    load_project_memories,
    set_memory_active,
    upsert_memory,
)

router = APIRouter(prefix="/api/v1", tags=["memory"])


# ------------------------------------------------------------------ schemas
class MemoryCreate(BaseModel):
    memory_type: str = Field(pattern="^(convention|glossary|ignore_rule)$")
    mem_key: str = Field(min_length=1, max_length=255)
    mem_value: dict[str, Any] = Field(default_factory=dict)
    source: str = "human_verified"


class MemoryUpdate(BaseModel):
    mem_value: dict[str, Any] | None = None
    is_active: bool | None = None


class EpisodicCreate(BaseModel):
    framework: str = Field(min_length=2, max_length=32)
    error_signature: str = Field(min_length=1, max_length=255)
    code_pattern: str = ""
    root_cause: str = ""
    fix_strategy: str = ""


def _memory_out(row: ProjectMemory) -> dict[str, Any]:
    return {
        "id": row.id,
        "project_id": row.project_id,
        "memory_type": row.memory_type,
        "mem_key": row.mem_key,
        "mem_value": row.mem_value or {},
        "source": row.source,
        "embedding": row.embedding,
        "version": row.version,
        "is_active": row.is_active,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _episodic_out(row: EpisodicMemory) -> dict[str, Any]:
    return {
        "id": row.id,
        "framework": row.framework,
        "error_signature": row.error_signature,
        "code_pattern": row.code_pattern,
        "root_cause": row.root_cause,
        "fix_strategy": row.fix_strategy,
        "hit_count": row.hit_count,
        "success_count": row.success_count,
        "fail_count": row.fail_count,
        "is_active": row.is_active,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


async def _require_project(session: AsyncSession, project_id: str) -> Project:
    project = (
        await session.execute(select(Project).where(Project.id == project_id))
    ).scalar_one_or_none()
    if project is None:
        raise HTTPException(404, "project not found")
    return project


# ------------------------------------------------------------------ long-term memory
@router.get("/memory/types")
async def memory_types() -> dict[str, Any]:
    return {"types": list(MEMORY_TYPES)}


@router.get("/projects/{project_id}/memories")
async def list_memories(
    project_id: str,
    memory_type: str | None = None,
    include_inactive: bool = False,
    session: AsyncSession = Depends(get_session),
):
    await _require_project(session, project_id)
    if memory_type and memory_type not in MEMORY_TYPES:
        raise HTTPException(400, f"unknown memory_type: {memory_type}")
    rows = await load_project_memories(session, project_id, memory_type=memory_type)
    if include_inactive:
        stmt = select(ProjectMemory).where(ProjectMemory.project_id == project_id)
        if memory_type:
            stmt = stmt.where(ProjectMemory.memory_type == memory_type)
        ordered = stmt.order_by(ProjectMemory.memory_type, ProjectMemory.mem_key)
        rows = list((await session.execute(ordered)).scalars())
    return [_memory_out(row) for row in rows]


@router.post("/projects/{project_id}/memories", status_code=201)
async def create_memory(
    project_id: str, body: MemoryCreate, session: AsyncSession = Depends(get_session)
):
    await _require_project(session, project_id)
    row = await upsert_memory(
        session,
        project_id=project_id,
        memory_type=body.memory_type,
        mem_key=body.mem_key,
        mem_value=body.mem_value,
        source=body.source,
    )
    await session.commit()
    await session.refresh(row)
    return _memory_out(row)


@router.patch("/memories/{memory_id}")
async def update_memory(
    memory_id: str, body: MemoryUpdate, session: AsyncSession = Depends(get_session)
):
    row = await get_memory(session, memory_id)
    if row is None:
        raise HTTPException(404, "memory not found")
    if body.mem_value is not None:
        row.mem_value = body.mem_value
        row.version = (row.version or 1) + 1
        row.source = "human_verified"
    if body.is_active is not None:
        row.is_active = body.is_active
    await session.commit()
    await session.refresh(row)
    return _memory_out(row)


@router.delete("/memories/{memory_id}", status_code=204)
async def remove_memory(memory_id: str, session: AsyncSession = Depends(get_session)):
    if not await delete_memory(session, memory_id):
        raise HTTPException(404, "memory not found")
    await session.commit()


# ------------------------------------------------------------------ episodic memory
@router.get("/episodic-memories")
async def list_episodic(
    framework: str | None = None,
    q: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
):
    rows = await list_episodic_memories(session, framework=framework, q=q, limit=limit)
    return [_episodic_out(row) for row in rows]


@router.post("/episodic-memories", status_code=201)
async def create_episodic(body: EpisodicCreate, session: AsyncSession = Depends(get_session)):
    row = await record_episodic(
        session,
        framework=body.framework,
        error_signature=body.error_signature,
        code_pattern=body.code_pattern,
        root_cause=body.root_cause,
        fix_strategy=body.fix_strategy,
        success=True,
    )
    await session.commit()
    await session.refresh(row)
    return _episodic_out(row)


@router.post("/episodic-memories/{memory_id}/deactivate")
async def deactivate_episodic(memory_id: str, session: AsyncSession = Depends(get_session)):
    from app.db.models import EpisodicMemory as Row

    row = (await session.execute(select(Row).where(Row.id == memory_id))).scalar_one_or_none()
    if row is None:
        raise HTTPException(404, "episodic memory not found")
    row.is_active = False
    await session.commit()
    return _episodic_out(row)


# keep the import used even if the deactivate endpoint above changes shape
_ = (set_memory_active,)
