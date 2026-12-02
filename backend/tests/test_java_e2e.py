"""End-to-end tests for the Spring Boot pipeline (scanner / rewriter / validator / workflow).

Runs against a temporary copy of fixtures/demo-springboot with the mock LLM and checks:
  1. the workflow detects `springboot`, the I18nUtils import and the MessageSource locale dir
  2. business strings become `I18nUtils.getMessage(...)`, `String.format` becomes a call with args
  3. Bean Validation messages become `message = "{key}"` and land in ValidationMessages*.properties
  4. switch-case labels, logs, comments, tests and API docs are untouched
  5. the helper import is injected once per file and never into a same-package file
  6. classification accuracy against the golden ground truth (precision = recall = 1.0)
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
from app.tools.locale_writer import load_locale_table  # noqa: E402
from app.tools.scanners import get_scanner  # noqa: E402
from app.worker import run_task_now  # noqa: E402
from tests.dbutil import reset_tables  # noqa: E402

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "demo-springboot"
JAVA = "src/main/java/com/example/demo"
I18N_DIR = "src/main/resources/i18n"
K = r"[0-9a-f]{8}"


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


async def _load_task(session, task_id: str) -> I18nTask:
    stmt = select(I18nTask).options(selectinload(I18nTask.project)).where(I18nTask.id == task_id)
    return (await session.execute(stmt)).scalar_one()


async def _run_to_approval() -> tuple[str, Path]:
    repo = Path(tempfile.mkdtemp()) / "repo"
    shutil.copytree(FIXTURE, repo, ignore=shutil.ignore_patterns("node_modules", ".git", "target"))
    async with get_session_factory()() as session:
        project = Project(name="boot", repo_url=str(repo), repo_provider="local", framework="auto")
        session.add(project)
        await session.flush()
        task = I18nTask(project_id=project.id, target_branch="feat/i18n-boot", target_langs=["en-US"])
        session.add(task)
        await session.commit()
        task_id = task.id
    await run_task_now(task_id)
    async with get_session_factory()() as session:
        t = await _load_task(session, task_id)
        assert t.status == "WAITING_APPROVAL", f"{t.status}: {t.error_code} {t.error_msg}"
        assert t.project.framework == "springboot"
    return task_id, repo


def _read(ws: Path, rel: str) -> str:
    return (ws / rel).read_text(encoding="utf-8")


def _has(pattern: str, text: str) -> bool:
    return re.search(pattern, text) is not None


@pytest.mark.asyncio
async def test_spring_workflow_reaches_approval_with_clean_rewrite(db):
    task_id, _ = await _run_to_approval()
    async with get_session_factory()() as session:
        t = await _load_task(session, task_id)
        cp = (await session.execute(select(TaskCheckpoint))).scalar_one()
        assert cp.validation_report["passed"] is True
        plan = cp.agent_state["plan"]
        assert plan["framework"] == "springboot"
        assert plan["locale_dir"] == I18N_DIR
        assert plan["i18n_import"] == "import com.example.demo.common.I18nUtils;"

        ws = Path(t.workspace_path)
        controller = _read(ws, f"{JAVA}/controller/UserController.java")
        handler = _read(ws, f"{JAVA}/controller/GlobalExceptionHandler.java")
        service = _read(ws, f"{JAVA}/service/UserService.java")
        result = _read(ws, f"{JAVA}/common/Result.java")
        dto = _read(ws, f"{JAVA}/dto/UserRequest.java")

        # --- business strings -> I18nUtils.getMessage("key")
        assert _has(
            r'Result\.fail\(I18nUtils\.getMessage\("controller-usercontroller\.' + K + r'"\)\)', controller
        )
        assert _has(r"Result\.fail\(409, I18nUtils\.getMessage\(", controller)
        assert _has(
            r'new IllegalStateException\(I18nUtils\.getMessage\("controller-usercontroller\.' + K + r'"\)\)',
            controller,
        )
        assert _has(
            r'I18nUtils\.getMessage\("controller-usercontroller\.' + K + r'", total\)', controller
        )  # format
        assert _has(r"Result\.fail\(500, I18nUtils\.getMessage\(", handler)
        assert _has(r'I18nUtils\.getMessage\("[^"]+' + K + r'"\) \+ detail\)', handler)  # concatenation
        assert _has(r"WELCOME = I18nUtils\.getMessage\(", service)
        assert _has(
            r'I18nUtils\.getMessage\("[^"]+' + K + r'", name\.trim\(\)\)', service
        )  # format w/ expression arg
        assert 'r.message = I18nUtils.getMessage("' in result

        # --- Bean Validation: constant `{key}` references, never a method call
        assert _has(r'@NotBlank\(message = "\{dto-userrequest\.' + K + r'\}"\)', dto)
        assert _has(r'@Size\(min = 6, max = 32, message = "\{dto-userrequest\.' + K + r'\}"\)', dto)
        assert "I18nUtils" not in dto

        # --- helper import injected once per file; not into the same-package file
        for rel, text in (("controller", controller), ("handler", handler), ("service", service)):
            assert text.count("import com.example.demo.common.I18nUtils;") == 1, rel
        assert "import" not in result.split("public final class")[0].split("package")[1].replace(
            "import java.util.List;", ""
        )  # Result.java only keeps its own import

        # --- negative samples untouched
        assert 'log.info("查询用户列表");  // 负样本：开发者日志' in controller
        assert 'log.warn("请求体解析失败", ex);' in handler
        assert 'log.error("系统异常", ex);' in handler
        assert 'case "启用":' in service and 'case "禁用":' in service  # switch labels stay constants
        assert "/** 冗余提示文案（静态常量，类初始化时求值）。 */" in service
        test_file = _read(ws, "src/test/java/com/example/demo/UserServiceTest.java")
        assert 'assertEquals("正常", service.statusLabel("启用"));' in test_file

        # --- locale packs: messages + ValidationMessages, existing keys/comments preserved
        zh = load_locale_table(ws, I18N_DIR, "zh-CN", "springboot")
        en = load_locale_table(ws, I18N_DIR, "en-US", "springboot")
        assert zh["common.app.title"] == "用户中心" and en["common.app.title"] == "User Center"
        assert "共 {{0}} 名用户" in zh.values()  # positional placeholder round-trips
        assert "你好，{{0}}！" in zh.values()
        assert set(zh) == set(en)
        zh_props = _read(ws, f"{I18N_DIR}/messages_zh_CN.properties")
        assert zh_props.startswith("# 旋试题：预置文案，合并时不得被覆盖")  # comments survive
        assert "共 {0} 名用户" in zh_props  # written in MessageFormat notation
        val_zh = _read(ws, f"{I18N_DIR}/ValidationMessages_zh_CN.properties")
        assert "用户名不能为空" in val_zh and "成功" not in val_zh  # validation keys are separate
        assert 'message = "{dto-userrequest.' not in val_zh  # values, not code


@pytest.mark.asyncio
async def test_spring_classification_matches_ground_truth(db):
    task_id, _ = await _run_to_approval()
    gt = json.loads((FIXTURE / "ground_truth.json").read_text(encoding="utf-8"))
    async with get_session_factory()() as session:
        t = await _load_task(session, task_id)
        cp = (await session.execute(select(TaskCheckpoint))).scalar_one()
        ws = Path(t.workspace_path)
        approved = {d["candidate_id"] for d in cp.agent_state["decisions"]}
        by_file: dict[str, list] = {}
        for c in get_scanner("springboot").scan_repo(Path(t.project.repo_url)):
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

    for e in gt["expect"]:
        remaining = [c.text for c in get_scanner("springboot").scan_file(ws / e["file"], e["file"])]
        assert e["text"] not in remaining, f"residual: {e}"
    for e in gt["reject"]:
        assert e["text"] in _read(ws, e["file"]), f"negative sample was modified: {e}"


@pytest.mark.asyncio
async def test_spring_ignore_validation_key_restores_annotation_and_commits(db):
    task_id, _ = await _run_to_approval()
    async with get_session_factory()() as session:
        cp = (await session.execute(select(TaskCheckpoint))).scalar_one()
        key = next(t["key"] for t in cp.translations if t["source"] == "邮箱格式不正确")
        cp.approval_status = "approved"
        cp.human_edits = {"translations": {}, "lang": "en-US", "ignore_keys": [key]}
        await session.commit()
    async with get_session_factory()() as session:
        cp = (await session.execute(select(TaskCheckpoint))).scalar_one()
        t = await _load_task(session, task_id)
        result = await I18nWorkflow(session, t, MockLLM(), project=t.project).resume_after_approval(cp)
        assert result.status == "SUCCEEDED", f"{t.status}: {t.error_code} {t.error_msg}"
        ws = Path(t.workspace_path)
        dto = _read(ws, f"{JAVA}/dto/UserRequest.java")
        assert '@Email(message = "邮箱格式不正确")' in dto  # annotation restored verbatim
        assert _has(r'@NotBlank\(message = "\{dto-userrequest\.' + K + r'\}"\)', dto)  # siblings untouched
        assert key not in load_locale_table(ws, I18N_DIR, "en-US", "springboot")
        assert key not in load_locale_table(ws, I18N_DIR, "zh-CN", "springboot")
        log = run_git(ws, "log", "--oneline").splitlines()
        assert len(log) == 2 and "feat(i18n)" in log[0]
        stat = run_git(ws, "show", "--stat", "--format=", "HEAD")
        for f in ("UserController.java", "UserRequest.java", "ValidationMessages_en_US.properties"):
            assert f in stat, stat
