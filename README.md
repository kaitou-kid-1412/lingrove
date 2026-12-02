<p align="center">
  <a href="https://github.com/kaitou-kid-1412/lingrove">
    <img src="site/assets/banner.png" alt="Lingrove — Agentic i18n for codebases that never planned for it" width="100%">
  </a>
</p>

<p align="center">
  <a href="https://github.com/kaitou-kid-1412/lingrove/actions/workflows/ci.yml"><img src="https://github.com/kaitou-kid-1412/lingrove/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-3776AB.svg?logo=python&logoColor=white" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/react-18-61DAFB.svg?logo=react&logoColor=black" alt="React 18">
  <img src="https://img.shields.io/badge/tests-97%20passing-brightgreen.svg" alt="97 tests">
  <img src="https://img.shields.io/badge/status-beta-orange.svg" alt="Status: beta">
  <a href="https://kaitou-kid-1412.github.io/lingrove/"><img src="https://img.shields.io/badge/live%20demo-GitHub%20Pages-6d28d9.svg" alt="Live demo"></a>
</p>

<p align="center">
  <b>React · Vue 3 · Spring Boot</b> &nbsp;·&nbsp; <b>deterministic AST rewriting</b> &nbsp;·&nbsp; <b>human-in-the-loop</b> &nbsp;·&nbsp; <b>measurable evals</b>
</p>

Lingrove internationalises existing codebases without letting a language model rewrite your source files. The LLM decides *what* is user-facing copy; a framework-aware AST engine performs every edit; translators and reviewers stay in control of *how* it is translated.

