#!/usr/bin/env python
"""Preflight check for the configured LLM endpoint.

Run this right after putting a real API key in `backend/.env`:

    cd backend && uv run python scripts/preflight_llm.py
    cd backend && uv run python scripts/preflight_llm.py --model deepseek-reasoner

It verifies, in order:
  1. configuration is coherent (provider / base URL / model / key present)
  2. the endpoint answers a trivial chat completion
  3. structured JSON output matches the classifier schema on real candidates
  4. translation preserves {{placeholders}}
  5. tool calling works (the ReAct planning phase depends on it)

Nothing is written to the database; this only exercises the model client.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.config import get_settings, reset_settings_cache  # noqa: E402
from app.core.llm import (  # noqa: E402
    ClassificationBatch,
    LLMError,
    OpenAILLM,
    TranslationBatch,
    parse_model,
)

# Three real sites from the demo fixture: one positive, one negative (log), one interpolated.
SAMPLE_ITEMS = [
    {
        "id": "c1",
        "text": "请输入用户名",
        "kind": "jsx_string",
        "node_type": "string_fragment",
        "file": "src/components/LoginForm.tsx",
        "line": 42,
        "attr": "placeholder",
        "template": "",
        "placeholders": [],
        "enclosing": "LoginForm",
        "line_code": 'placeholder="请输入用户名"',
        "context": (
            '<label htmlFor="username">用户名</label>\n<input\n  id="username"\n  placeholder="请输入用户名"'
        ),
    },
    {
        "id": "c2",
        "text": "登录失败",
        "kind": "string",
        "node_type": "string_fragment",
        "file": "src/components/LoginForm.tsx",
        "line": 29,
        "attr": "",
        "template": "",
        "placeholders": [],
        "enclosing": "handleSubmit",
        "line_code": 'console.error("登录失败", err);',
        "context": '} catch (err) {\n  // 负样本：开发者日志\n  console.error("登录失败", err);',
    },
    {
        "id": "c3",
        "text": "`共 ${total} ${currency}`",
        "kind": "template",
        "node_type": "template_string",
        "file": "src/components/OrderCard.tsx",
        "line": 6,
        "attr": "",
        "template": "共 {{total}} {{currency}}",
        "placeholders": ["total", "currency"],
        "enclosing": "OrderCard",
        "line_code": "const label = `共 ${total} ${currency}`;",
        "context": (
            "export function OrderCard({ total, currency, paid }) {\n"
            "  const label = `共 ${total} ${currency}`;"
        ),
    },
]

CLASSIFY_SYSTEM = (
    "You classify source-code text sites for internationalisation. For each item decide need_i18n "
    "(true only for user-facing copy), produce a dot/snake i18n_key consistent with the file path, "
    "and turn interpolated expressions into {{var}} placeholders. Logs, comments, tests, SQL, regex, "
    "enum values and internal identifiers must have need_i18n=false. Reply with JSON matching the "
    'ClassificationBatch schema: {"items": [...]}.'
)
TRANSLATE_SYSTEM = (
    "You translate UI copy. Preserve every {{placeholder}} exactly, keep the same tone, and reply "
    'with JSON matching TranslationBatch: {"items": [{"i18n_key", "source_text", "translated_text"}]}.'
)

OK = "\033[32m✓\033[0m"
BAD = "\033[31m✗\033[0m"


def _check(label: str, ok: bool, detail: str = "") -> bool:
    print(f"  {OK if ok else BAD} {label}" + (f" — {detail}" if detail else ""))
    return ok


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", help="override LLM_MODEL for this run")
    ap.add_argument("--base-url", help="override LLM_BASE_URL for this run")
    args = ap.parse_args()

    if args.model or args.base_url:
        import os

        if args.model:
            os.environ["LLM_MODEL"] = args.model
        if args.base_url:
            os.environ["LLM_BASE_URL"] = args.base_url
        reset_settings_cache()

    s = get_settings()
    print("\n=== 1. configuration ===")
    provider = s.llm_provider.lower()
    print(f"  provider : {provider}")
    print(f"  base_url : {s.llm_base_url or '(SDK default)'}")
    print(f"  model    : {s.llm_model or '(unset)'}")
    print(
        f"  api_key  : {'set (' + str(len(s.llm_api_key or '')) + ' chars)' if s.llm_api_key else 'MISSING'}"
    )
    if provider == "mock":
        print(f"\n{BAD} LLM_PROVIDER is still 'mock'. Set LLM_PROVIDER=openai in backend/.env first.")
        return 2
    if not s.llm_api_key:
        print(f"\n{BAD} LLM_API_KEY is empty. Paste the DeepSeek key into backend/.env.")
        return 2

    client = OpenAILLM()
    failures = 0
    try:
        print("\n=== 2. basic chat ===")
        try:
            resp = await client.chat([{"role": "user", "content": "Reply with exactly: pong"}], temperature=0)
            ok = bool(resp.content.strip())
            failures += 0 if ok else 1
            _check("endpoint reachable", ok, resp.content.strip()[:60])
            _check("usage reported", resp.usage.total_tokens > 0, f"{resp.usage.total_tokens} tokens")
        except LLMError as exc:
            _check("endpoint reachable", False, str(exc))
            return 1

        print("\n=== 3. structured classification (3 real candidates) ===")
        try:
            resp = await client.chat(
                [
                    {"role": "system", "content": CLASSIFY_SYSTEM},
                    {"role": "user", "content": json.dumps({"items": SAMPLE_ITEMS}, ensure_ascii=False)},
                ],
                response_model=ClassificationBatch,
            )
            parsed = parse_model(resp.content, ClassificationBatch)
            by_id = {it.id: it for it in parsed.items}
            _check("json schema valid", len(by_id) == 3, f"{len(by_id)}/3 items returned")

            ui = by_id.get("c1")
            _check("user-facing copy approved", bool(ui and ui.need_i18n), ui.i18n_key if ui else "")
            log = by_id.get("c2")
            _check(
                "console.error rejected",
                bool(log is not None and not log.need_i18n),
                log.reason if log else "missing",
            )
            tpl = by_id.get("c3")
            holes = set(tpl.placeholders) if tpl else set()
            _check(
                "template placeholders extracted",
                {"total", "currency"} <= holes,
                f"placeholders={sorted(holes)}",
            )
            print(f"    keys: {[d.i18n_key for d in parsed.items if d.need_i18n]}")
        except (LLMError, ValueError) as exc:
            failures += 1
            _check("structured output", False, str(exc)[:200])

        print("\n=== 4. translation keeps placeholders ===")
        try:
            entries = [{"i18n_key": "users.count", "source_text": "共 {{total}} 名用户"}]
            resp = await client.chat(
                [
                    {"role": "system", "content": TRANSLATE_SYSTEM},
                    {
                        "role": "user",
                        "content": json.dumps({"target_lang": "en-US", "items": entries}, ensure_ascii=False),
                    },
                ],
                response_model=TranslationBatch,
            )
            tr = parse_model(resp.content, TranslationBatch).items[0]
            _check("placeholder preserved", "{{total}}" in tr.translated_text, tr.translated_text)
        except (LLMError, ValueError) as exc:
            failures += 1
            _check("translation", False, str(exc)[:200])

        print("\n=== 5. tool calling (ReAct planning) ===")
        tools = [
            {
                "type": "function",
                "function": {
                    "name": "finish_plan",
                    "description": "Return the migration plan.",
                    "parameters": {
                        "type": "object",
                        "properties": {"framework": {"type": "string"}},
                        "required": ["framework"],
                    },
                },
            }
        ]
        try:
            resp = await client.chat(
                [
                    {"role": "system", "content": "You are a planning agent. Call finish_plan once."},
                    {
                        "role": "user",
                        "content": "The repo is a React project. Finish the plan with framework=react.",
                    },
                ],
                tools=tools,
            )
            called = [c for c in resp.tool_calls if c.name == "finish_plan"]
            _check("function calling works", bool(called), called[0].arguments if called else "no tool call")
        except LLMError as exc:
            failures += 1
            _check("function calling", False, str(exc)[:200])

        print("\n=== token accounting ===")
        print(
            f"  prompt={client.acc.usage.prompt_tokens} completion={client.acc.usage.completion_tokens} "
            f"cached={client.acc.usage.cached_tokens} cost≈${client.acc.usage.cost_usd:.6f} "
            f"(pricing model={client.model_name})"
        )
    finally:
        await client.close()

    if failures:
        print(f"\n{BAD} {failures} check(s) failed — the agent path may not work reliably with this model.")
        return 1
    print(f"\n{OK} all checks passed. You can now switch the app to this model and run a real task.")
    print(
        "   Next: restart the backend, then POST /api/v1/tasks and watch the PLAN stage produce a real plan."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
