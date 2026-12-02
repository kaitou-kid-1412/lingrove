"""M3 memory tests: governance, context injection, HITL learning, episodic recall, API."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

os.environ.setdefault("LLM_PROVIDER", "mock")

from app.core.config import reset_settings_cache  # noqa: E402
from app.core.llm import MockLLM, set_llm  # noqa: E402
from app.db.base import Base, get_engine, get_session_factory, reset_engine  # noqa: E402
from app.db.models import EpisodicMemory, I18nTask, Project, ProjectMemory, TaskCheckpoint  # noqa: E402
from app.main import app  # noqa: E402
from app.memory.context import load_project_context  # noqa: E402
from app.memory.retrieval import recall_episodic, record_episodic  # noqa: E402
from app.memory.store import upsert_memory  # noqa: E402
from app.orchestrator.workflow import I18nWorkflow  # noqa: E402
from app.worker import run_task_now  # noqa: E402
from tests.dbutil import reset_tables  # noqa: E402

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "demo-react-ts"


class RecordingLLM(MockLLM):
    """Mock LLM that captures every system prompt for assertion."""

    def __init__(self) -> None:
        super().__init__()
        self.system_prompts: list[str] = []

    async def chat(self, messages, *, tools=None, response_model=None, temperature=None):
        self.system_prompts.extend(
            str(m.get("content", "")) for m in messages if m.get("role") == "system"
        )
        return await super().chat(
            messages, tools=tools, response_model=response_model, temperature=temperature
        )


@pytest.fixture
async def db(tmp_path: Path):
    db_file = tmp_path / "memory.db"
    os.environ["DB_URL"] = os.environ.get("TEST_DB_URL") or "sqlite+aiosqlite:///" + str(db_file)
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


def _copy_fixture() -> Path:
    repo = Path(tempfile.mkdtemp()) / "repo"
    shutil.copytree(FIXTURE, repo, ignore=shutil.ignore_patterns("node_modules", ".git"))
    return repo


async def _new_project(session) -> Project:
    project = Project(name="demo", repo_url="", repo_provider="local", framework="auto")
    session.add(project)
    await session.flush()
    return project


async def _new_task(session, project: Project, repo: Path) -> str:
    project.repo_url = str(repo)
    task = I18nTask(project_id=project.id, target_branch="feat/i18n-memory", target_langs=["en-US"])
    session.add(task)
    await session.commit()
    return task.id


async def _load_task(session, task_id: str) -> I18nTask:
    stmt = select(I18nTask).options(selectinload(I18nTask.project)).where(I18nTask.id == task_id)
    return (await session.execute(stmt)).scalar_one()


# ---------------------------------------------------------------- store governance
async def test_memory_governance_keeps_human_verified_values(db):
    async with get_session_factory()() as session:
        project = await _new_project(session)
        auto = await upsert_memory(
            session,
            project_id=project.id,
            memory_type="glossary",
            mem_key="gongdan",
            mem_value={"term": "工单", "translations": {"en-US": "Ticket"}},
            source="auto_inferred",
        )
        merged = await upsert_memory(
            session,
            project_id=project.id,
            memory_type="glossary",
            mem_key="gongdan",
            mem_value={"term": "工单", "translations": {"en-US": "Work Order"}},
            source="human_verified",
        )
        assert merged.id == auto.id
        assert merged.source == "human_verified"
        assert merged.mem_value["translations"]["en-US"] == "Work Order"
        assert merged.version == 2

        downgraded = await upsert_memory(
            session,
            project_id=project.id,
            memory_type="glossary",
            mem_key="gongdan",
            mem_value={"term": "工单", "translations": {"en-US": "Ticket"}},
            source="auto_inferred",
        )
        assert downgraded.mem_value["translations"]["en-US"] == "Work Order"
        await session.commit()


async def test_project_context_parses_all_memory_types(db):
    async with get_session_factory()() as session:
        project = await _new_project(session)
        await upsert_memory(
            session,
            project_id=project.id,
            memory_type="convention",
            mem_key="key-style",
            mem_value={"text": "use dot.case keys"},
            source="human_verified",
        )
        await upsert_memory(
            session,
            project_id=project.id,
            memory_type="glossary",
            mem_key="term:user",
            mem_value={"term": "用户名", "translations": {"en-US": "Account name"}},
            source="human_verified",
        )
        await upsert_memory(
            session,
            project_id=project.id,
            memory_type="ignore_rule",
            mem_key="path:mock",
            mem_value={"pattern": "src/mocks/"},
            source="human_verified",
        )
        await upsert_memory(
            session,
            project_id=project.id,
            memory_type="ignore_rule",
            mem_key="site:login",
            mem_value={"file": "src/components/LoginForm.tsx", "text": "忘记密码？"},
            source="human_verified",
        )
        await session.commit()
        ctx = await load_project_context(session, project.id)

    assert ctx.memory_count == 4
    assert ctx.conventions[0]["text"] == "use dot.case keys"
    assert ctx.glossary_lookup("用户名") == {"en-US": "Account name"}
    assert ctx.glossary_lookup("用户名不存在") == {}
    assert ctx.ignore_paths == ["src/mocks/"]
    assert ctx.is_ignored_site("src/components/LoginForm.tsx", "忘记密码？") is True
    assert ctx.is_ignored_site("src/components/OrderCard.tsx", "忘记密码？") is False
    brief = ctx.prompt_brief()
    assert "use dot.case keys" in brief
    assert "Account name" in brief


# ---------------------------------------------------------------- episodic memory
async def test_episodic_recall_ranks_matching_experience(db):
    async with get_session_factory()() as session:
        first = await record_episodic(
            session,
            framework="react",
            error_signature="Cannot find name 't' after rewrite",
            root_cause="hook not injected for expression-body arrow component",
            fix_strategy="convert the expression body to a block and inject useTranslation",
        )
        await record_episodic(
            session,
            framework="react",
            error_signature="Template literal placeholder lost",
            root_cause="template string replaced fragment by fragment",
            fix_strategy="replace the whole template_string and keep interpolations",
        )
        await record_episodic(
            session,
            framework="vue",
            error_signature="Cannot find name 't' after rewrite",
            fix_strategy="import i18n.global for module files",
        )
        await session.commit()

        recalled = await recall_episodic(
            session, framework="react", error_text="error: Cannot find name 't'", limit=2
        )
        assert recalled and recalled[0].id == first.id
        assert first.hit_count == 1
        await session.commit()

        vue_rows = list((await session.execute(select(EpisodicMemory))).scalars())
        assert len(vue_rows) == 3


# ---------------------------------------------------------------- workflow injection
async def test_workflow_uses_project_memory(db):
    repo = _copy_fixture()
    recording = RecordingLLM()
    set_llm(recording)
    async with get_session_factory()() as session:
        project = await _new_project(session)
        await upsert_memory(
            session,
            project_id=project.id,
            memory_type="glossary",
            mem_key="glossary:username",
            mem_value={"term": "用户名", "translations": {"en-US": "Account name"}},
            source="human_verified",
        )
        await upsert_memory(
            session,
            project_id=project.id,
            memory_type="ignore_rule",
            mem_key="ignore:forgot-password",
            mem_value={"file": "src/components/LoginForm.tsx", "text": "忘记密码？"},
            source="human_verified",
        )
        task_id = await _new_task(session, project, repo)

    await run_task_now(task_id)

    async with get_session_factory()() as session:
        task = await _load_task(session, task_id)
        assert task.status == "WAITING_APPROVAL", (task.status, task.error_code, task.error_msg)
        cp = (
            await session.execute(select(TaskCheckpoint).where(TaskCheckpoint.task_id == task_id))
        ).scalar_one()
        by_source = {row["source"]: row for row in cp.translations}
        assert by_source["用户名"]["en-US"] == "Account name"
        assert "忘记密码？" not in by_source
        assert task.total_candidates > 0

    login = (Path(task.workspace_path) / "src/components/LoginForm.tsx").read_text(encoding="utf-8")
    assert "忘记密码？" in login  # reviewer-ignored site is preserved verbatim
    assert "setError(t(" in login  # the other sites are still rewritten
    prompts = chr(10).join(recording.system_prompts)
    assert "Human-verified domain glossary" in prompts
    assert "Account name" in prompts


# ---------------------------------------------------------------- HITL -> memory
async def test_human_edits_become_human_verified_memory(db):
    repo = _copy_fixture()
    async with get_session_factory()() as session:
        project = await _new_project(session)
        task_id = await _new_task(session, project, repo)
    await run_task_now(task_id)

    async with get_session_factory()() as session:
        task = await _load_task(session, task_id)
        assert task.status == "WAITING_APPROVAL"
        cp = (
            await session.execute(select(TaskCheckpoint).where(TaskCheckpoint.task_id == task_id))
        ).scalar_one()
        by_source = {row["source"]: row for row in cp.translations}
        edit_key = by_source["用户登录"]["key"]
        ignore_key = by_source["忘记密码？"]["key"]
        cp.human_edits = {
            "translations": {edit_key: "User sign-in"},
            "lang": "en-US",
            "ignore_keys": [ignore_key],
        }
        cp.human_feedback = "keep the login wording consistent"
        cp.approval_status = "approved"
        await session.flush()
        wf = I18nWorkflow(session, task, MockLLM(), project=task.project)
        result = await wf.resume_after_approval(cp)
        await session.commit()
        assert result.status == "SUCCEEDED"

        memories = list((await session.execute(select(ProjectMemory))).scalars())
        glossary = [m for m in memories if m.memory_type == "glossary"]
        ignore_rules = [m for m in memories if m.memory_type == "ignore_rule"]
        assert glossary and glossary[0].source == "human_verified"
        assert glossary[0].mem_value["translations"]["en-US"] == "User sign-in"
        assert glossary[0].mem_value["term"] == "用户登录"
        assert ignore_rules and ignore_rules[0].mem_value["text"] == "忘记密码？"
        assert ignore_rules[0].source == "human_verified"

        login = (Path(task.workspace_path) / "src/components/LoginForm.tsx").read_text(encoding="utf-8")
        assert "忘记密码？" in login


# ---------------------------------------------------------------- REST API
async def test_memory_api_crud(db):
    async with get_session_factory()() as session:
        project = await _new_project(session)
        await session.commit()
        project_id = project.id

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        created = await client.post(
            "/api/v1/projects/" + project_id + "/memories",
            json={
                "memory_type": "glossary",
                "mem_key": "term:order",
                "mem_value": {"term": "订单", "translations": {"en-US": "Order"}},
            },
        )
        assert created.status_code == 201, created.text
        memory = created.json()
        assert memory["source"] == "human_verified"

        listed = await client.get("/api/v1/projects/" + project_id + "/memories")
        assert listed.status_code == 200
        assert [m["mem_key"] for m in listed.json()] == ["term:order"]

        patched = await client.patch(
            "/api/v1/memories/" + memory["id"],
            json={"mem_value": {"term": "订单", "translations": {"en-US": "Purchase Order"}}},
        )
        assert patched.status_code == 200
        assert patched.json()["version"] == 2

        episodic = await client.post(
            "/api/v1/episodic-memories",
            json={
                "framework": "react",
                "error_signature": "TS2304 Cannot find name t",
                "fix_strategy": "inject useTranslation hook",
            },
        )
        assert episodic.status_code == 201, episodic.text
        listed_episodic = await client.get("/api/v1/episodic-memories?framework=react")
        assert listed_episodic.status_code == 200
        assert listed_episodic.json()[0]["framework"] == "react"

        deleted = await client.delete("/api/v1/memories/" + memory["id"])
        assert deleted.status_code == 204
