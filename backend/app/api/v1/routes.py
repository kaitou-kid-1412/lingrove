"""REST + SSE routes for projects, tasks, approvals and traces."""

from __future__ import annotations

import asyncio
import json
import shutil
import uuid
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import case, delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.core.llm import get_llm
from app.core.security import encrypt_secret
from app.db.base import get_session, get_session_factory
from app.db.models import (
    AgentStep,
    I18nTask,
    Project,
    ProjectMemory,
    TaskBatch,
    TaskCheckpoint,
    TaskEvent,
    TraceSpan,
)
from app.infra.artifact_store import LocalArtifactStore
from app.infra.event_bus import get_event_bus
from app.orchestrator.workflow import I18nWorkflow
from app.schemas import (
    ApprovalDecision,
    CheckpointOut,
    ProjectCreate,
    ProjectOut,
    ProjectUpdate,
    TaskCreate,
    TaskOut,
)

router = APIRouter(prefix="/api/v1")
projects_router = APIRouter(prefix="/api/v1/projects", tags=["projects"])


# ====================================================================== projects
@projects_router.get("", response_model=list[ProjectOut])
async def list_projects(session: AsyncSession = Depends(get_session)):
    rows = (await session.execute(select(Project).order_by(Project.created_at.desc()))).scalars().all()
    return [
        ProjectOut(
            id=p.id,
            name=p.name,
            repo_url=p.repo_url,
            repo_provider=p.repo_provider,
            framework=p.framework,
            default_branch=p.default_branch,
            has_token=bool(p.access_token_enc),
            detected_config=p.detected_config or {},
            created_at=p.created_at,
        )
        for p in rows
    ]


@projects_router.post("", response_model=ProjectOut, status_code=201)
async def create_project(body: ProjectCreate, session: AsyncSession = Depends(get_session)):
    repo = body.repo_url
    provider = body.repo_provider or ("local" if Path(repo).is_dir() else "gitlab")
    if provider == "local" and not Path(repo).is_dir():
        raise HTTPException(400, f"local repo path does not exist: {repo}")
    p = Project(
        name=body.name,
        repo_url=repo,
        repo_provider=provider,
        framework=body.framework,
        default_branch=body.default_branch,
        access_token_enc=encrypt_secret(body.access_token) if body.access_token else "",
    )
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return ProjectOut(
        id=p.id,
        name=p.name,
        repo_url=p.repo_url,
        repo_provider=p.repo_provider,
        framework=p.framework,
        default_branch=p.default_branch,
        has_token=bool(p.access_token_enc),
        detected_config={},
        created_at=p.created_at,
    )


@projects_router.put("/{project_id}", response_model=ProjectOut)
async def update_project(project_id: str, body: ProjectUpdate, session: AsyncSession = Depends(get_session)):
    p = (await session.execute(select(Project).where(Project.id == project_id))).scalar_one_or_none()
    if not p:
        raise HTTPException(404, "project not found")
    if body.name is not None:
        p.name = body.name
    if body.framework is not None:
        p.framework = body.framework
    if body.default_branch is not None:
        p.default_branch = body.default_branch
    if body.access_token is not None:
        p.access_token_enc = encrypt_secret(body.access_token) if body.access_token else ""
    await session.commit()
    return ProjectOut(
        id=p.id,
        name=p.name,
        repo_url=p.repo_url,
        repo_provider=p.repo_provider,
        framework=p.framework,
        default_branch=p.default_branch,
        has_token=bool(p.access_token_enc),
        detected_config=p.detected_config or {},
        created_at=p.created_at,
    )


