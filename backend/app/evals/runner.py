"""Offline evaluation runner: agent pipeline (mock LLM) vs rule-only baseline.

run_evaluation() is the single entry point used by the REST API and the tests. For every
fixture x mode x trial it produces one metric row, persists one EvalResult per row and one
EvalRun per mode, then returns a combined summary:

  rows                    per fixture/mode/trial metric rows
  aggregates              agent/rule mean metrics across fixtures and trials
  pass_at_k / pass_hat_k  per mode + fixture, computed over the k trials
  failure_distribution    failure-category histogram per mode

Agent trials run the REAL I18nWorkflow (mock LLM by default) against a throw-away SQLite
database and a throw-away DATA_DIR, so the application database and the real data directory
are never polluted. Rule trials run the deterministic scanner/rewriter/locale-writer/
validator pipeline on a temporary copy of the fixture. Both paths are fully offline: no
network, no MySQL, no external services.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.core.llm import LLMClient, MockLLM
from app.db.base import Base
from app.db.models import EvalResult, EvalRun, I18nTask, Project
from app.evals import metrics
from app.evals.dataset import DEFAULT_FIXTURES, EvalCase, load_cases
from app.evals.rule_baseline import run_rule_baseline
from app.infra.artifact_store import LocalArtifactStore
from app.orchestrator.workflow import I18nWorkflow

logger = logging.getLogger(__name__)

EVAL_MODES: tuple[str, ...] = ("agent", "rule")
MAX_TRIALS = 3
DEFAULT_TARGET_LANGS: tuple[str, ...] = ("en-US",)
PROMPT_VERSION = "v1"
RULE_MODEL_NAME = "rule-baseline"
_COPY_IGNORE = shutil.ignore_patterns("node_modules", ".git", "dist", "target", "__pycache__")


@dataclass
class TrialOutcome:
    """Metrics and diagnostics for one fixture/mode/trial."""

    mode: str
    case: EvalCase
    trial_no: int
    score: metrics.GroundTruthScore
    validation: dict[str, Any] = field(default_factory=dict)
    entries: dict[str, str] = field(default_factory=dict)
    translations: dict[str, dict[str, str]] = field(default_factory=dict)
    changed_files: list[str] = field(default_factory=list)
    tokens_used: int = 0
    cost_usd: float = 0.0
    duration_ms: int = 0
    aborted: bool = False
    error: str = ""
    glossary_hit_rate: float = 0.0

    @property
    def build_passed(self) -> bool:
        return metrics.build_passed(self.validation)

    @property
    def placeholder_ok(self) -> bool:
        return metrics.placeholder_ok(self.validation)

    @property
    def passed(self) -> bool:
        """A trial passes only when coverage, precision, placeholders and the build all hold."""
        return (
            not self.aborted
            and self.build_passed
            and self.placeholder_ok
            and self.score.expected_hit == self.score.expected_total
            and self.score.rejected_approved == 0
        )

    @property
    def failure_category(self) -> str:
        return metrics.failure_category(
            expect_total=self.score.expected_total,
            expect_hit=self.score.expected_hit,
            false_positives=self.score.rejected_approved,
            validation=self.validation,
            loop_aborted=self.aborted,
        )

    def to_row(self) -> dict[str, Any]:
        """JSON-friendly row stored in the run summary (and copied into EvalResult)."""
        return {
            "mode": self.mode,
            "case_id": self.case.name,
            "framework": self.case.framework,
            "trial_no": self.trial_no,
            "precision": self.score.precision,
            "recall": self.score.recall,
            "f1": self.score.f1,
            "false_positive_rate": self.score.false_positive_rate,
            "build_passed": self.build_passed,
            "placeholder_ok": self.placeholder_ok,
            "glossary_hit_rate": self.glossary_hit_rate,
            "judge_score": 0.0,
            "passed": self.passed,
            "failure_category": self.failure_category,
            "tokens_used": self.tokens_used,
            "cost_usd": round(self.cost_usd, 6),
            "duration_ms": self.duration_ms,
            "expected_total": self.score.expected_total,
            "expected_hit": self.score.expected_hit,
            "rejected_total": self.score.rejected_total,
            "rejected_approved": self.score.rejected_approved,
            "keys": len(self.entries),
            "changed_files": len(self.changed_files),
            "aborted": self.aborted,
            "error": self.error,
        }


# ---------------------------------------------------------------------------- agent mode
async def _run_agent_workflow(
    case: EvalCase, trial_no: int, llm: LLMClient, tmp_dir: Path
) -> TrialOutcome:
    """Run the hybrid workflow on an isolated SQLite DB + DATA_DIR and extract its metrics."""
    # Keep the workflow's agent/mock switch consistent with the injected client: a real
    # provider must run the ReAct planning path and hit the real API, while MockLLM stays
    # fully offline. Without this, injecting a real LLM into an eval would silently skip ReAct.
    provider = "mock" if isinstance(llm, MockLLM) else "openai"
    settings = get_settings().model_copy(
        update={"data_dir": tmp_dir / "data", "llm_provider": provider}
    )
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_dir / 'eval.db'}", connect_args={"check_same_thread": False}
    )
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            project = Project(
                name=f"eval-{case.name}", repo_url=str(case.repo), repo_provider="local"
            )
            session.add(project)
            await session.flush()
            task = I18nTask(
                project_id=project.id,
                target_branch=f"feat/eval-{case.name}",
                target_langs=list(DEFAULT_TARGET_LANGS),
            )
            session.add(task)
            await session.commit()

            workflow = I18nWorkflow(session, task, llm, project=project)
            # Isolate every DATA_DIR-backed path (workspace copies, artifacts) from the app.
            workflow.settings = settings
            workflow.artifacts = LocalArtifactStore(root=settings.artifact_root)

            result = await workflow.run()
            approved = {decision.candidate_id for decision in workflow.decisions}
            score = metrics.score_ground_truth(
                case.scored_expect, case.scored_reject, workflow.candidates, approved
            )
            translations = {
                key: dict(value) for key, value in workflow.translations.items()
            }
            return TrialOutcome(
                mode="agent",
                case=case,
                trial_no=trial_no,
                score=score,
                validation=dict(workflow.validation or {}),
                entries=dict(workflow.entries),
                translations=translations,
                changed_files=list(workflow.changed_files),
                tokens_used=int(task.total_prompt_tokens + task.total_completion_tokens),
                cost_usd=float(task.estimated_cost_usd or 0.0),
                aborted=result.status != "WAITING_APPROVAL",
                error=""
                if result.status == "WAITING_APPROVAL"
                else f"workflow finished with {result.status} code={result.report.get('code', '')}",
                glossary_hit_rate=metrics.glossary_hit_rate(
                    workflow.entries,
                    workflow.translations,
                    metrics.DEFAULT_GLOSSARY,
                    list(DEFAULT_TARGET_LANGS),
                ),
            )
    finally:
        await engine.dispose()


async def _run_agent_trial(case: EvalCase, trial_no: int, llm: LLMClient) -> TrialOutcome:
    tmp_dir = Path(tempfile.mkdtemp(prefix=f"i18n-eval-{case.name}-"))
    started = time.perf_counter()
    outcome: TrialOutcome
    try:
        outcome = await _run_agent_workflow(case, trial_no, llm, tmp_dir)
    except Exception as exc:  # one broken trial must not abort the whole evaluation
        logger.exception("agent evaluation trial failed (%s, trial %s)", case.name, trial_no)
        outcome = TrialOutcome(
            mode="agent",
            case=case,
            trial_no=trial_no,
            score=metrics.score_ground_truth(case.scored_expect, case.scored_reject, [], set()),
            aborted=True,
            error=f"{type(exc).__name__}: {exc}",
        )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    outcome.duration_ms = int((time.perf_counter() - started) * 1000)
    return outcome


# ----------------------------------------------------------------------------- rule mode
def _rule_trial_sync(case: EvalCase, trial_no: int, repo: Path) -> TrialOutcome:
    baseline = run_rule_baseline(
        repo,
        case.framework,
        source_lang=case.source_lang,
        target_langs=list(DEFAULT_TARGET_LANGS),
    )
    score = metrics.score_ground_truth(
        case.scored_expect, case.scored_reject, baseline.candidates, baseline.approved_ids
    )
    return TrialOutcome(
        mode="rule",
        case=case,
        trial_no=trial_no,
        score=score,
        validation=dict(baseline.validation),
        entries=dict(baseline.entries),
        translations={key: dict(value) for key, value in baseline.translations.items()},
        changed_files=list(baseline.changed_files),
        glossary_hit_rate=metrics.glossary_hit_rate(
            baseline.entries,
            baseline.translations,
            metrics.DEFAULT_GLOSSARY,
            list(DEFAULT_TARGET_LANGS),
        ),
    )


async def _run_rule_trial(case: EvalCase, trial_no: int) -> TrialOutcome:
    tmp_dir = Path(tempfile.mkdtemp(prefix=f"i18n-eval-rule-{case.name}-"))
    started = time.perf_counter()
    outcome: TrialOutcome
    try:
        repo = tmp_dir / "repo"
        await asyncio.to_thread(shutil.copytree, case.repo, repo, ignore=_COPY_IGNORE)
        outcome = await asyncio.to_thread(_rule_trial_sync, case, trial_no, repo)
    except Exception as exc:  # pragma: no cover - defensive, mirrors the agent path
        logger.exception("rule evaluation trial failed (%s, trial %s)", case.name, trial_no)
        outcome = TrialOutcome(
            mode="rule",
            case=case,
            trial_no=trial_no,
            score=metrics.score_ground_truth(case.scored_expect, case.scored_reject, [], set()),
            aborted=True,
            error=f"{type(exc).__name__}: {exc}",
        )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    outcome.duration_ms = int((time.perf_counter() - started) * 1000)
    return outcome


async def _run_trial(
    mode: str, case: EvalCase, trial_no: int, llm: LLMClient
) -> TrialOutcome:
    if mode == "agent":
        return await _run_agent_trial(case, trial_no, llm)
    return await _run_rule_trial(case, trial_no)


# ------------------------------------------------------------------------- aggregation
def aggregate_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Mean of every score column plus rates, sums for cost/tokens/latency."""
    aggregate: dict[str, Any] = {"trials": len(rows)}
    for column in ("precision", "recall", "f1", "false_positive_rate", "glossary_hit_rate"):
        aggregate[column] = metrics.mean(row[column] for row in rows)
    for column, label in (
        ("build_passed", "build_pass_rate"),
        ("placeholder_ok", "placeholder_rate"),
        ("passed", "pass_rate"),
    ):
        aggregate[label] = metrics.mean(1.0 if row[column] else 0.0 for row in rows)
    aggregate["tokens_used"] = sum(int(row["tokens_used"]) for row in rows)
    aggregate["cost_usd"] = round(sum(float(row["cost_usd"]) for row in rows), 6)
    aggregate["duration_ms"] = sum(int(row["duration_ms"]) for row in rows)
    return aggregate


