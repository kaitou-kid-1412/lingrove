"""Tests for the M4 evaluation harness.

Everything here runs offline on a throw-away SQLite database: no MySQL, no network and no
real LLM. Agent mode uses MockLLM through the real I18nWorkflow, rule mode the deterministic
baseline, and the API tests mount the eval router on a minimal FastAPI app (app.main is
owned by the M1/M2 work and is not modified here).
"""

from __future__ import annotations

import os
import shutil
from math import comb
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

os.environ.setdefault("LLM_PROVIDER", "mock")

from app.api.v1.eval_routes import router as eval_router  # noqa: E402
from app.core.config import reset_settings_cache  # noqa: E402
from app.core.llm import MockLLM, set_llm  # noqa: E402
from app.db.base import Base, get_engine, get_session_factory, reset_engine  # noqa: E402
from app.db.models import EvalResult, EvalRun, I18nTask, Project  # noqa: E402
from app.evals import metrics  # noqa: E402
from app.evals.dataset import DEFAULT_FIXTURES, GroundTruthSite, load_case, load_cases  # noqa: E402
from app.evals.metrics import CandidateView  # noqa: E402
from app.evals.rule_baseline import run_rule_baseline  # noqa: E402
from app.evals.runner import run_evaluation  # noqa: E402
from tests.dbutil import reset_tables  # noqa: E402

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
_HEALTHY_VALIDATION = {
    "passed": True,
    "syntax_errors": [],
    "missing_keys": [],
    "placeholder_mismatches": [],
    "residual_cjk": [],
}


@pytest.fixture
async def db(tmp_path: Path):
    os.environ["DB_URL"] = (
        os.environ.get("TEST_DB_URL") or f"sqlite+aiosqlite:///{tmp_path / 'evals.db'}"
    )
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


def _copy_fixture(name: str, dest: Path) -> Path:
    shutil.copytree(
        FIXTURES / name, dest, ignore=shutil.ignore_patterns("node_modules", ".git", "target")
    )
    return dest


# --------------------------------------------------------------------------- dataset
def test_dataset_loads_all_three_fixtures():
    cases = load_cases()
    assert [case.name for case in cases] == list(DEFAULT_FIXTURES)
    by_name = {case.name: case for case in cases}
    assert by_name["demo-react-ts"].framework == "react"
    assert by_name["demo-vue3"].framework == "vue"
    assert by_name["demo-springboot"].framework == "springboot"
    assert all(case.scored_expect for case in cases)
    assert all(case.source_lang == "zh-CN" for case in cases)

    react = by_name["demo-react-ts"]
    assert len(react.expect) == 25
    assert len(react.reject) == 6
    # The fixture note excludes the debatable enum-mapping rejection from scoring.
    unscored = [site for site in react.reject if not site.scored]
    assert len(unscored) == 1
    assert "debatable" in unscored[0].reason
    assert len(react.scored_reject) == 5

    with pytest.raises(ValueError):
        load_case("does-not-exist")


# --------------------------------------------------------------------------- L1 metrics
def test_ground_truth_scoring_matches_per_file():
    expect = [
        GroundTruthSite(file="a.ts", text="你好"),
        GroundTruthSite(file="a.ts", text="保存"),
        GroundTruthSite(file="b.ts", text="删除"),
    ]
    reject = [
        GroundTruthSite(file="a.ts", text="日志"),
        GroundTruthSite(file="b.ts", text="启用"),
    ]
    candidates = [
        CandidateView(id="1", file="a.ts", text="你好"),
        CandidateView(id="2", file="a.ts", text="日志"),
        CandidateView(id="3", file="b.ts", text="删除"),
        # Same text as an expected site, but in another file: it must not cover it.
        CandidateView(id="4", file="b.ts", text="保存"),
    ]
    score = metrics.score_ground_truth(expect, reject, candidates, {"1", "2", "3"})

    assert (score.expected_total, score.expected_hit) == (3, 2)
    assert [site["text"] for site in score.missed_expect] == ["保存"]
    assert (score.rejected_total, score.rejected_approved) == (2, 1)
    assert [site["text"] for site in score.false_positive_sites] == ["日志"]
    assert (score.true_positive, score.false_negative) == (2, 1)
    assert (score.false_positive, score.true_negative) == (1, 1)
    assert score.precision == pytest.approx(2 / 3)
    assert score.recall == pytest.approx(2 / 3)
    assert score.f1 == pytest.approx(2 / 3)
    assert score.false_positive_rate == pytest.approx(0.5)


