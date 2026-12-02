"""M4 evaluation harness: rule-only baseline, layered metrics and the agent-vs-rule runner."""

from app.evals.dataset import (
    DEFAULT_FIXTURES,
    EvalCase,
    GroundTruthSite,
    list_fixtures,
    load_case,
    load_cases,
)

__all__ = [
    "DEFAULT_FIXTURES",
    "EvalCase",
    "GroundTruthSite",
    "list_fixtures",
    "load_case",
    "load_cases",
]