@projects_router.delete("/{project_id}", status_code=204)
async def delete_project(project_id: str, session: AsyncSession = Depends(get_session)):
    """Delete a project and everything hanging off it.

    A project owns tasks, and a task owns events/steps/batches/checkpoints/spans. The ORM
    relationships do not cascade from Project to I18nTask (deliberate: a task is an independent
    audit record), so a bare session.delete(project) used to fail with an FK violation and the
    UI's delete button silently did nothing. We delete the children explicitly in dependency
    order (child tables first), then remove the workspace/artifact files best-effort.
    """
    p = (await session.execute(select(Project).where(Project.id == project_id))).scalar_one_or_none()
    if not p:
        raise HTTPException(404, "project not found")
    task_ids = list(
        (await session.execute(select(I18nTask.id).where(I18nTask.project_id == project_id))).scalars()
    )
    if task_ids:
        for model in (TraceSpan, AgentStep, TaskEvent, TaskBatch, TaskCheckpoint):
            await session.execute(delete(model).where(model.task_id.in_(task_ids)))
        await session.execute(delete(I18nTask).where(I18nTask.project_id == project_id))
    await session.execute(delete(ProjectMemory).where(ProjectMemory.project_id == project_id))
    await session.delete(p)
    await session.commit()

    # Filesystem cleanup is best-effort: a missing workspace must never fail the API call.
    settings = get_settings()
    for task_id in task_ids:
        shutil.rmtree(settings.workspace_root / f"task_{task_id}", ignore_errors=True)
        shutil.rmtree(settings.artifact_root / task_id, ignore_errors=True)


# ====================================================================== tasks
@router.post("/tasks", response_model=TaskOut, status_code=201)
async def create_task(body: TaskCreate, session: AsyncSession = Depends(get_session)):
    project = (
        await session.execute(select(Project).where(Project.id == body.project_id))
    ).scalar_one_or_none()
    if not project:
        raise HTTPException(404, "project not found")
    target_branch = body.target_branch or f"feat/i18n-{uuid.uuid4().hex[:8]}"
    task = I18nTask(
        project_id=project.id,
        source_branch=body.source_branch,
        target_branch=target_branch,
        target_langs=body.target_langs or ["en-US"],
        mode=body.mode,
        status="PENDING",
        current_stage="INIT",
    )
    session.add(task)
    await session.commit()
    await session.refresh(task)
    return task


@router.get("/tasks", response_model=list[TaskOut])
async def list_tasks(project_id: str | None = None, session: AsyncSession = Depends(get_session)):
    q = select(I18nTask).order_by(I18nTask.created_at.desc())
    if project_id:
        q = q.where(I18nTask.project_id == project_id)
    return (await session.execute(q)).scalars().all()


@router.get("/tasks/{task_id}", response_model=TaskOut)
async def get_task(task_id: str, session: AsyncSession = Depends(get_session)):
    task = (await session.execute(select(I18nTask).where(I18nTask.id == task_id))).scalar_one_or_none()
    if not task:
        raise HTTPException(404, "task not found")
    return task


@router.post("/tasks/{task_id}/retry", response_model=TaskOut)
async def retry_task(task_id: str, session: AsyncSession = Depends(get_session)):
    task = (await session.execute(select(I18nTask).where(I18nTask.id == task_id))).scalar_one_or_none()
    if not task:
        raise HTTPException(404, "task not found")
    if task.status not in {"FAILED", "CANCELLED"}:
        raise HTTPException(409, f"cannot retry task in status {task.status}")
    # Batch rows are unique per (task, stage, batch_no), but a COMPLETED batch is a resume
    # point: its result artifact is replayed instead of re-calling the model. Only unfinished
    # rows are dropped, so the retry can plan them again without hitting the unique index.
    batches = (await session.execute(select(TaskBatch).where(TaskBatch.task_id == task_id))).scalars().all()
    for b in batches:
        if b.status != "done":
            await session.delete(b)
    task.status = "PENDING"
    task.current_stage = "INIT"
    task.error_code = ""
    task.error_msg = ""
    task.finished_at = None
    task.total_batches = 0
    task.version += 1
    await session.commit()
    await session.refresh(task)
    return task