def test_ground_truth_matches_normalised_templates():
    expect = [GroundTruthSite(file="x.tsx", text="共 {{total}} 条")]
    candidates = [CandidateView(id="c1", file="x.tsx", text="共 total 条", template="共 {{total}} 条")]
    assert metrics.score_ground_truth(expect, [], candidates, {"c1"}).recall == 1.0
    assert metrics.score_ground_truth(expect, [], candidates, set()).recall == 0.0


# --------------------------------------------------------------------------- L2 metrics
def test_validation_gates():
    healthy = dict(_HEALTHY_VALIDATION)
    assert metrics.build_passed(healthy) is True
    assert metrics.placeholder_ok(healthy) is True

    assert metrics.build_passed(None) is False
    assert metrics.placeholder_ok(None) is False
    assert metrics.build_passed({**healthy, "passed": False}) is False
    assert metrics.build_passed({**healthy, "syntax_errors": [{"code": "SYNTAX_ERROR"}]}) is False
    assert (
        metrics.placeholder_ok({**healthy, "placeholder_mismatches": [{"code": "PLACEHOLDER_MISMATCH"}]})
        is False
    )
    # A residual-CJK-only failure is a build/rewrite defect, not a placeholder defect.
    assert metrics.placeholder_ok({**healthy, "passed": False, "residual_cjk": [{"file": "a"}]}) is True


def test_failure_category_precedence():
    assert metrics.failure_category(loop_aborted=True) == "LOOP_ABORT"
    assert (
        metrics.failure_category(expect_total=2, expect_hit=1, false_positives=2) == "SCAN_MISS"
    )
    assert (
        metrics.failure_category(expect_total=2, expect_hit=2, false_positives=1) == "CLASSIFY_FP"
    )
    assert (
        metrics.failure_category(
            expect_total=1,
            expect_hit=1,
            validation={**_HEALTHY_VALIDATION, "syntax_errors": [{"code": "SYNTAX_ERROR"}]},
        )
        == "REWRITE_SYNTAX"
    )
    assert (
        metrics.failure_category(
            expect_total=1,
            expect_hit=1,
            validation={**_HEALTHY_VALIDATION, "placeholder_mismatches": [{"code": "X"}]},
        )
        == "PLACEHOLDER_MISMATCH"
    )
    assert metrics.failure_category(expect_total=1, expect_hit=1, validation=None) == "REWRITE_SYNTAX"
    assert metrics.failure_category(expect_total=1, expect_hit=1, validation=_HEALTHY_VALIDATION) == ""

    distribution = metrics.failure_distribution(["SCAN_MISS", "", "SCAN_MISS", "LOOP_ABORT"])
    assert distribution["SCAN_MISS"] == 2
    assert distribution["LOOP_ABORT"] == 1
    assert distribution["none"] == 1
    assert distribution["CLASSIFY_FP"] == 0


def test_glossary_hit_rate():
    entries = {"a": "登录", "b": "用户名或密码错误", "c": "未知状态"}
    translations = {
        "a": {"en-US": "Log in"},
        "b": {"en-US": "Username or password error"},
        "c": {"en-US": "Unknown status"},
    }
    glossary = {"登录": "log in", "用户名": "username", "密码": "password"}
    assert metrics.glossary_hit_rate(entries, translations, glossary, ["en-US"]) == 1.0

    missed = metrics.glossary_hit_rate(
        {"a": "登录"}, {"a": {"en-US": "Sign in"}}, {"登录": "log in"}, ["en-US"]
    )
    assert missed == 0.0
    # No applicable term and no glossary both mean "nothing to violate".
    assert metrics.glossary_hit_rate({"a": "未知"}, translations, glossary) == 1.0
    assert metrics.glossary_hit_rate(entries, translations, {}) == 1.0


