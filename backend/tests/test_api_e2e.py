"""API-level end-to-end tests: real FastAPI routes, in-process worker, mock LLM.

The workflow tests drive `I18nWorkflow` directly. These go through the HTTP surface instead,
parametrised over the three demo fixtures, so route serialisation, status guards (409),
checkpoint resolution, the SSE replay protocol and the retry path are covered for every
framework the platform supports.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path

import httpx
import pytest
from starlette.datastructures import Headers

os.environ.setdefault("LLM_PROVIDER", "mock")

from app.core.config import reset_settings_cache  # noqa: E402
from app.core.llm import MockLLM, set_llm  # noqa: E402
from app.db.base import Base, get_engine, reset_engine  # noqa: E402
from app.main import app  # noqa: E402
from app.orchestrator.workflow import run_git  # noqa: E402
from app.tools.locale_writer import load_locale_table  # noqa: E402
from app.worker import run_task_now  # noqa: E402
from tests.dbutil import reset_tables  # noqa: E402

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
# fixture directory -> framework the planner must detect
CASES = {
    "demo-react-ts": ("react", "src/locales"),
    "demo-vue3": ("vue", "src/locales"),
    "demo-springboot": ("springboot", "src/main/resources/i18n"),
}
ACTIVE = {"PENDING", "CLONING", "PLANNING", "PROCESSING", "VERIFYING", "PUSHING"}


@pytest.fixture
async def db(tmp_path: Path):
    # TEST_DB_URL lets the same suite run against MySQL (CI / parity check); the default
    # stays SQLite so a plain `pytest` needs no database server.
    os.environ["DB_URL"] = os.environ.get("TEST_DB_URL") or f"sqlite+aiosqlite:///{tmp_path / 'api.db'}"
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


@pytest.fixture
async def client(db):
    # ASGITransport does not run the lifespan, so no background worker polls the queue:
    # tests drive execution explicitly with run_task_now().
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c


async def _create_task(client: httpx.AsyncClient, fixture: str) -> dict:
    r = await client.post(
        "/api/v1/projects",
        json={"name": fixture, "repo_url": str(FIXTURES / fixture), "repo_provider": "local"},
    )
    assert r.status_code == 201, r.text
    r = await client.post("/api/v1/tasks", json={"project_id": r.json()["id"], "target_langs": ["en-US"]})
    assert r.status_code == 201, r.text
    return r.json()


async def _run_until(client: httpx.AsyncClient, task_id: str) -> dict:
    await run_task_now(task_id)
    r = await client.get(f"/api/v1/tasks/{task_id}")
    assert r.status_code == 200
    task = r.json()
    assert task["status"] not in ACTIVE, f"task still active: {task}"
    return task


@pytest.mark.parametrize(("fixture", "framework", "locale_dir"), [(k, *v) for k, v in sorted(CASES.items())])
@pytest.mark.asyncio
async def test_full_api_flow_with_edited_approval(client, fixture, framework, locale_dir):
    # --- create + run to the HITL checkpoint
    task = await _create_task(client, fixture)
    task_id = task["id"]
    assert task["status"] == "PENDING" and task["target_branch"].startswith("feat/i18n-")

    task = await _run_until(client, task_id)
    assert task["status"] == "WAITING_APPROVAL", f"{task['error_code']}: {task['error_msg']}"
    assert task["total_candidates"] > 0 and task["total_files"] > 0

    r = await client.get("/api/v1/projects")
    assert r.json()[0]["framework"] == framework  # detection recorded on the project

    # --- checkpoint + diff preview
    r = await client.get(f"/api/v1/tasks/{task_id}/checkpoints/latest")
    assert r.status_code == 200
    cp = r.json()
    assert cp["approval_status"] == "pending" and cp["risk_level"] == "REMOTE_MUTATION"
    assert cp["validation_report"]["passed"] is True
    assert cp["pending_action"]["op"] == "git_push"
    assert "agent_state" not in cp  # internal workflow state is never serialised to the client
    assert len(cp["translations"]) > 0

    r = await client.get(f"/api/v1/checkpoints/{cp['id']}/diff")
    diff = r.json()["diff"]
    assert diff.startswith("--- a/") and "+++ b/" in diff
    for rel in cp["pending_action"]["files"]:
        assert f"+++ b/{rel}" in diff, f"diff lacks {rel}"

    # --- approve with one translation override and one ignored key
    rows = sorted(cp["translations"], key=lambda t: t["key"])
    override_key, ignored_key = rows[0]["key"], rows[-1]["key"]
    r = await client.post(
        f"/api/v1/checkpoints/{cp['id']}/resolve",
        json={
            "decision": "edit_and_approve",
            "lang": "en-US",
            "translations": {override_key: "OVERRIDDEN BY REVIEWER"},
            "ignore_keys": [ignored_key],
            "feedback": "api test",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "SUCCEEDED", r.json()

    # --- the checkpoint is consumed: a second decision is rejected
    r = await client.post(f"/api/v1/checkpoints/{cp['id']}/resolve", json={"decision": "approve"})
    assert r.status_code == 409 and "already approved" in r.json()["detail"]

    # --- effects on the workspace
    r = await client.get(f"/api/v1/tasks/{task_id}")
    task = r.json()
    ws = Path(f"{os.environ['DATA_DIR']}/workspaces/task_{task_id}")
    en = load_locale_table(ws, locale_dir, "en-US", framework)
    zh = load_locale_table(ws, locale_dir, "zh-CN", framework)
    assert en[override_key] == "OVERRIDDEN BY REVIEWER"  # reviewer edit is authoritative
    assert ignored_key not in en and ignored_key not in zh  # ignored key dropped everywhere
    assert set(en) == set(zh)

    log = run_git(ws, "log", "--oneline").splitlines()
    assert len(log) == 2 and "feat(i18n): internationalise" in log[0] and "baseline" in log[1]

    # --- trace + task aggregate
    r = await client.get(f"/api/v1/tasks/{task_id}/trace")
    trace = r.json()
    assert trace["trace_id"] == task["trace_id"]
    assert {"stage.clone", "stage.scan", "stage.classify", "stage.rewrite"} <= {
        s["name"] for s in trace["spans"]
    }


class _FakeRequest:
    """Minimal ASGI request for driving the SSE generator in-process."""

    def __init__(self, last_event_id: str | None = None) -> None:
        # starlette.Headers does the case-insensitive lookup the route relies on.
        self.headers = Headers({"last-event-id": last_event_id} if last_event_id else {})

    async def is_disconnected(self) -> bool:
        return False


async def _read_events(task_id: str, *, last_event_id: str | None, count: int, stop_at: str | None = None):
    """Consume the SSE route's generator for `count` events (or until `stop_at`), then close it."""
    from app.api.v1.routes import task_stream

    request = _FakeRequest(last_event_id)
    response = await task_stream(task_id, request)
    assert response.media_type == "text/event-stream"
    events, event, event_type = [], None, None
    it = response.body_iterator
    try:
        while len(events) < count:
            try:
                chunk = await asyncio.wait_for(anext(it), timeout=2)
            except (TimeoutError, StopAsyncIteration):
                # A live stream never ends on its own: stop once the replayed backlog is
                # exhausted (the route is waiting for keep-alive / the next event).
                break
            if chunk.startswith(":"):  # keep-alive comment
                continue
            for line in chunk.splitlines():
                if line.startswith("id:"):
                    event = int(line[3:])
                elif line.startswith("event:"):
                    event_type = line[7:]
                elif line.startswith("data:"):
                    events.append((event, event_type, line[6:]))
            if stop_at and events and events[-1][1] == stop_at:
                break
    finally:
        await it.aclose()
    return events