@router.post("/tasks/{task_id}/cancel", response_model=TaskOut)
async def cancel_task(task_id: str, session: AsyncSession = Depends(get_session)):
    task = (await session.execute(select(I18nTask).where(I18nTask.id == task_id))).scalar_one_or_none()
    if not task:
        raise HTTPException(404, "task not found")
    if task.status in {"SUCCEEDED", "FAILED", "CANCELLED"}:
        raise HTTPException(409, f"task already in terminal state {task.status}")
    task.status = "CANCELLED"
    task.finished_at = datetime.now()
    task.version += 1
    await session.commit()
    await session.refresh(task)
    return task


# ====================================================================== SSE stream
@router.get("/tasks/{task_id}/stream")
async def task_stream(task_id: str, request: Request, last_event_id: int | None = None):
    # `Last-Event-ID` arrives as a header on EventSource reconnects; the optional query
    # parameter is a convenience for curl and lets plain callers pass the resume point.
    """SSE endpoint with Last-Event-ID replay. The header is sent by EventSource on reconnect."""
    async with get_session_factory()() as session:
        task = (await session.execute(select(I18nTask).where(I18nTask.id == task_id))).scalar_one_or_none()
    if not task:
        raise HTTPException(404, "task not found")
    header_id = request.headers.get("last-event-id")
    since = last_event_id or (int(header_id) if header_id and header_id.isdigit() else 0)

    async def gen():
        # Subscribe BEFORE reading the backlog: otherwise events emitted in between are lost.
        # Duplicates are filtered by the monotonically increasing event id.
        nonlocal since
        bus = get_event_bus()
        q = bus.subscribe(task_id)
        try:
            async with get_session_factory()() as s:
                backlog = (
                    (
                        await s.execute(
                            select(TaskEvent)
                            .where(TaskEvent.task_id == task_id, TaskEvent.id > since)
                            .order_by(TaskEvent.id)
                        )
                    )
                    .scalars()
                    .all()
                )
            for ev in backlog:
                yield _sse(ev.id, ev.event_type, ev.payload)
                since = ev.id
            while not await request.is_disconnected():
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15.0)
                    if ev["id"] <= since:
                        continue
                    yield _sse(ev["id"], ev["type"], ev["payload"])
                    since = ev["id"]
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            bus.unsubscribe(task_id, q)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _sse(event_id: int, event_type: str, payload: dict) -> str:
    return f"id: {event_id}\nevent: {event_type}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