def _pass_metrics(
    cases: list[EvalCase], rows: list[dict[str, Any]], k_trials: int
) -> tuple[dict[str, dict[str, float]], dict[str, dict[str, float]]]:
    """Per fixture pass@k / pass^k over the k trials."""
    pass_at: dict[str, dict[str, float]] = {}
    pass_hat: dict[str, dict[str, float]] = {}
    for case in cases:
        trials = [row for row in rows if row["case_id"] == case.name]
        n = len(trials)
        c = sum(1 for row in trials if row["passed"])
        stats = {"n": n, "c": c}
        pass_at[case.name] = {
            **stats,
            "value": metrics.pass_at_k(n, c, k_trials) if n else 0.0,
        }
        pass_hat[case.name] = {
            **stats,
            "value": metrics.pass_hat_k(n, c, k_trials) if n else 0.0,
        }
    return pass_at, pass_hat


def _mode_summary(
    run_name: str,
    mode: str,
    model_name: str,
    cases: list[EvalCase],
    rows: list[dict[str, Any]],
    k_trials: int,
) -> dict[str, Any]:
    pass_at, pass_hat = _pass_metrics(cases, rows, k_trials)
    return {
        "run_name": run_name,
        "mode": mode,
        "model_name": model_name,
        "fixtures": [case.name for case in cases],
        "k_trials": k_trials,
        "rows": rows,
        "aggregate": aggregate_rows(rows),
        "pass_at_k": pass_at,
        "pass_hat_k": pass_hat,
        "failure_distribution": metrics.failure_distribution(
            row["failure_category"] for row in rows
        ),
    }