@pytest.mark.asyncio
async def test_sse_replays_from_last_event_id(client):
    task = await _create_task(client, "demo-react-ts")
    task = await _run_until(client, task["id"])
    assert task["status"] == "WAITING_APPROVAL"

    # A client that reconnects with Last-Event-ID must get exactly the events after it.
    seen = await _read_events(task["id"], last_event_id="3", count=6)
    ids = [e[0] for e in seen]
    assert ids == sorted(ids) and ids[0] == 4 and len(set(ids)) == len(ids)
    assert all(t for _, t, _ in seen)

    # Without the header the full history is replayed from the very first event.
    full = await _read_events(task["id"], last_event_id=None, count=500)
    ids = [e[0] for e in full]
    assert ids and ids == sorted(ids) == list(dict.fromkeys(ids))  # strictly increasing, no dupes
    # Replay starts at this task's FIRST event. Its id is a global autoincrement, so it is
    # not necessarily 1 (the same assertion must hold on a shared MySQL schema).
    assert ids[0] == min(ids)
    types = [t for _, t, _ in full]
    assert types[0] == "stage_changed"  # the run opens by entering the CLONE stage
    for required in ("scan_completed", "classify_completed", "validation_report", "approval_required"):
        assert required in types, f"missing {required} in {types}"
    assert (
        types.index("scan_completed") < types.index("classify_completed") < types.index("approval_required")
    )  # stage ordering is preserved in the log
    # every payload is JSON that the frontend can parse
    assert all(json.loads(d) is not None for _, _, d in full)

    # the subscription is released when the client goes away
    from app.infra.event_bus import get_event_bus

    assert not getattr(get_event_bus(), "_queues", {}).get(task["id"])


