"""End-to-end tests for the Vue 3 SFC pipeline (scanner / rewriter / validator / workflow).

Runs against a temporary copy of fixtures/demo-vue3 with the mock LLM and checks:
  1. the workflow reaches the HITL checkpoint with a passing validation report
  2. the rewritten SFCs use the right translation function per scope ($t / t / this.$t)
     and `useI18n` is injected exactly once, only where needed
  3. negative samples (logs, comments, module-level strings) are untouched
  4. classification accuracy against the golden ground truth (precision = recall = 1.0)
  5. approval with an ignored key restores the original text and commits cleanly
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

os.environ.setdefault("LLM_PROVIDER", "mock")

from app.core.config import reset_settings_cache  # noqa: E402
from app.core.llm import MockLLM, set_llm  # noqa: E402
from app.db.base import Base, get_engine, get_session_factory, reset_engine  # noqa: E402
from app.db.models import I18nTask, Project, TaskCheckpoint  # noqa: E402
from app.orchestrator.workflow import I18nWorkflow, run_git  # noqa: E402
from app.tools.locale_writer import load_locale_file  # noqa: E402
from app.tools.scanners import get_scanner  # noqa: E402
from app.worker import run_task_now  # noqa: E402
from tests.dbutil import reset_tables  # noqa: E402

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "demo-vue3"
# Keys are hashes of the copy, so assertions match on structure rather than literal values.
K = r"[0-9a-f]{8}"
U = r"views-userlist\." + K


@pytest.fixture
async def db(tmp_path: Path):
    db_file = tmp_path / "test.db"
    os.environ["DB_URL"] = os.environ.get("TEST_DB_URL") or f"sqlite+aiosqlite:///{db_file}"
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


def _copy_fixture() -> Path:
    repo = Path(tempfile.mkdtemp()) / "repo"
    shutil.copytree(FIXTURE, repo, ignore=shutil.ignore_patterns("node_modules", ".git"))
    return repo


async def _load_task(session, task_id: str) -> I18nTask:
    """Load the task with its project pre-loaded (async SQLAlchemy forbids lazy loads)."""
    stmt = select(I18nTask).options(selectinload(I18nTask.project)).where(I18nTask.id == task_id)
    return (await session.execute(stmt)).scalar_one()


async def _run_to_approval() -> tuple[str, Path]:
    repo = _copy_fixture()
    async with get_session_factory()() as session:
        project = Project(name="vue-demo", repo_url=str(repo), repo_provider="local", framework="auto")
        session.add(project)
        await session.flush()
        task = I18nTask(project_id=project.id, target_branch="feat/i18n-vue", target_langs=["en-US"])
        session.add(task)
        await session.commit()
        task_id = task.id
    await run_task_now(task_id)
    async with get_session_factory()() as session:
        t = await _load_task(session, task_id)
        assert t.status == "WAITING_APPROVAL", f"{t.status}: {t.error_code} {t.error_msg}"
        assert t.project.framework == "vue"
    return task_id, repo


def _read(ws: Path, rel: str) -> str:
    return (ws / rel).read_text(encoding="utf-8")


def _has(pattern: str, text: str) -> bool:
    return re.search(pattern, text) is not None


@pytest.mark.asyncio
async def test_vue_workflow_reaches_approval_with_clean_rewrite(db):
    task_id, _ = await _run_to_approval()
    async with get_session_factory()() as session:
        t = await _load_task(session, task_id)
        cp = (await session.execute(select(TaskCheckpoint))).scalar_one()
        assert cp.validation_report["passed"] is True
        assert cp.pending_action["op"] == "git_push"
        plan = cp.agent_state["plan"]
        assert plan["framework"] == "vue" and plan["i18n_library"] == "vue-i18n"

        ws = Path(t.workspace_path)
        app = _read(ws, "src/App.vue")
        users = _read(ws, "src/views/UserList.vue")
        login = _read(ws, "src/components/LoginForm.vue")
        badge = _read(ws, "src/components/StatusBadge.vue")
        price = _read(ws, "src/components/PriceTag.vue")

        # --- template: text, static attr (keeps quotes), bound attr, mustache
        assert _has(r"\{\{ \$t\('" + U + r"'\) \}\}", users)  # <el-button>编辑</el-button>
        assert _has(r':placeholder="\$t\(\'' + U + r"'\)\"", users)
        assert _has(r':label="\$t\(\'' + U + r"'\)\" width=\"140\"", users)
        assert _has(r":label=\"isCreating \? \$t\(\'" + U + r"'\) : \$t\(\'" + U + r"'\)\"", users)
        assert _has(r':label="\$t\(\'' + U + r"'\)\" width=\"100\"", users)
        assert _has(r'\{\{ status === "ok" \? \$t\(\'' + U + r"'\) : \$t\(\'" + U + r"'\) \}\}", users)
        assert _has(r"\{\{ \$t\(\'" + U + r"', \{ filtered_length: filtered\.length \}\) \}\}", users)
        assert _has(r':description="\$t\(\'' + U + r"'\)\" />", users)
        assert 'placeholder="请输入用户名"' not in users

        # --- script setup: t() + useI18n injected once; template-literal args map to the source expr
        assert users.count('import { useI18n } from "vue-i18n";') == 1
        assert "const { t } = useI18n();" in users
        assert _has(r"ElMessage\.info\(t\(\'" + U + r"', \{ row_name: row\.name \}\)\)", users)
        # confirm(title, "警告", opts): resolve the two keys from the checkpoint's translation table
        k_title = next(t["key"] for t in cp.translations if t["source"] == "确定删除 {{row_name}} 吗？")
        k_warn = next(t["key"] for t in cp.translations if t["source"] == "警告")
        expected = (
            f"ElMessageBox.confirm(t('{k_title}', {{ row_name: row.name }}), "
            f"t('{k_warn}'), {{ type: \"warning\" }})"
        )
        assert expected in users
        assert login.count("useI18n") == 2  # one import + one hook call, nothing duplicated

        # --- a file that already imports useI18n must not receive a second one
        assert app.count('import { useI18n } from "vue-i18n";') == 1
        assert _has(r"\{\{ dark \? \$t\('common\." + K + r"'\) : \$t\('common\." + K + r"'\) \}\}", app)

        # --- Options API component -> this.$t, no hook injected
        assert _has(r"this\.\$t\('components-statusbadge\." + K + r"'\)", badge)
        assert "useI18n" not in badge

        # --- module-level string in a normal <script> block uses the global instance
        assert _has(r'"CNY" \? i18n\.global\.t\(\'components-pricetag\.' + K + r"'\) : code", price)
        assert price.count("useI18n") == 2  # only the setup block got the hook

        # --- negative samples untouched
        assert "<!-- 负样本：组件注释 -->" in users
        assert 'console.log("removed user", row.id); // 负样本：开发者日志' in users
        assert 'console.error("登录失败", res.status);' in login
        assert "// 负样本：错误日志" in login

        # --- locale packs: pre-existing flat keys kept, new keys added, same set in both languages
        zh = load_locale_file(ws / "src/locales/zh-CN.json")
        en = load_locale_file(ws / "src/locales/en-US.json")
        assert zh["common.app.title"] == "后台管理系统" and en["common.app.title"] == "Admin Console"
        assert set(zh) == set(en)
        assert "共 {{filtered_length}} 条记录" in zh.values()  # original spacing kept
        assert "正在编辑 {{row_name}}" in zh.values()
        assert list(zh) == sorted(zh)


@pytest.mark.asyncio
async def test_vue_classification_matches_ground_truth(db):
    """Every `expect` site is approved and rewritten; every `reject` site is left verbatim."""
    task_id, _ = await _run_to_approval()
    gt = json.loads((FIXTURE / "ground_truth.json").read_text(encoding="utf-8"))
    async with get_session_factory()() as session:
        t = await _load_task(session, task_id)
        cp = (await session.execute(select(TaskCheckpoint))).scalar_one()
        ws = Path(t.workspace_path)
        approved = {d["candidate_id"] for d in cp.agent_state["decisions"]}
        # candidate ids are stable hashes over file+offset+text, so re-scan the pristine source
        by_file: dict[str, list] = {}
        for c in get_scanner("vue").scan_repo(Path(t.project.repo_url)):
            by_file.setdefault(c.file, []).append(c)

    missed, wrong = [], []
    for e in gt["expect"]:
        hits = [c for c in by_file.get(e["file"], []) if e["text"] in c.text or e["text"] == c.template]
        if not hits or not any(c.id in approved for c in hits):
            missed.append(e)
    for e in gt["reject"]:
        hits = [c for c in by_file.get(e["file"], []) if e["text"] in c.text]
        if any(c.id in approved for c in hits):
            wrong.append(e)
    assert not missed, f"expected sites not internationalised: {missed}"
    assert not wrong, f"rejected sites were internationalised: {wrong}"

    # rewritten code no longer contains any expected site as a whole candidate node
    # (exact match: a substring check would flag 登录 inside the untouched console.error("登录失败"))
    for e in gt["expect"]:
        remaining = [c.text for c in get_scanner("vue").scan_file(ws / e["file"], e["file"])]
        assert e["text"] not in remaining, f"residual: {e}"
    for e in gt["reject"]:
        assert e["text"] in _read(ws, e["file"]), f"negative sample was modified: {e}"


@pytest.mark.asyncio
async def test_vue_ignore_key_restores_source_and_commits(db):
    task_id, _ = await _run_to_approval()
    async with get_session_factory()() as session:
        cp = (await session.execute(select(TaskCheckpoint))).scalar_one()
        key = next(t["key"] for t in cp.translations if t["source"] == "编辑")
        cp.approval_status = "approved"
        cp.human_edits = {"translations": {}, "lang": "en-US", "ignore_keys": [key]}
        await session.commit()
    async with get_session_factory()() as session:
        cp = (await session.execute(select(TaskCheckpoint))).scalar_one()
        t = await _load_task(session, task_id)
        result = await I18nWorkflow(session, t, MockLLM(), project=t.project).resume_after_approval(cp)
        assert result.status == "SUCCEEDED", f"{t.status}: {t.error_code} {t.error_msg}"
        ws = Path(t.workspace_path)
        users = _read(ws, "src/views/UserList.vue")
        assert '<el-button link type="primary" @click="edit(row)">编辑</el-button>' in users
        assert _has(r'<el-button link type="danger" @click="remove\(row\)">\{\{ \$t\(', users)  # sibling
        assert key not in load_locale_file(ws / "src/locales/en-US.json")
        assert key not in load_locale_file(ws / "src/locales/zh-CN.json")
        log = run_git(ws, "log", "--oneline").splitlines()
        assert len(log) == 2 and "feat(i18n)" in log[0]
        stat = run_git(ws, "show", "--stat", "--format=", "HEAD")
        for f in ("UserList.vue", "LoginForm.vue", "StatusBadge.vue", "locales/en-US.json"):
            assert f in stat, stat


@pytest.mark.asyncio
async def test_vue_plain_modules_get_rewritten_with_the_i18n_instance(db):
    """`.ts` modules are part of the migration: user copy there becomes `i18n.global.t(...)`.

    Modules have no component instance, so `$t` / `this.$t` are unavailable. The only
    deterministic option is the global instance, which means the module must import the app's
    i18n object — the planner discovers where `createI18n` is exported.
    """
    task_id, _ = await _run_to_approval()
    async with get_session_factory()() as session:
        t = await _load_task(session, task_id)
        cp = (await session.execute(select(TaskCheckpoint))).scalar_one()
        assert cp.validation_report["passed"] is True, cp.validation_report
        plan = cp.agent_state["plan"]
        assert plan["i18n_instance_import"] == 'import { i18n } from "@/i18n";'

        ws = Path(t.workspace_path)
        notify = _read(ws, "src/utils/notify.ts")
        store = _read(ws, "src/stores/user.ts")

        # the instance is imported exactly once, right after the existing imports
        assert notify.count('import { i18n } from "@/i18n";') == 1
        assert store.count('import { i18n } from "@/i18n";') == 1
        assert notify.splitlines()[0] == 'import { i18n } from "@/i18n";'

        # user copy -> global t, with interpolation carried over as a named arg
        assert "return i18n.global.t('k" in notify or "i18n.global.t('" in notify
        assert re.search(r"i18n\.global\.t\('[^']+', \{ name: name \}\)", notify), notify
        assert re.search(r"i18n\.global\.t\('[^']+', \{ user_name: user\.name \}\)", store), store

        # negative samples untouched
        assert "console.info(`第 ${attempt} 次重试`);" in notify
        assert 'export const DEFAULT_ROUTE = "/users";' in store
        test_file = _read(ws, "src/__tests__/notify.spec.ts")
        assert 'toBe("已删除，可在回收站恢复")' in test_file

        # module keys landed in both locale packs
        zh = json.loads((ws / "src/locales/zh-CN.json").read_text(encoding="utf-8"))
        en = json.loads((ws / "src/locales/en-US.json").read_text(encoding="utf-8"))
        assert "管理员" in zh.values() and "已删除，可在回收站恢复" in zh.values()
        assert set(zh) == set(en)