def _model_name(mode: str, llm: LLMClient | None) -> str:
    if mode != "agent":
        return RULE_MODEL_NAME
    if llm is None:
        return ""
    return str(getattr(llm, "model_name", "") or type(llm).__name__)


def _to_eval_result(run_id: str, outcome: TrialOutcome) -> EvalResult:
    return EvalResult(
        run_id=run_id,
        case_id=outcome.case.name,
        framework=outcome.case.framework,
        trial_no=outcome.trial_no,
        precision_score=outcome.score.precision,
        recall_score=outcome.score.recall,
        f1_score=outcome.score.f1,
        false_positive_rate=outcome.score.false_positive_rate,
        build_passed=outcome.build_passed,
        placeholder_ok=outcome.placeholder_ok,
        glossary_hit_rate=outcome.glossary_hit_rate,
        judge_score=0.0,
        passed=outcome.passed,
        failure_category=outcome.failure_category,
        tokens_used=outcome.tokens_used,
        cost_usd=outcome.cost_usd,
        duration_ms=outcome.duration_ms,
    )


# --------------------------------------------------------------------------- entry point
def _as_sequence(value: Any, default: tuple[str, ...]) -> list[str]:
    """Normalise list/tuple/single-string input so one fixture cannot be iterated char by char."""
    if value is None:
        return list(default)
    if isinstance(value, str):
        return [value]
    return list(value)


