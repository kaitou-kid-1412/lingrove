#!/usr/bin/env python
"""Run the M4 evaluation harness against the REAL configured LLM (DeepSeek etc.).

The REST API intentionally pins mock mode to avoid accidental spend; this script is the
explicit opt-in path used to produce the real-model baseline:

    cd backend && uv run python scripts/eval_real_llm.py
    cd backend && uv run python scripts/eval_real_llm.py --fixtures demo-react-ts --k 2

It reuses app.evals.runner (agent mode only) and persists EvalRun/EvalResult rows, so the
result also shows up in the web dashboard. Requires LLM_PROVIDER=openai + a valid key in
backend/.env. Cost is printed at the end (mock baseline is free).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.config import get_settings, reset_settings_cache  # noqa: E402
from app.core.llm import OpenAILLM  # noqa: E402
from app.db.base import get_session_factory  # noqa: E402
from app.evals.dataset import DEFAULT_FIXTURES  # noqa: E402
from app.evals.runner import run_evaluation  # noqa: E402


async def main() -> int:
    parser = argparse.ArgumentParser(description="Real-LLM evaluation baseline")
    parser.add_argument("--fixtures", nargs="+", default=list(DEFAULT_FIXTURES))
    parser.add_argument("--k", type=int, default=1, help="trials per fixture (1..3)")
    parser.add_argument("--run-name", default="")
    parser.add_argument("--temperature", type=float, default=None)
    args = parser.parse_args()

    reset_settings_cache()
    settings = get_settings()
    if settings.is_mock_llm:
        print("LLM_PROVIDER is mock; set LLM_PROVIDER=openai and LLM_API_KEY in backend/.env first.")
        return 2
    if not settings.llm_api_key:
        print("LLM_API_KEY is missing in backend/.env.")
        return 2

    llm = OpenAILLM()
    run_name = args.run_name or f"real-{settings.llm_model}-k{args.k}"
    try:
        async with get_session_factory()() as session:
            summary = await run_evaluation(
                session,
                fixtures=args.fixtures,
                modes=["agent"],
                k_trials=args.k,
                run_name=run_name,
                llm=llm,
            )
    finally:
        await llm.close()

    print(json.dumps(summary.get("aggregates", {}), ensure_ascii=False, indent=2))
    print(json.dumps(summary.get("pass_at_k", {}), ensure_ascii=False, indent=2))
    print("rows:")
    for row in summary.get("rows", []):
        print(
            "  %-18s %-6s f1=%.3f p=%.3f r=%.3f build=%s passed=%s failure=%s tokens=%d cost=$%.4f"
            % (
                row["case_id"],
                row["mode"],
                row["f1"],
                row["precision"],
                row["recall"],
                row["build_passed"],
                row["passed"],
                row["failure_category"] or "none",
                row["tokens_used"],
                row["cost_usd"],
            )
        )
    print("run_ids:", summary.get("run_ids"))
    print("model:", getattr(llm, "model_name", "?"), "| k:", args.k, "| fixtures:", args.fixtures)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
