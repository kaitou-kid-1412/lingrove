"""End-to-end test of the REAL provider path (`LLM_PROVIDER=openai`).

Everything else in the suite runs on the mock client, which means the actual HTTP client —
request shaping, JSON output parsing, tool-call parsing, retry policy, usage accounting and
cost pricing — would otherwise only be exercised by the very first real DeepSeek run. This
test closes that gap with a local OpenAI-compatible server, including the PLAN stage (the
ReAct loop) which the mock provider short-circuits.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest
from sqlalchemy import select

os.environ.setdefault("LLM_PROVIDER", "mock")

from app.core.config import get_settings, reset_settings_cache  # noqa: E402
from app.core.llm import LLMClient, get_llm, set_llm  # noqa: E402
from app.db.base import Base, get_engine, get_session_factory, reset_engine  # noqa: E402
from app.db.models import I18nTask, Project, TaskCheckpoint, TraceSpan  # noqa: E402
from app.tools.locale_writer import load_locale_table  # noqa: E402
from app.worker import run_task_now  # noqa: E402
from tests.dbutil import reset_tables  # noqa: E402
from tests.fake_openai import FakeOpenAI  # noqa: E402

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "demo-react-ts"


@pytest.fixture
def provider(tmp_path: Path):
    """Point the app at the fake OpenAI-compatible endpoint."""
    with FakeOpenAI() as server:
        os.environ["DB_URL"] = f"sqlite+aiosqlite:///{tmp_path / 'provider.db'}"
        os.environ["DATA_DIR"] = str(tmp_path / "data")
        os.environ["LLM_PROVIDER"] = "openai"
        os.environ["LLM_BASE_URL"] = server.base_url
        os.environ["LLM_API_KEY"] = "test-key"
        os.environ["LLM_MODEL"] = "deepseek-chat"  # exercises the pricing table entry
        reset_settings_cache()
        reset_engine()
        set_llm(None)  # force the factory to build an OpenAILLM from the new settings
        yield server
        os.environ["LLM_PROVIDER"] = "mock"
        for key in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"):
            os.environ.pop(key, None)
        set_llm(None)
        reset_settings_cache()


@pytest.fixture
async def db(tmp_path: Path):
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await reset_tables(engine)
    yield engine
    await engine.dispose()
    reset_engine()


@pytest.mark.asyncio
async def test_real_provider_end_to_end(provider, db):
    client: LLMClient = get_llm()
    assert client.provider == "openai" and client.model_name == "deepseek-chat"
    assert get_settings().llm_base_url == provider.base_url

    repo = Path(tempfile.mkdtemp()) / "repo"
    shutil.copytree(FIXTURE, repo, ignore=shutil.ignore_patterns("node_modules", ".git"))

    async with get_session_factory()() as session:
        project = Project(name="react", repo_url=str(repo), repo_provider="local")
        session.add(project)
        await session.flush()
        task = I18nTask(project_id=project.id, target_branch="feat/i18n-prov", target_langs=["en-US"])
        session.add(task)
        await session.commit()
        task_id = task.id

    await run_task_now(task_id)

    async with get_session_factory()() as session:
        task = await session.get(I18nTask, task_id)
        assert task is not None
        assert task.status == "WAITING_APPROVAL", f"{task.error_code}: {task.error_msg}"
        cp = (await session.execute(select(TaskCheckpoint))).scalar_one()

        # ---- the PLAN stage really ran the ReAct loop through HTTP
        assert cp.agent_state["plan"]["framework"] == "react"
        assert cp.agent_state["plan"]["notes"].startswith("fake provider")
        # ---- classification/translation came back over the wire and validated
        assert cp.validation_report["passed"] is True
        assert len(cp.translations) > 0

        # ---- usage accounting is populated (mock alone never proves this)
        assert task.total_prompt_tokens > 0 and task.total_completion_tokens > 0
        assert task.estimated_cost_usd > 0  # deepseek-chat pricing row
        spans = (await session.execute(select(TraceSpan).where(TraceSpan.task_id == task_id))).scalars().all()
        llm_spans = [s for s in spans if s.span_type == "llm"]
        assert llm_spans and all(s.prompt_tokens > 0 for s in llm_spans)
        assert {s.model_name for s in llm_spans} == {"deepseek-chat"}

        ws = Path(task.workspace_path)
        en = load_locale_table(ws, "src/locales", "en-US", "react")
        zh = load_locale_table(ws, "src/locales", "zh-CN", "react")
        assert set(en) == set(zh) and "Username" in en.values()

    # ---- wire format: what the OpenAI client actually sent
    bodies = [r["body"] for r in provider.requests]
    assert any(b.get("tools") for b in bodies), "planning must be sent as a tool-enabled call"
    assert any(b.get("response_format") == {"type": "json_object"} for b in bodies), (
        "structured stages must request JSON output"
    )
    assert all(b["model"] == "deepseek-chat" for b in bodies)
    assert all(r["headers"].get("authorization") == "Bearer test-key" for r in provider.requests), (
        "the API key must travel as a bearer token"
    )
    # classification batches stay bounded (prompt size control)
    classify = [
        b for b in bodies if any("ClassificationBatch" in (m.get("content") or "") for m in b["messages"])
    ]
    assert classify and all(len(b["messages"]) == 2 for b in classify)
