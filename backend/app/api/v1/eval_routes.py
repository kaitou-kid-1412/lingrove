"""REST API for the M4 evaluation dashboard: run, list and inspect evaluations.

The router is intentionally self-contained: request/response models live in this file (the
shared schemas module is owned by the M1/M2 API surface). Register it in app.main with:

    from app.api.v1.eval_routes import router as eval_router
    app.include_router(eval_router)

Endpoints
  POST /api/v1/evals/runs        run agent and/or rule evaluation and persist EvalRun rows
  GET  /api/v1/evals/runs        newest runs first (optional mode filter)
  GET  /api/v1/evals/runs/{id}   one run plus its per-fixture/trial EvalResult rows
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import get_session
from app.db.models import EvalResult, EvalRun
from app.evals.dataset import DEFAULT_FIXTURES
from app.evals.runner import EVAL_MODES, MAX_TRIALS, run_evaluation

router = APIRouter(prefix="/api/v1", tags=["evals"])

DEFAULT_MODES: tuple[str, ...] = ("agent", "rule")


class EvalRunCreate(BaseModel):
    """Body of POST /evals/runs; every field is optional with a safe default."""

    fixtures: list[str] = Field(default_factory=lambda: list(DEFAULT_FIXTURES))
    modes: list[str] = Field(default_factory=lambda: list(DEFAULT_MODES))
    k_trials: int = Field(default=1, ge=1, le=MAX_TRIALS)
    run_name: str | None = Field(default=None, max_length=128)

    @field_validator("fixtures")
    @classmethod
    def _validate_fixtures(cls, value: list[str]) -> list[str]:
        names = [str(name).strip() for name in value if str(name).strip()]
        if not names:
            raise ValueError("fixtures must not be empty")
        unknown = [name for name in names if name not in DEFAULT_FIXTURES]
        if unknown:
            raise ValueError(
                f"unknown fixture(s): {', '.join(unknown)}; "
                f"available: {', '.join(DEFAULT_FIXTURES)}"
            )
        return list(dict.fromkeys(names))

    @field_validator("modes")
    @classmethod
    def _validate_modes(cls, value: list[str]) -> list[str]:
        modes = [str(mode).strip().lower() for mode in value if str(mode).strip()]
        if not modes:
            raise ValueError("modes must not be empty")
        unsupported = [mode for mode in modes if mode not in EVAL_MODES]
        if unsupported:
            raise ValueError(
                f"unsupported mode(s): {', '.join(unsupported)}; "
                f"supported: {', '.join(EVAL_MODES)}"
            )
        return list(dict.fromkeys(modes))


class EvalResultOut(BaseModel):
    id: str
    run_id: str
    case_id: str
    framework: str
    trial_no: int
    precision_score: float
    recall_score: float
    f1_score: float
    false_positive_rate: float
    build_passed: bool
    placeholder_ok: bool
    glossary_hit_rate: float
    judge_score: float
    passed: bool
    failure_category: str
    tokens_used: int
    cost_usd: float
    duration_ms: int
    trace_id: str

    model_config = {"from_attributes": True}


class EvalRunOut(BaseModel):
    id: str
    run_name: str
    mode: str
    model_name: str
    prompt_version: str
    ablation_flags: dict[str, Any]
    k_trials: int
    summary: dict[str, Any]
    created_at: datetime

    model_config = {"from_attributes": True}


class EvalRunCreatedOut(BaseModel):
    run_ids: list[str]
    runs: list[EvalRunOut]
    summary: dict[str, Any]


class EvalRunDetailOut(BaseModel):
    run: EvalRunOut
    results: list[EvalResultOut]


@router.post("/evals/runs", response_model=EvalRunCreatedOut, status_code=201)
async def create_eval_run(
    body: EvalRunCreate, session: AsyncSession = Depends(get_session)
) -> EvalRunCreatedOut:
    """Run the requested fixtures/modes/trials and persist the results.

    The call is synchronous (the mock LLM keeps a single fixture well under a second), so the
    response already contains the full summary. Each requested mode becomes one EvalRun row;
    every fixture/trial becomes one EvalResult row under its mode's run.
    """
    summary = await run_evaluation(
        session,
        fixtures=body.fixtures,
        modes=body.modes,
        k_trials=body.k_trials,
        run_name=body.run_name,
    )
    run_ids = list(summary.get("run_ids") or [])
    rows = (
        (await session.execute(select(EvalRun).where(EvalRun.id.in_(run_ids)))).scalars().all()
    )
    by_id = {run.id: run for run in rows}
    ordered = [by_id[run_id] for run_id in run_ids if run_id in by_id]
    return EvalRunCreatedOut(
        run_ids=run_ids,
        runs=[EvalRunOut.model_validate(run) for run in ordered],
        summary=summary,
    )


@router.get("/evals/runs", response_model=list[EvalRunOut])
async def list_eval_runs(
    limit: int = Query(20, ge=1, le=100),
    mode: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[EvalRun]:
    """Newest runs first; optionally filtered by mode (agent / rule)."""
    query = select(EvalRun).order_by(EvalRun.created_at.desc()).limit(limit)
    if mode:
        query = query.where(EvalRun.mode == mode)
    return list((await session.execute(query)).scalars().all())


@router.get("/evals/runs/{run_id}", response_model=EvalRunDetailOut)
async def get_eval_run(
    run_id: str, session: AsyncSession = Depends(get_session)
) -> EvalRunDetailOut:
    """One run plus every EvalResult row produced under it."""
    run = (
        await session.execute(select(EvalRun).where(EvalRun.id == run_id))
    ).scalar_one_or_none()
    if run is None:
        raise HTTPException(404, "eval run not found")
    results = (
        (
            await session.execute(
                select(EvalResult)
                .where(EvalResult.run_id == run_id)
                .order_by(EvalResult.case_id, EvalResult.trial_no)
            )
        )
        .scalars()
        .all()
    )
    return EvalRunDetailOut(
        run=EvalRunOut.model_validate(run),
        results=[EvalResultOut.model_validate(result) for result in results],
    )