**[Visit the product site →](https://kaitou-kid-1412.github.io/lingrove/)** — a static product overview hosted for free on GitHub Pages. The full pipeline runs locally or on your own infrastructure; this page does not host the backend.

[Quick start](#quick-start) · [How it works](#how-it-works) · [Evaluation](#evaluation) · [CLI & MCP](#cli--mcp) · [中文说明](./README.zh-CN.md)

---

## Why Lingrove

Most "AI i18n" tools ask a model to edit your code. That demos well and fails in production. Lingrove splits responsibilities:

- **The model judges; the AST edits.** Classification and translation are model work. Hook injection, JSX/attribute rewriting, locale-file updates and Spring message conversion are deterministic Python — no generated code, no hallucinated syntax.
- **Human approval is part of the pipeline.** Every run pauses at a review checkpoint with a GitLab-style diff, editable translations and per-key ignore toggles. Nothing reaches your remote until a reviewer approves.
- **Memory compounds.** Approved terminology, ignore rules and reviewer feedback are persisted and injected into later runs.
- **Quality is measured, not claimed.** Precision/recall/F1, build pass rate, placeholder fidelity, glossary hit rate and pass@k are all part of the built-in benchmark, with a rule-only baseline for comparison.

<p align="center">
  <img src="site/assets/demo-review.png" width="100%" alt="Lingrove approval workbench: file tree and unified diff">
</p>

## What it covers

| Stack | Copy sites handled | Rewrite target |
| :--- | :--- | :--- |
| **React** | JSX text, attributes (`placeholder`, `title`, `aria-label`, `alt`), ternaries, template literals, text + expression sentences, module constants, class components, `memo` / `forwardRef` components | `t()` hook, or `i18n.t()` for module/class scope |
| **Vue 3** | Template text and interpolations, dynamic attributes, Options API, `<script setup>`, plain `.ts/.js` modules | `$t()`, `this.$t()`, `i18n.global.t()` |
| **Spring Boot** | Controller/service copy, Bean Validation messages, `String.format` arguments, notification and exception text | `I18nUtils.getMessage()`, `messages_*.properties`, `ValidationMessages_*.properties` |

Also included: negative-sample protection (logs, comments, tests, SQL, class names), key/placeholder validation, resumable batches, SSE live progress, GitLab/GitHub MR creation and a three-layer memory system.

## How it works

<p align="center">
  <img src="site/assets/architecture.png" width="100%" alt="Lingrove pipeline: scanners, classifier, rewriter, translator, validator and human approval">
</p>


**The planner** explores the repository (file tree, framework config, representative components) and emits a structured plan. Budget guards force a deterministic fallback instead of looping forever.

**The scanners** use tree-sitter grammars to produce candidates with byte spans, placeholders, scope and negative samples.

**The classifier** answers one question — is this user-facing? — under a strict JSON schema. Placeholders invented by the model are sanitised against scanner ground truth.

**The rewriter** is pure Python: hook injection, `t()` / `$t()` / `getMessage()` calls, locale files. The model never writes code.

**The validator** reparses every changed file, checks key existence, placeholder parity and residual source-language text before the approval gate opens.

## Quick start

### Prerequisites

- Python **3.11+** with [uv](https://docs.astral.sh/uv/)
- Node.js **18+** with pnpm
- MySQL 8+ *optional* — SQLite is the zero-config default

### Backend

```bash
git clone https://github.com/kaitou-kid-1412/lingrove.git
cd lingrove/backend
cp .env.example .env        # defaults to SQLite + offline mock LLM
uv sync
uv run uvicorn app.main:app --reload --port 8000
```

### Frontend

```bash
cd ../frontend
pnpm install
pnpm dev
```

Open **http://localhost:5173**, add a project with the absolute path of a local repository (the `fixtures/` directory contains small React/Vue/Spring examples **and** the benchmark ground truth used by the tests), and create a task.

<details>
<summary><b>Use a real LLM (DeepSeek, Qwen, GLM, OpenAI…)</b></summary>

Lingrove speaks the OpenAI-compatible API. Put the credentials in `backend/.env`:

```dotenv
LLM_PROVIDER=openai
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_MODEL=deepseek-chat
LLM_API_KEY=sk-your-key
```

Then verify the endpoint before spending tokens:

```bash
cd backend
uv run python scripts/preflight_llm.py
```

</details>

<details>
<summary><b>Use MySQL instead of SQLite</b></summary>

```sql
CREATE DATABASE lingrove CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
CREATE DATABASE lingrove_test CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
CREATE USER 'lingrove'@'127.0.0.1' IDENTIFIED BY '<your-password>';
GRANT ALL PRIVILEGES ON lingrove.* TO 'lingrove'@'127.0.0.1';
GRANT ALL PRIVILEGES ON lingrove_test.* TO 'lingrove'@'127.0.0.1';
```

Set `DB_URL=mysql+asyncmy://lingrove:<password>@127.0.0.1:3306/lingrove?charset=utf8mb4` in `backend/.env`.

</details>

> **Never commit `backend/.env`.** It is gitignored, and a pre-commit hook plus CI job scan for accidental API keys.

## Evaluation

Lingrove ships with an offline benchmark harness (M4) covering all three fixtures and a rule-only baseline. Real-model baseline with **DeepSeek `deepseek-chat`**, 2026-12-02:

| Metric | Lingrove (agent) | Rule-only baseline |
| :--- | ---: | ---: |
| Precision | **100.0%** | 80.6% |
| Recall | **100.0%** | 85.6% |
| F1 | **1.000** | 0.891 |
| False-positive rate | **0.0%** | 85.0% |
| Build pass rate | **100.0%** | 0.0% |
| Placeholder fidelity | **100.0%** | — |
| pass@k (k=1) | **100.0%** | 0.0% |
| Tokens / cost | 63,368 / **$0.0105** | 0 |

The same run report is in [docs/real-model-baseline.md](docs/real-model-baseline.md), including the scenario matrix and the 14 engine defects found by testing against a real model.

Run the benchmark yourself:

```bash
cd backend
uv run pytest tests -q                 # 97 deterministic tests
uv run python scripts/eval_real_llm.py --k 1   # opt-in real-model eval
```

or open the **Eval** page in the web console and click **Run evaluation** (mock, free).

## CLI & MCP

```bash
cd backend
uv run lingrove --help                 # scan / rewrite / validate
uv run python -m app.mcp_server        # MCP stdio server for agent tooling
```

## Architecture

```text
backend/
  app/orchestrator/   ReAct loop, workflow stages, context manager
  app/tools/          tree-sitter scanners, AST rewriters, validators
  app/evals/          benchmark harness, metrics, dashboard data
  scripts/            LLM preflight, real-model eval, secret scanner
frontend/             React 18 + Ant Design console
fixtures/             demo-* and scenarios/ with ground truth
docs/                 architecture, baseline data, screenshots
```

A deeper design document — trade-offs, state machine, memory model, billing guards — is in [PROJECT_ARCHITECTURE.md](PROJECT_ARCHITECTURE.md).

## Safety & security

- **Approval before remote writes.** The pipeline suspends at a checkpoint; no branch is pushed without human confirmation.
- **Secrets stay local.** `backend/.env` is ignored; CI and a pre-commit hook scan all tracked files for API keys and private keys.
- **Tokens are transient.** Clone/push credentials are injected per operation and never persisted in `.git/config`.
- **Validation is independent of the model.** Syntax, keys, placeholders and residual source text are checked by deterministic code.

## Roadmap

- [x] React / Vue 3 / Spring Boot AST engine
- [x] Human-in-the-loop approval, memory and evaluation dashboard
- [x] Real DeepSeek end-to-end validation
- [ ] Real GitLab/GitHub account E2E coverage in CI
- [ ] Compiler-backed validation (`tsc` / `mvn`)
- [ ] LLM-as-judge semantic scoring
- [ ] Large-repository benchmarks and cost curves

## Contributing

Contributions are welcome. Start with [CONTRIBUTING.md](CONTRIBUTING.md), run `uv run pytest tests -q` and `uv run ruff check app tests scripts`, and keep secrets out of the repository.

## License

MIT © 2026 [kaitou-kid-1412](https://github.com/kaitou-kid-1412). See [LICENSE](LICENSE).