# --------------------------------------------------------------------------- L3 metrics
def test_pass_at_k_formulas():
    assert metrics.pass_at_k(10, 5, 1) == 0.5
    assert metrics.pass_at_k(2, 2, 2) == 1.0
    assert metrics.pass_at_k(10, 0, 3) == 0.0
    expected = round(1 - comb(100, 10) / comb(200, 10), 6)
    assert metrics.pass_at_k(200, 100, 10) == expected
    assert metrics.pass_at_k(3, 2, 5) == pytest.approx(2 / 3)  # k > n: empirical fallback

    assert metrics.pass_hat_k(10, 5, 2) == 0.25
    assert metrics.pass_hat_k(4, 2, 1) == 0.5
    assert metrics.pass_hat_k(3, 2, 3) == round((2 / 3) ** 3, 6)

    with pytest.raises(ValueError):
        metrics.pass_at_k(0, 0, 1)
    with pytest.raises(ValueError):
        metrics.pass_at_k(5, 2, 0)
    with pytest.raises(ValueError):
        metrics.pass_hat_k(5, 6, 1)


# --------------------------------------------------------------------- rule baseline
def test_rule_baseline_is_deterministic(tmp_path: Path):
    first = run_rule_baseline(_copy_fixture("demo-react-ts", tmp_path / "first"), "react")
    second = run_rule_baseline(_copy_fixture("demo-react-ts", tmp_path / "second"), "react")

    assert first.framework == "react"
    assert first.approved_ids == second.approved_ids
    assert first.entries == second.entries
    assert first.translations == second.translations
    assert first.changed_files == second.changed_files
    assert first.validation == second.validation
    assert first.duration_ms >= 0 and second.duration_ms >= 0

    # Full acceptance covers every expected site but also approves logs/comments/tests, so
    # the baseline is valid syntax-wise yet fails the build gate on residual sites.
    case = load_case("demo-react-ts")
    score = metrics.score_ground_truth(
        case.scored_expect, case.scored_reject, first.candidates, first.approved_ids
    )
    assert score.expected_hit == score.expected_total
    assert score.rejected_approved > 0
    assert first.validation["syntax_errors"] == []
    assert first.validation["residual_cjk"]
    assert first.passed is False


# --------------------------------------------------------------------------- runner
@pytest.mark.asyncio
async def test_runner_agent_and_rule_single_fixture(db):
    async with get_session_factory()() as session:
        summary = await run_evaluation(
            session,
            fixtures=["demo-vue3"],
            modes=["agent", "rule"],
            k_trials=1,
            run_name="unit-eval",
        )

    assert summary["run_name"] == "unit-eval"
    assert summary["fixtures"] == ["demo-vue3"]
    assert summary["k_trials"] == 1
    assert len(summary["run_ids"]) == 2
    assert {run["mode"] for run in summary["runs"]} == {"agent", "rule"}
    assert len(summary["rows"]) == 2

    agent_row = next(row for row in summary["rows"] if row["mode"] == "agent")
    rule_row = next(row for row in summary["rows"] if row["mode"] == "rule")
    assert agent_row["case_id"] == "demo-vue3" and agent_row["trial_no"] == 1
    assert agent_row["precision"] == 1.0 and agent_row["recall"] == 1.0
    assert agent_row["build_passed"] is True and agent_row["placeholder_ok"] is True
    assert agent_row["passed"] is True and agent_row["failure_category"] == ""
    assert agent_row["tokens_used"] > 0
    assert rule_row["build_passed"] is False
    assert rule_row["failure_category"] == "CLASSIFY_FP"

    assert summary["aggregates"]["agent"]["precision"] >= summary["aggregates"]["rule"]["precision"]
    assert summary["aggregates"]["agent"]["build_pass_rate"] == 1.0
    assert summary["aggregates"]["rule"]["build_pass_rate"] == 0.0
    assert summary["failure_distribution"]["agent"]["none"] == 1
    assert summary["failure_distribution"]["rule"]["CLASSIFY_FP"] == 1

    agent_pass = summary["pass_at_k"]["agent"]["demo-vue3"]
    assert (agent_pass["n"], agent_pass["c"]) == (1, 1)
    assert agent_pass["value"] == 1.0
    assert summary["pass_hat_k"]["agent"]["demo-vue3"]["value"] == 1.0
    assert summary["pass_at_k"]["rule"]["demo-vue3"]["c"] == 0

    async with get_session_factory()() as session:
        runs = (await session.execute(select(EvalRun))).scalars().all()
        results = (await session.execute(select(EvalResult))).scalars().all()
        leaked_tasks = (await session.execute(select(I18nTask))).scalars().all()
        leaked_projects = (await session.execute(select(Project))).scalars().all()
    assert len(runs) == 2
    assert len(results) == 2
    # Agent trials run on their own throw-away SQLite DB: the app DB only sees eval rows.
    assert not leaked_tasks
    assert not leaked_projects
    run_ids = {run.id for run in runs}
    for result in results:
        assert result.run_id in run_ids
        assert 0.0 <= result.f1_score <= 1.0
        assert result.trial_no == 1
        assert result.case_id == "demo-vue3"
    agent_run = next(run for run in runs if run.mode == "agent")
    assert agent_run.summary["aggregate"]["trials"] == 1
    assert len(agent_run.summary["rows"]) == 1
    assert agent_run.summary["pass_at_k"]["demo-vue3"]["value"] == 1.0