@pytest.mark.asyncio
async def test_reject_then_retry_reruns_cleanly(client):
    task = await _create_task(client, "demo-react-ts")
    task_id = task["id"]

    # --- reject with feedback
    task = await _run_until(client, task_id)
    assert task["status"] == "WAITING_APPROVAL"
    cp = (await client.get(f"/api/v1/tasks/{task_id}/checkpoints/latest")).json()
    r = await client.post(
        f"/api/v1/checkpoints/{cp['id']}/resolve",
        json={"decision": "reject", "feedback": "术语需要重新确认"},
    )
    assert r.status_code == 200
    assert r.json()["status"] == "FAILED"
    assert r.json()["error_code"] == "HUMAN_REJECTED"
    assert r.json()["error_msg"] == "术语需要重新确认"

    # nothing was pushed: the workspace only holds the pristine baseline
    ws = Path(f"{os.environ['DATA_DIR']}/workspaces/task_{task_id}")
    assert run_git(ws, "log", "--oneline").count("\n") == 0

    # --- retry is refused while a task is not failed/cancelled
    r = await client.post("/api/v1/tasks/{task_id}/retry".format(task_id=task_id))
    assert r.status_code == 200 and r.json()["status"] == "PENDING"

    # --- second run must not collide with the first run's batch rows
    task = await _run_until(client, task_id)
    assert task["status"] == "WAITING_APPROVAL", f"{task['error_code']}: {task['error_msg']}"
    cps = (await client.get(f"/api/v1/tasks/{task_id}/checkpoints/latest")).json()
    assert cps["approval_status"] == "pending"  # a fresh checkpoint for the fresh run

    # --- guard rails on terminal / unknown resources
    assert (await client.post("/api/v1/tasks/{task_id}/retry".format(task_id=task_id))).status_code == 409
    assert (await client.post("/api/v1/tasks/nope/retry")).status_code == 404
    assert (await client.get("/api/v1/tasks/nope")).status_code == 404
    bad = await client.post(
        "/api/v1/checkpoints/{cp}/resolve".format(cp=cps["id"]), json={"decision": "yolo"}
    )
    assert bad.status_code == 422  # decision enum is enforced by the schema
    missing = await client.post("/api/v1/projects", json={"name": "x", "repo_url": "/definitely/not/here"})
    assert missing.status_code == 400


@pytest.mark.asyncio
async def test_artifact_paging(client):
    task = await _create_task(client, "demo-react-ts")
    task_id = task["id"]
    await _run_until(client, task_id)

    events = await _read_events(task_id, last_event_id=None, count=500, stop_at=None)
    scan = next(e for e in events if e[1] == "scan_completed")
    artifact_id = json.loads(scan[2])["artifact_id"]

    r = await client.get(f"/api/v1/tasks/{task_id}/artifacts/{artifact_id}", params={"limit": 5})
    page = r.json()
    assert page["total_lines"] > 5 and page["has_more"] is True and len(page["lines"]) == 5
    r2 = await client.get(
        f"/api/v1/tasks/{task_id}/artifacts/{artifact_id}", params={"offset": 5, "limit": 5}
    )
    assert r2.json()["offset"] == 5 and r2.json()["lines"] != page["lines"]
    assert (await client.get(f"/api/v1/tasks/{task_id}/artifacts/doesnotexist")).status_code == 404
    # a path outside the task's artifact dir must be rejected rather than read
    assert (await client.get(f"/api/v1/tasks/{task_id}/artifacts/..%2F..%2Fetc")).status_code in (404, 400)


@pytest.mark.asyncio
async def test_health(client):
    r = await client.get("/health")
    assert r.status_code == 200 and r.json()["llm"] == "mock"


