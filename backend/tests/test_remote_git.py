"""M2 gaps: clone a real git remote + create the MR/PR through the provider API."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

os.environ.setdefault("LLM_PROVIDER", "mock")

from app.core.config import reset_settings_cache  # noqa: E402
from app.core.llm import MockLLM, set_llm  # noqa: E402
from app.core.security import encrypt_secret  # noqa: E402
from app.db.base import Base, get_engine, get_session_factory, reset_engine  # noqa: E402
from app.db.models import I18nTask, Project, TaskCheckpoint  # noqa: E402
from app.orchestrator.workflow import I18nWorkflow  # noqa: E402
from app.worker import run_task_now  # noqa: E402
from tests.dbutil import reset_tables  # noqa: E402

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "demo-react-ts"


@pytest.fixture
async def db(tmp_path: Path):
    os.environ["DB_URL"] = os.environ.get("TEST_DB_URL") or "sqlite+aiosqlite:///" + str(tmp_path / "git.db")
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


def _git(*args: str, cwd: Path) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise AssertionError(proc.stderr)
    return proc.stdout.strip()


def _make_bare_origin(tmp: Path) -> Path:
    seed = tmp / "seed"
    shutil.copytree(FIXTURE, seed, ignore=shutil.ignore_patterns("node_modules", ".git"))
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=seed, check=True)
    subprocess.run(["git", "add", "-A"], cwd=seed, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "-q",
            "-m",
            "seed",
        ],
        cwd=seed,
        check=True,
    )
    bare = tmp / "origin.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(bare)], check=True)
    return bare


async def _load_task(session, task_id: str) -> I18nTask:
    stmt = select(I18nTask).options(selectinload(I18nTask.project)).where(I18nTask.id == task_id)
    return (await session.execute(stmt)).scalar_one()


async def test_remote_clone_and_push_to_bare_origin(db, tmp_path):
    bare = _make_bare_origin(tmp_path)
    async with get_session_factory()() as session:
        project = Project(
            name="remote-demo",
            repo_url="file://" + str(bare),
            repo_provider="gitlab",
            framework="auto",
        )
        session.add(project)
        await session.flush()
        task = I18nTask(
            project_id=project.id,
            source_branch="main",
            target_branch="feat/i18n-remote",
            target_langs=["en-US"],
        )
        session.add(task)
        await session.commit()
        task_id = task.id

    await run_task_now(task_id)

    async with get_session_factory()() as session:
        task = await _load_task(session, task_id)
        assert task.status == "WAITING_APPROVAL", (task.status, task.error_code, task.error_msg)
        workspace = Path(task.workspace_path)
        assert (workspace / ".git").is_dir()  # clone, not a copytree
        head = _git("rev-parse", "--short", "HEAD", cwd=workspace)
        assert len(head) >= 7

        cp = (
            await session.execute(select(TaskCheckpoint).where(TaskCheckpoint.task_id == task_id))
        ).scalar_one()
        wf = I18nWorkflow(session, task, MockLLM(), project=task.project)
        result = await wf.resume_after_approval(cp)
        await session.commit()
        assert result.status == "SUCCEEDED"

    # The bare origin now has the migration branch and nothing was lost from main.
    branches = _git("branch", "--list", cwd=bare)
    assert "feat/i18n-remote" in branches
    main_file = subprocess.run(
        ["git", "show", "main:src/components/LoginForm.tsx"],
        cwd=bare,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert 'placeholder="请输入用户名"' in main_file  # source branch untouched
    branch_file = subprocess.run(
        ["git", "show", "feat/i18n-remote:src/components/LoginForm.tsx"],
        cwd=bare,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "t(" in branch_file and "placeholder={t(" in branch_file


def _fake_workflow(url: str) -> I18nWorkflow:
    project = Project(
        name="demo",
        repo_url=url,
        repo_provider="gitlab" if "gitlab" in url else "github",
        framework="react",
        default_branch="main",
        access_token_enc=encrypt_secret("glpat-test-token" if "gitlab" in url else "ghp_test_token"),
    )
    task = I18nTask(
        project_id="project-1",
        trace_id="trace-1",
        source_branch="main",
        target_branch="feat/i18n-abc",
        target_langs=["en-US"],
    )
    wf = I18nWorkflow.__new__(I18nWorkflow)
    wf.project = project
    wf.task = task
    wf._origin_url = url
    return wf


async def test_gitlab_merge_request_created_via_api():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["json"] = request.content.decode()
        return httpx.Response(201, json={"web_url": "https://gitlab.example.com/group/app/-/merge_requests/7"})

    wf = _fake_workflow("https://gitlab.example.com/group/app.git")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        url = await wf._create_merge_request("feat/i18n-abc", ["a.ts", "b.ts"], client=client)

    assert url.endswith("/merge_requests/7")
    assert captured["method"] == "POST"
    assert "/api/v4/projects/group%2Fapp/merge_requests" in captured["url"]
    assert captured["headers"]["private-token"] == "glpat-test-token"
    import json

    body = json.loads(captured["json"])
    assert body["source_branch"] == "feat/i18n-abc"
    assert body["target_branch"] == "main"
    assert "2 files" in body["title"]


async def test_github_pull_request_created_via_api():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["json"] = request.content.decode()
        return httpx.Response(
            201, json={"html_url": "https://github.com/acme/web/pull/12"}
        )

    wf = _fake_workflow("https://github.com/acme/web.git")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        url = await wf._create_merge_request("feat/i18n-abc", ["a.ts"], client=client)

    assert url == "https://github.com/acme/web/pull/12"
    assert captured["url"] == "https://api.github.com/repos/acme/web/pulls"
    assert captured["headers"]["authorization"] == "Bearer ghp_test_token"
    import json

    body = json.loads(captured["json"])
    assert body["head"] == "feat/i18n-abc"
    assert body["base"] == "main"


def test_authenticated_url_never_leaks_token_for_plain_http():
    wf = _fake_workflow("https://gitlab.example.com/group/app.git")
    authed = wf._authenticated_url("https://gitlab.example.com/group/app.git")
    assert authed.startswith("https://oauth2:")
    assert "@gitlab.example.com" in authed
    sanitized = wf._sanitize_url(authed)
    assert sanitized == "https://gitlab.example.com/group/app.git"
    assert wf._authenticated_url("file:///tmp/repo.git") == "file:///tmp/repo.git"
