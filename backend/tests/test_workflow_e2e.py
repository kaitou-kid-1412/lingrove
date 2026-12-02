"""End-to-end workflow tests on SQLite with the mock LLM.

Covers the full M1 loop against a temporary copy of the demo fixture:
  1. worker runs the hybrid workflow up to the HITL checkpoint (WAITING_APPROVAL)
  2. approval with human edits (translation override + ignored key) resumes, re-validates
     and commits
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

os.environ.setdefault("LLM_PROVIDER", "mock")

from app.core.config import reset_settings_cache  # noqa: E402
from app.core.llm import MockLLM, set_llm  # noqa: E402
from app.db.base import Base, get_engine, get_session_factory, reset_engine  # noqa: E402
from app.db.models import I18nTask, Project, TaskCheckpoint  # noqa: E402
from app.orchestrator.workflow import I18nWorkflow, run_git  # noqa: E402
from app.worker import run_task_now  # noqa: E402
from tests.dbutil import reset_tables  # noqa: E402

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "demo-react-ts"


@pytest.fixture
async def db(tmp_path: Path):
    db_file = tmp_path / "test.db"
    os.environ["DB_URL"] = os.environ.get("TEST_DB_URL") or f"sqlite+aiosqlite:///{db_file}"
    os.environ["DATA_DIR"] = str(tmp_path / "data")
    os.environ["LLM_PROVIDER"] = "mock"
    reset_settings_cache()
    reset_engine()
    set_llm(MockLLM())
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await reset_tables(engine)  # per-test isolation on a reused MySQL schema
    yield engine
    await engine.dispose()
    reset_engine()
    reset_settings_cache()


def _copy_fixture() -> Path:
    assert FIXTURE.exists(), f"fixture missing: {FIXTURE}"
    repo = Path(tempfile.mkdtemp()) / "repo"
    shutil.copytree(FIXTURE, repo, ignore=shutil.ignore_patterns("node_modules", ".git"))
    return repo


async def _make_task(session, repo: Path) -> str:
    project = Project(name="demo", repo_url=str(repo), repo_provider="local", framework="auto")
    session.add(project)
    await session.flush()
    task = I18nTask(project_id=project.id, target_branch="feat/i18n-test", target_langs=["en-US"])
    session.add(task)
    await session.commit()
    return task.id


async def _load_task(session, task_id: str) -> I18nTask:
    stmt = select(I18nTask).options(selectinload(I18nTask.project)).where(I18nTask.id == task_id)
    return (await session.execute(stmt)).scalar_one()


async def _run_to_approval() -> tuple[str, Path]:
    repo = _copy_fixture()
    async with get_session_factory()() as session:
        task_id = await _make_task(session, repo)
    await run_task_now(task_id)
    async with get_session_factory()() as session:
        t = await _load_task(session, task_id)
        assert t.status == "WAITING_APPROVAL", f"{t.status}: {t.error_code} {t.error_msg}"
    return task_id, repo


@pytest.mark.asyncio
async def test_workflow_reaches_approval_checkpoint(db):
    task_id, _ = await _run_to_approval()
    async with get_session_factory()() as session:
        t = await _load_task(session, task_id)
        assert t.total_candidates > 0
        cp = (await session.execute(select(TaskCheckpoint))).scalar_one()
        assert cp.approval_status == "pending"
        assert cp.validation_report["passed"] is True
        # Several sites may share one key (same copy reused): unique keys <= decisions.
        keys = {d["i18n_key"] for d in cp.agent_state["decisions"]}
        assert 0 < len(cp.translations) == len(keys) <= len(cp.agent_state["decisions"])

        ws = Path(t.workspace_path)
        login = (ws / "src/components/LoginForm.tsx").read_text(encoding="utf-8")
        order = (ws / "src/components/OrderCard.tsx").read_text(encoding="utf-8")
        helpers = (ws / "src/utils/helpers.ts").read_text(encoding="utf-8")
        tests = (ws / "src/__tests__/helpers.test.ts").read_text(encoding="utf-8")

        # --- positive sites are rewritten to t() calls
        assert "import { useTranslation } from 'react-i18next';" in login
        assert "  const { t } = useTranslation();\n" in login
        assert "placeholder={t('" in login  # JSX attribute -> expression
        assert "setError(t('" in login  # function argument -> bare call (never "t('k')")
        assert "{loading ? t('" in login  # string inside a JSX expression loses its quotes
        assert "t('k" not in login  # keys come from the classifier, never a placeholder
        assert "useTranslation" in order and "return (" in order  # expression body -> block body

        # --- negative samples are preserved verbatim
        assert 'console.error("登录失败", err);' in login
        assert "// 负样本：注释里的中文不应被提取" in login
        assert '<label htmlFor="username">' in login  # non-text attribute untouched
        assert "console.info(`请求 ${url} 耗时 ${ms}ms`);" in helpers
        assert 'toBe("启用")' in tests

        # --- locale packs written and sorted
        zh = json.loads((ws / "src/locales/zh-CN.json").read_text(encoding="utf-8"))
        en = json.loads((ws / "src/locales/en-US.json").read_text(encoding="utf-8"))
        assert set(zh) == set(en)
        assert list(zh) == sorted(zh)
        assert "登录" in zh.values() and "Username" in en.values()

        # --- pristine baseline commit exists before any change
        assert run_git(ws, "log", "--oneline").count("\n") == 0


@pytest.mark.asyncio
async def test_approve_with_edits_resumes_and_pushes(db):
    task_id, _ = await _run_to_approval()

    async with get_session_factory()() as session:
        cp = (await session.execute(select(TaskCheckpoint))).scalar_one()
        login_key = next(t["key"] for t in cp.translations if t["source"] == "登录")
        edit_key = next(t["key"] for t in cp.translations if t["source"] == "编辑")
        # what the API handler records for an "edit_and_approve" decision
        cp.approval_status = "approved"
        cp.human_edits = {
            "translations": {login_key: "Sign in"},
            "lang": "en-US",
            "ignore_keys": [edit_key],
        }
        cp.human_feedback = "术语统一：登录 -> Sign in"
        cp.resolved_at = datetime.utcnow()
        await session.commit()

    # A FRESH session + workflow instance, exactly like the API handler does after a restart.
    async with get_session_factory()() as session:
        cp = (await session.execute(select(TaskCheckpoint))).scalar_one()
        t = await _load_task(session, task_id)
        result = await I18nWorkflow(session, t, MockLLM(), project=t.project).resume_after_approval(cp)
        assert result.status == "SUCCEEDED", f"{t.status}: {t.error_code} {t.error_msg}"
        assert t.status == "SUCCEEDED"

        ws = Path(t.workspace_path)
        en = json.loads((ws / "src/locales/en-US.json").read_text(encoding="utf-8"))
        zh = json.loads((ws / "src/locales/zh-CN.json").read_text(encoding="utf-8"))
        user_list = (ws / "src/components/UserList.tsx").read_text(encoding="utf-8")

        # human translation override is authoritative
        assert en[login_key] == "Sign in"
        # ignored key: source text restored in code and key gone from both packs
        assert '<button className="link">编辑</button>' in user_list
        assert edit_key not in en and edit_key not in zh
        # other keys in the same file are untouched
        assert "删除" not in user_list and "t('" in user_list

        # exactly two commits: the pristine baseline + the i18n change set
        log = run_git(ws, "log", "--oneline").splitlines()
        assert len(log) == 2
        assert "feat(i18n): internationalise" in log[0] and "baseline" in log[1]
        stat = run_git(ws, "show", "--stat", "--format=", "HEAD")
        for f in ("LoginForm.tsx", "OrderCard.tsx", "UserList.tsx", "locales/en-US.json"):
            assert f in stat, stat
        # baseline commit holds the pristine tree (nothing i18n-related in it)
        assert "react-i18next" not in run_git(ws, "show", "HEAD~1:src/components/LoginForm.tsx")


@pytest.mark.asyncio
async def test_validation_failure_after_edit_never_pushes(db):
    task_id, _ = await _run_to_approval()
    async with get_session_factory()() as session:
        cp = (await session.execute(select(TaskCheckpoint))).scalar_one()
        key = next(t["key"] for t in cp.translations if "{{" in t["source"])  # has placeholders
        cp.approval_status = "approved"
        # the reviewer drops the {{placeholder}} -> must not pass validation
        cp.human_edits = {"translations": {key: "no placeholders left"}, "lang": "en-US"}
        await session.commit()
    async with get_session_factory()() as session:
        cp = (await session.execute(select(TaskCheckpoint))).scalar_one()
        t = await _load_task(session, task_id)
        result = await I18nWorkflow(session, t, MockLLM(), project=t.project).resume_after_approval(cp)
        assert result.status == "FAILED"
        assert t.status == "FAILED" and t.error_code == "VALIDATION_FAILED_AFTER_EDIT"
        assert run_git(Path(t.workspace_path), "log", "--oneline").count("\n") == 0  # nothing pushed