@pytest.mark.asyncio
async def test_push_reaches_a_real_remote(client, tmp_path):
    """Approving a task must actually push the migration branch to the project's origin.

    The source project is turned into a git repo with a local bare remote, so the whole path
    runs for real: inherit remote -> commit -> push -> branch exists on the remote.
    """
    from app.orchestrator.workflow import run_git

    bare = tmp_path / "remote.git"
    run_git(tmp_path, "init", "--bare", "-q", str(bare))

    src = tmp_path / "project"
    shutil.copytree(FIXTURES / "demo-react-ts", src, ignore=shutil.ignore_patterns("node_modules", ".git"))
    run_git(src, "init", "-q")
    run_git(src, "add", "-A")
    run_git(src, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init")
    run_git(src, "remote", "add", "origin", str(bare))
    run_git(src, "push", "-q", "origin", "HEAD:refs/heads/main")

    r = await client.post("/api/v1/projects", json={"name": "remote", "repo_url": str(src)})
    project = r.json()
    r = await client.post("/api/v1/tasks", json={"project_id": project["id"], "target_langs": ["en-US"]})
    task_id = r.json()["id"]

    task = await _run_until(client, task_id)
    assert task["status"] == "WAITING_APPROVAL", f"{task['error_code']}: {task['error_msg']}"
    branch = task["target_branch"]
    cp = (await client.get(f"/api/v1/tasks/{task_id}/checkpoints/latest")).json()
    assert (
        await client.post(f"/api/v1/checkpoints/{cp['id']}/resolve", json={"decision": "approve"})
    ).status_code == 200
    task = (await client.get(f"/api/v1/tasks/{task_id}")).json()
    assert task["status"] == "SUCCEEDED"

    # the branch exists on the remote and carries exactly the i18n commit on top of main
    branches = run_git(bare, "branch", "--list")
    assert branch in branches
    log = run_git(bare, "log", "--oneline", branch).splitlines()
    # Two commits on the branch: the pristine baseline + the i18n change set.
    assert len(log) == 2, log
    assert "feat(i18n): internationalise" in log[0]
    assert "baseline snapshot before i18n migration" in log[1]
    changed = run_git(bare, "show", "--name-only", "--format=", branch)
    assert "src/locales/en-US.json" in changed and "src/components/LoginForm.tsx" in changed
    # the original branch is untouched
    assert run_git(bare, "log", "--oneline", "main").count("\n") == 0

    # pushed tasks report the push in the final event
    types = [t for _, t, _ in await _read_events(task_id, last_event_id=None, count=500)]
    assert "task_finished" in types


@pytest.mark.asyncio
async def test_local_only_mode_reports_no_push(client):
    """Without an origin the task still succeeds and says so instead of claiming a push."""
    task = await _create_task(client, "demo-react-ts")
    task = await _run_until(client, task["id"])
    cp = (await client.get(f"/api/v1/tasks/{task['id']}/checkpoints/latest")).json()
    await client.post(f"/api/v1/checkpoints/{cp['id']}/resolve", json={"decision": "approve"})
    done = (await client.get(f"/api/v1/tasks/{task['id']}")).json()
    assert done["status"] == "SUCCEEDED" and done["mr_url"] == ""


@pytest.mark.asyncio
async def test_batch_resume_replays_finished_batches(client):
    """A retried task must replay already-classified batches instead of re-calling the model.

    The mock LLM is deterministic, so the observable contract is the event: the second run
    reports `batch_resumed` and the decisions are byte-identical to the first run.
    """
    task = await _create_task(client, "demo-react-ts")
    task_id = task["id"]
    task = await _run_until(client, task_id)
    assert task["status"] == "WAITING_APPROVAL"
    cp = (await client.get(f"/api/v1/tasks/{task_id}/checkpoints/latest")).json()
    first = sorted(t["key"] for t in cp["translations"])
    await client.post(
        f"/api/v1/checkpoints/{cp['id']}/resolve", json={"decision": "reject", "feedback": "redo"}
    )

    # retry: the classify batches from run 1 are still 'done', so they are replayed
    await client.post(f"/api/v1/tasks/{task_id}/retry")
    task = await _run_until(client, task_id)
    assert task["status"] == "WAITING_APPROVAL", f"{task['error_code']}: {task['error_msg']}"
    types = [t for _, t, _ in await _read_events(task_id, last_event_id=None, count=1000)]
    assert "batch_resumed" in types
    cp2 = (await client.get(f"/api/v1/tasks/{task_id}/checkpoints/latest")).json()
    assert sorted(t["key"] for t in cp2["translations"]) == first
    assert (await client.get(f"/api/v1/tasks/{task_id}/checkpoints/latest")).json()[
        "approval_status"
    ] == "pending"


@pytest.mark.asyncio
async def test_changed_file_paths_are_not_truncated(client):
    """Porcelain parsing must keep paths intact for every status shape.

    `M  src/...` (staged modify) has two status chars plus the separator space; slicing at a
    fixed offset dropped the leading `s` and produced `rc/...` in the checkpoint payload.
    """
    task = await _create_task(client, "demo-springboot")
    task = await _run_until(client, task["id"])
    assert task["status"] == "WAITING_APPROVAL"
    cp = (await client.get(f"/api/v1/tasks/{task['id']}/checkpoints/latest")).json()
    files = cp["pending_action"]["files"]
    assert files and all(f.startswith("src/") for f in files), files
    assert "src/main/java/com/example/demo/controller/UserController.java" in files
    assert "src/main/resources/i18n/messages_en_US.properties" in files

    await client.post(f"/api/v1/checkpoints/{cp['id']}/resolve", json={"decision": "approve"})
    events = await _read_events(task["id"], last_event_id=None, count=500)
    finished = next(e for e in events if e[1] == "task_finished")
    payload = json.loads(finished[2])
    assert all(f.startswith("src/") for f in payload["files"]), payload["files"]
    assert payload["pushed"] is False  # no origin in this fixture