# ====================================================================== checkpoints / HITL
@router.get("/tasks/{task_id}/checkpoints/latest", response_model=CheckpointOut | None)
async def latest_checkpoint(task_id: str, session: AsyncSession = Depends(get_session)):
    """The checkpoint a reviewer should act on.

    A pending checkpoint always wins: a retried task can create its new checkpoint in the
    same second as the rejected one from the previous run, so ordering by `created_at` alone
    would surface the already-resolved checkpoint and the UI would approve the wrong one (409).
    """
    cp = (
        await session.execute(
            select(TaskCheckpoint)
            .where(TaskCheckpoint.task_id == task_id)
            .order_by(
                case((TaskCheckpoint.approval_status == "pending", 0), else_=1),
                TaskCheckpoint.created_at.desc(),
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if not cp:
        return None
    return cp


@router.get("/checkpoints/{checkpoint_id}/diff")
async def checkpoint_diff(checkpoint_id: str, session: AsyncSession = Depends(get_session)):
    cp = (
        await session.execute(select(TaskCheckpoint).where(TaskCheckpoint.id == checkpoint_id))
    ).scalar_one_or_none()
    if not cp:
        raise HTTPException(404, "checkpoint not found")
    store = LocalArtifactStore()
    try:
        diff = store.load(cp.preview_artifact, task_id=cp.task_id)
    except FileNotFoundError:
        diff = ""
    return {"checkpoint_id": cp.id, "diff": diff}


@router.post("/checkpoints/{checkpoint_id}/resolve", response_model=TaskOut)
async def resolve_checkpoint(
    checkpoint_id: str, body: ApprovalDecision, session: AsyncSession = Depends(get_session)
):
    cp = (
        await session.execute(select(TaskCheckpoint).where(TaskCheckpoint.id == checkpoint_id))
    ).scalar_one_or_none()
    if not cp:
        raise HTTPException(404, "checkpoint not found")
    if cp.approval_status != "pending":
        raise HTTPException(409, f"checkpoint already {cp.approval_status}")
    task = (
        await session.execute(
            select(I18nTask).options(selectinload(I18nTask.project)).where(I18nTask.id == cp.task_id)
        )
    ).scalar_one_or_none()
    if not task:
        raise HTTPException(404, "task not found")
    if task.status != "WAITING_APPROVAL":
        raise HTTPException(409, f"task is in status {task.status}, not WAITING_APPROVAL")
    cp.approval_status = "approved" if body.decision in {"approve", "edit_and_approve"} else "rejected"
    cp.human_edits = {"translations": body.translations, "lang": body.lang, "ignore_keys": body.ignore_keys}
    cp.human_feedback = body.feedback
    cp.resolved_at = datetime.now()
    await session.flush()
    if body.decision == "reject":
        task.status = "FAILED"
        task.error_code = "HUMAN_REJECTED"
        task.error_msg = body.feedback or "rejected by reviewer"
        task.finished_at = datetime.now()
        await session.commit()
        return task
    # approve / edit_and_approve: resume the workflow (apply edits -> push)
    wf = I18nWorkflow(session, task, get_llm(), project=task.project)
    await wf.resume_after_approval(cp)
    await session.commit()
    await session.refresh(task)
    return task


# ====================================================================== trace & artifacts
@router.get("/tasks/{task_id}/trace")
async def task_trace(task_id: str, session: AsyncSession = Depends(get_session)):
    task = (await session.execute(select(I18nTask).where(I18nTask.id == task_id))).scalar_one_or_none()
    if not task:
        raise HTTPException(404, "task not found")
    spans = (
        (
            await session.execute(
                select(TraceSpan).where(TraceSpan.trace_id == task.trace_id).order_by(TraceSpan.started_at)
            )
        )
        .scalars()
        .all()
    )
    totals = {
        "prompt_tokens": sum(s.prompt_tokens for s in spans),
        "completion_tokens": sum(s.completion_tokens for s in spans),
        "cached_tokens": sum(s.cached_tokens for s in spans),
        "cost_usd": round(sum(s.cost_usd for s in spans), 6),
        "latency_ms": sum(s.latency_ms for s in spans),
    }
    by_type: dict[str, float] = {}
    for s in spans:
        by_type[s.span_type] = by_type.get(s.span_type, 0) + s.latency_ms
    return {
        "trace_id": task.trace_id,
        "spans": [
            {
                "id": s.id,
                "name": s.span_name,
                "type": s.span_type,
                "model_name": s.model_name,
                "parent_id": s.parent_id,
                "latency_ms": s.latency_ms,
                "prompt_tokens": s.prompt_tokens,
                "completion_tokens": s.completion_tokens,
                "cost_usd": s.cost_usd,
                "status": s.status,
                "metadata": s.metadata_ or {},
            }
            for s in spans
        ],
        "totals": totals,
        "by_type_ms": by_type,
    }


@router.get("/tasks/{task_id}/artifacts/{artifact_id}")
async def artifact(task_id: str, artifact_id: str, offset: int = 0, limit: int = Query(100, le=500)):
    store = LocalArtifactStore()
    try:
        page = store.page_text(artifact_id, offset, limit, task_id=task_id)
    except FileNotFoundError:
        raise HTTPException(404, f"artifact {artifact_id} not found")
    return page
