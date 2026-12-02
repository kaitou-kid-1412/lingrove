"""Deleting a project must cascade to its tasks and their child rows.

The UI delete button used to hit an FK violation (projects -> tasks has no ORM cascade), so the
call returned 500 and the row stayed. This locks in the explicit dependency-ordered cascade and
the best-effort workspace/artifact cleanup.
"""

from __future__ import annotations

import os

import httpx
import pytest
from sqlalchemy import select

os.environ.setdefault("LLM_PROVIDER", "mock")

from app.core.config import get_settings, reset_settings_cache  # noqa: E402
from app.core.llm import MockLLM, set_llm  # noqa: E402
from app.db.base import Base, get_engine, get_session_factory, reset_engine  # noqa: E402
from app.db.models import (  # noqa: E402
    AgentStep,
    I18nTask,
    Project,
    ProjectMemory,
    TaskBatch,
    TaskCheckpoint,
    TaskEvent,
    TraceSpan,
)
from app.main import app  # noqa: E402
from tests.dbutil import reset_tables  # noqa: E402


@pytest.fixture
async def db(tmp_path):
    os.environ["DB_URL"] = os.environ.get("TEST_DB_URL") or "sqlite+aiosqlite:///" + str(tmp_path / "del.db")
    os.environ["DATA_DIR"] = str(tmp_path / "data")
    os.environ["LLM_PROVIDER"] = "mock"
    reset_settings_cache()
    reset_engine()
    set_llm(MockLLM())
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await reset_tables(engine)
    yield engine
    await engine.dispose()
    reset_engine()
    reset_settings_cache()


async def test_delete_project_cascades_tasks_and_children(db):
    async with get_session_factory()() as session:
        project = Project(name="to-delete", repo_url="/tmp/nowhere", repo_provider="local")
        session.add(project)
        await session.flush()
        task = I18nTask(project_id=project.id, target_branch="feat/x", target_langs=["en-US"])
        session.add(task)
        await session.flush()
        session.add(AgentStep(task_id=task.id, step_no=1))
        session.add(TaskEvent(task_id=task.id, event_type="stage_changed", payload={}))
        session.add(TaskBatch(task_id=task.id, stage="classify", batch_no=1))
        session.add(
            TraceSpan(
                trace_id="trace-1",
                task_id=task.id,
                span_name="stage.clone",
                span_type="stage",
            )
        )
        session.add(TaskCheckpoint(task_id=task.id))
        session.add(
            ProjectMemory(
                project_id=project.id,
                memory_type="convention",
                mem_key="key.style",
                mem_value={"text": "dot.case"},
            )
        )
        await session.commit()
        project_id = project.id
        task_id = task.id

    settings = get_settings()
    workspace = settings.workspace_root / ("task_" + task_id)
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "file.txt").write_text("x", encoding="utf-8")

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        response = await client.delete("/api/v1/projects/" + project_id)
        assert response.status_code == 204, response.text
        assert (await client.get("/api/v1/projects")).json() == []
        missing = await client.delete("/api/v1/projects/" + project_id)
        assert missing.status_code == 404

    async with get_session_factory()() as session:
        assert (await session.execute(select(Project))).scalars().all() == []
        assert (await session.execute(select(I18nTask))).scalars().all() == []
        for model in (AgentStep, TaskEvent, TaskBatch, TraceSpan, TaskCheckpoint, ProjectMemory):
            assert (await session.execute(select(model))).scalars().all() == []

    assert not workspace.exists()
