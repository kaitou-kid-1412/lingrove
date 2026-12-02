# Contributing to Lingrove

Thanks for taking the time to contribute. Lingrove is a small project with a strong bias toward **deterministic, testable changes** — please keep that spirit in PRs.

## Development setup

```bash
git clone git@github.com:kaitou-kid-1412/lingrove.git
cd lingrove/backend
cp .env.example .env        # SQLite + mock LLM by default
uv sync

cd ../frontend
pnpm install
```

Run the backend and console in two terminals:

```bash
cd backend && uv run uvicorn app.main:app --reload --port 8000
cd frontend && pnpm dev
```

## Before you open a PR

```bash
cd backend
uv run ruff check app tests scripts
uv run pytest tests -q                  # 97 tests, SQLite
```

```bash
cd frontend
pnpm build
```

If your change touches MySQL-specific behaviour, also run:

```bash
TEST_DB_URL="mysql+asyncmy://lingrove:<password>@127.0.0.1:3306/lingrove_test?charset=utf8mb4" \
  uv run pytest tests -q
```

## What makes a good change

- **Deterministic engine changes need tests.** Add a regression test to `backend/tests/` that would fail before the fix.
- **No model-generated source edits.** Classification/translation may use an LLM; code edits stay in `app/tools/rewriters/`.
- **Keep the approval gate intact.** Anything that touches push/MR behaviour must preserve the human checkpoint.
- **No secrets.** `.env` is gitignored; the CI secret scanner is there for a reason.

## Pull request checklist

- [ ] Tests pass locally (SQLite and, if relevant, MySQL)
- [ ] `ruff check` is clean
- [ ] Frontend builds
- [ ] Docs/README updated for user-visible changes
- [ ] No credentials, generated workspaces or `data/` files in the diff

## Architecture pointers

- Pipeline stages: `backend/app/orchestrator/workflow.py`
- ReAct loop and tools: `backend/app/orchestrator/react_loop.py`, `backend/app/tools/`
- Evaluation harness: `backend/app/evals/`
- API/SSE routes: `backend/app/api/v1/routes.py`
- Console: `frontend/src/`

Design decisions and trade-offs are documented in [PROJECT_ARCHITECTURE.md](PROJECT_ARCHITECTURE.md).