async def run_evaluation(
    session: AsyncSession,
    fixtures: list[str] | tuple[str, ...] | str | None = None,
    modes: list[str] | tuple[str, ...] | str | None = None,
    k_trials: int = 1,
    run_name: str | None = None,
    *,
    fixtures_dir: Path | str | None = None,
    llm: LLMClient | None = None,
) -> dict[str, Any]:
    """Run the requested fixtures/modes/trials, persist the rows and return the summary.

    session is the APPLICATION database session: only EvalRun / EvalResult rows are written
    through it. Agent trials use their own throw-away SQLite database, so evaluation never
    pollutes the main database.
    """
    fixture_names = [
        str(name).strip()
        for name in _as_sequence(fixtures, DEFAULT_FIXTURES)
        if str(name).strip()
    ]
    cases = load_cases(fixture_names, fixtures_dir)

    mode_list = [str(mode).strip().lower() for mode in _as_sequence(modes, EVAL_MODES)]
    mode_list = [mode for mode in mode_list if mode]
    if not mode_list:
        raise ValueError("at least one evaluation mode is required")
    unsupported = [mode for mode in mode_list if mode not in EVAL_MODES]
    if unsupported:
        raise ValueError(
            f"unsupported evaluation mode(s): {', '.join(unsupported)}; "
            f"supported: {', '.join(EVAL_MODES)}"
        )
    mode_list = list(dict.fromkeys(mode_list))

    trials = int(k_trials)
    if not 1 <= trials <= MAX_TRIALS:
        raise ValueError(f"k_trials must be between 1 and {MAX_TRIALS}, got {k_trials}")

    clean_name = (run_name or "").strip()
    if not clean_name:
        clean_name = f"eval-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    if len(clean_name) > 128:
        raise ValueError("run_name must be at most 128 characters")

    client = llm or MockLLM()
    started = time.perf_counter()
    run_records: list[dict[str, Any]] = []
    all_rows: list[dict[str, Any]] = []

    for mode in mode_list:
        model_name = _model_name(mode, client)
        run = EvalRun(
            run_name=clean_name,
            mode=mode,
            model_name=model_name,
            prompt_version=PROMPT_VERSION,
            ablation_flags={
                "harness": "app.evals.runner",
                "fixtures": [case.name for case in cases],
                "modes": mode_list,
                "k_trials": trials,
            },
            k_trials=trials,
            summary={},
        )
        session.add(run)
        await session.flush()
        rows: list[dict[str, Any]] = []
        for case in cases:
            for trial_no in range(1, trials + 1):
                outcome = await _run_trial(mode, case, trial_no, client)
                rows.append(outcome.to_row())
                session.add(_to_eval_result(run.id, outcome))
        summary = _mode_summary(clean_name, mode, model_name, cases, rows, trials)
        run.summary = summary
        all_rows.extend(rows)
        run_records.append(
            {
                "id": run.id,
                "run_name": clean_name,
                "mode": mode,
                "model_name": model_name,
                "k_trials": trials,
                "aggregate": summary["aggregate"],
                "pass_at_k": summary["pass_at_k"],
                "pass_hat_k": summary["pass_hat_k"],
                "failure_distribution": summary["failure_distribution"],
            }
        )

    await session.commit()

    return {
        "run_name": clean_name,
        "fixtures": [case.name for case in cases],
        "modes": mode_list,
        "k_trials": trials,
        "run_ids": [record["id"] for record in run_records],
        "runs": run_records,
        "rows": all_rows,
        "aggregates": {record["mode"]: record["aggregate"] for record in run_records},
        "pass_at_k": {record["mode"]: record["pass_at_k"] for record in run_records},
        "pass_hat_k": {record["mode"]: record["pass_hat_k"] for record in run_records},
        "failure_distribution": {
            record["mode"]: record["failure_distribution"] for record in run_records
        },
        "duration_ms": int((time.perf_counter() - started) * 1000),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