@pytest.mark.asyncio
async def test_runner_k_trials_pass_at_k(db):
    async with get_session_factory()() as session:
        summary = await run_evaluation(
            session, fixtures=["demo-react-ts"], modes=["rule"], k_trials=2, run_name="rule-k2"
        )

    assert len(summary["rows"]) == 2
    assert {row["trial_no"] for row in summary["rows"]} == {1, 2}
    stats = summary["pass_at_k"]["rule"]["demo-react-ts"]
    assert stats["n"] == 2
    assert stats["c"] == sum(1 for row in summary["rows"] if row["passed"])
    assert stats["value"] == metrics.pass_at_k(stats["n"], stats["c"], 2)
    assert summary["pass_hat_k"]["rule"]["demo-react-ts"]["value"] == metrics.pass_hat_k(
        stats["n"], stats["c"], 2
    )

    async with get_session_factory()() as session:
        results = (await session.execute(select(EvalResult))).scalars().all()
        runs = (await session.execute(select(EvalRun))).scalars().all()
    assert len(results) == 2 and len(runs) == 1


# --------------------------------------------------------------------------- API
@pytest.mark.asyncio
async def test_eval_api_create_list_detail(db):
    app = FastAPI()
    app.include_router(eval_router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://eval-test"
    ) as client:
        created_response = await client.post(
            "/api/v1/evals/runs",
            json={
                "fixtures": ["demo-vue3"],
                "modes": ["agent", "rule"],
                "k_trials": 1,
                "run_name": "api-eval",
            },
        )
        assert created_response.status_code == 201, created_response.text
        created = created_response.json()
        assert created["summary"]["run_name"] == "api-eval"
        assert len(created["run_ids"]) == 2
        assert len(created["runs"]) == 2
        assert {run["mode"] for run in created["runs"]} == {"agent", "rule"}
        assert created["summary"]["aggregates"]["agent"]["trials"] == 1

        listing = await client.get("/api/v1/evals/runs", params={"limit": 10})
        assert listing.status_code == 200
        listed_ids = {entry["id"] for entry in listing.json()}
        assert set(created["run_ids"]) <= listed_ids
        filtered = await client.get("/api/v1/evals/runs", params={"mode": "rule"})
        assert filtered.status_code == 200
        assert all(entry["mode"] == "rule" for entry in filtered.json())

        agent_id = next(run["id"] for run in created["runs"] if run["mode"] == "agent")
        detail = await client.get(f"/api/v1/evals/runs/{agent_id}")
        assert detail.status_code == 200
        payload = detail.json()
        assert payload["run"]["id"] == agent_id
        assert len(payload["results"]) == 1
        assert payload["results"][0]["case_id"] == "demo-vue3"
        assert payload["results"][0]["passed"] is True

        assert (await client.get("/api/v1/evals/runs/missing-run")).status_code == 404
        assert (
            await client.post("/api/v1/evals/runs", json={"fixtures": ["missing-fixture"]})
        ).status_code == 422
        assert (await client.post("/api/v1/evals/runs", json={"k_trials": 9})).status_code == 422
        assert (await client.post("/api/v1/evals/runs", json={"modes": ["manual"]})).status_code == 422
        assert (await client.post("/api/v1/evals/runs", json={"modes": []})).status_code == 422
