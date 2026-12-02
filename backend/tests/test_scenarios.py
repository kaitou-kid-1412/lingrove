"""Common development i18n scenarios for React / Vue / Spring Boot.

Small scenario fixtures (fixtures/scenarios/*) covering the copy sites developers actually hit
in day-to-day work: text nodes, attributes, ternaries, interpolated sentences, template
literals, module-level constants, class components, Options API, Bean Validation annotations,
String.format, etc. Plus the negative samples that must never be touched (logs, comments,
tests, class names, ids).

Two layers of coverage:
  * scanner/rewriter unit checks per scenario (fast, deterministic, no DB);
  * a full mock-LLM workflow run per framework (integration: scan -> classify -> rewrite ->
    locale -> verify) with validation asserted and negatives preserved.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest
import tree_sitter_java
import tree_sitter_typescript
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from tree_sitter import Language, Parser

os.environ.setdefault("LLM_PROVIDER", "mock")

from app.core.config import reset_settings_cache  # noqa: E402
from app.core.llm import MockLLM, set_llm  # noqa: E402
from app.db.base import Base, get_engine, get_session_factory, reset_engine  # noqa: E402
from app.db.models import I18nTask, Project, TaskCheckpoint  # noqa: E402
from app.orchestrator.planning import detect_react_i18n_import, detect_vue_i18n_import  # noqa: E402
from app.tools.rewriters import RewriteDecision, get_rewriter  # noqa: E402
from app.tools.scanners import get_scanner  # noqa: E402
from app.worker import run_task_now  # noqa: E402
from tests.dbutil import reset_tables  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = ROOT / "fixtures" / "scenarios"


def _copy(name: str) -> Path:
    repo = Path(tempfile.mkdtemp()) / "repo"
    shutil.copytree(SCENARIOS / name, repo, ignore=shutil.ignore_patterns("node_modules", ".git"))
    return repo


def _scan(repo: Path, framework: str):
    return get_scanner(framework).scan_repo(repo)


def _has(candidates, text: str, *, file: str | None = None, kind: str | None = None):
    for candidate in candidates:
        if candidate.text != text:
            continue
        if file and candidate.file != file:
            continue
        if kind and candidate.kind != kind:
            continue
        return candidate
    return None


def _decision(candidate, key: str) -> RewriteDecision:
    return RewriteDecision(
        candidate_id=candidate.id, i18n_key=key, placeholders=list(candidate.placeholders)
    )


def _rewrite(repo: Path, rel: str, framework: str, candidates, decisions, **kwargs) -> tuple[str, object]:
    file_path = repo / rel
    rewriter = get_rewriter(framework, **kwargs)
    result = rewriter.rewrite_file(file_path, candidates, decisions)
    if result.changed:
        rewriter.apply(file_path, result)
    return file_path.read_text(encoding="utf-8"), result


def _parse_tsx(text: str) -> bool:
    parser = Parser(Language(tree_sitter_typescript.language_tsx()))
    return not parser.parse(text.encode("utf-8")).root_node.has_error


def _parse_ts(text: str) -> bool:
    parser = Parser(Language(tree_sitter_typescript.language_typescript()))
    return not parser.parse(text.encode("utf-8")).root_node.has_error


def _parse_java(text: str) -> bool:
    parser = Parser(Language(tree_sitter_java.language()))
    return not parser.parse(text.encode("utf-8")).root_node.has_error


# --------------------------------------------------------------------------- React scenarios
def test_react_scanner_covers_common_sites():
    repo = _copy("react-common")
    candidates = _scan(repo, "react")

    assert _has(candidates, "用户列表", file="src/components/Common.tsx", kind="jsx_text")
    assert _has(candidates, "请输入用户名", kind="jsx_string")
    assert _has(candidates, "用户名输入框", kind="jsx_string")  # aria-label
    assert _has(candidates, "用户头像", kind="jsx_string")  # alt
    assert _has(candidates, "加载中", kind="jsx_expr_string")
    assert _has(candidates, "加载完成", kind="jsx_expr_string")
    assert _has(candidates, "新增", kind="jsx_expr_string")
    assert _has(candidates, "暂无记录", kind="jsx_text")
    # Adjacent text + expression are merged into one sentence with a placeholder.
    merged = _has(candidates, "共 {{count}} 条记录", kind="jsx_interpolated")
    assert merged is not None and merged.placeholders == ["count"]
    # Module-level constants and class components are scoped accordingly.
    assert _has(candidates, "暂无数据", file="src/constants.ts", kind="string").scope == "module"
    class_candidate = _has(candidates, "类组件标题", file="src/components/ClassComp.tsx")
    assert class_candidate is not None and class_candidate.scope == "class"
    # Negative samples are still candidates (classified later), never silently rewritten.
    assert _has(candidates, "调试信息：组件渲染", kind="string")


def test_react_component_rewrite_uses_hook_and_interpolation():
    repo = _copy("react-common")
    candidates = _scan(repo, "react")
    chosen = [
        _has(candidates, "用户列表"),
        _has(candidates, "共 {{count}} 条记录"),
        _has(candidates, "加载中"),
        _has(candidates, "暂无记录"),
    ]
    assert all(chosen)
    decisions = [_decision(c, "components.common.site%d" % index) for index, c in enumerate(chosen)]
    text, _ = _rewrite(repo, "src/components/Common.tsx", "react", chosen, decisions)

    assert "import { useTranslation } from 'react-i18next';" in text
    assert "const { t } = useTranslation();" in text
    assert "{t('components.common.site0')}" in text
    assert "t('components.common.site1', { count: count })" in text
    assert "? t('components.common.site2')" in text
    assert _parse_tsx(text)


def test_react_module_and_class_scope_use_imported_i18n_instance():
    repo = _copy("react-common")
    candidates = _scan(repo, "react")
    import_line = detect_react_i18n_import(repo)
    assert import_line.startswith("import i18n from")

    module_candidate = _has(candidates, "暂无数据", file="src/constants.ts")
    assert module_candidate is not None
    decision = _decision(module_candidate, "constants.empty_text")
    text, result = _rewrite(
        repo, "src/constants.ts", "react", [module_candidate], [decision],
        i18n_instance_import=import_line,
    )
    assert "i18n.t('constants.empty_text')" in text
    assert import_line in text
    assert _parse_ts(text)

    class_candidate = _has(candidates, "类组件标题", file="src/components/ClassComp.tsx")
    assert class_candidate is not None
    decision = _decision(class_candidate, "classcomp.title")
    text, _ = _rewrite(
        repo, "src/components/ClassComp.tsx", "react", [class_candidate], [decision],
        i18n_instance_import=import_line,
    )
    assert "i18n.t('classcomp.title')" in text
    assert import_line in text
    assert _parse_tsx(text)


def test_react_without_i18n_instance_skips_module_scope():
    repo = _copy("react-common")
    candidates = _scan(repo, "react")
    module_candidate = _has(candidates, "暂无数据", file="src/constants.ts")
    decision = _decision(module_candidate, "constants.empty_text")
    text, result = _rewrite(repo, "src/constants.ts", "react", [module_candidate], [decision])
    assert result.skipped
    assert "i18n.t(" not in text and "t('constants.empty_text')" not in text


def test_react_existing_i18n_component_gets_no_duplicate_hook():
    repo = _copy("react-common")
    candidates = _scan(repo, "react")
    target = _has(candidates, "已有国际化组件里的新增文案")
    decision = _decision(target, "existing.added")
    text, _ = _rewrite(repo, "src/components/ExistingI18n.tsx", "react", [target], [decision])
    assert text.count("useTranslation()") == 1
    assert text.count("react-i18next") == 1
    assert "{t('existing.added')}" in text


# --------------------------------------------------------------------------- Vue scenarios
def test_vue_scanner_covers_common_sites():
    repo = _copy("vue-common")
    candidates = _scan(repo, "vue")
    assert _has(candidates, "深色模式", kind="vue_mustache_string")
    assert _has(candidates, "浅色模式", kind="vue_mustache_string")
    summary = _has(candidates, "共 {{ count }} 条记录", kind="vue_text")
    assert summary is not None and summary.placeholders == ["count"]
    assert _has(candidates, "请输入搜索关键词", kind="vue_attr")
    assert _has(candidates, "刷新数据", kind="vue_attr")
    assert _has(candidates, "暂无数据", file="src/utils/messages.ts", kind="vue_module_string")
    assert _has(candidates, "选项式组件", kind="vue_script_string")
    assert _has(candidates, "保存成功", kind="vue_script_string")


def test_vue_rewrites_template_options_and_modules():
    repo = _copy("vue-common")
    candidates = _scan(repo, "vue")
    app_texts = {"深色模式", "浅色模式", "共 {{ count }} 条记录", "请输入搜索关键词"}
    app_candidates = [
        c for c in candidates if c.file == "src/App.vue" and c.text in app_texts
    ]
    decisions = [_decision(c, "app.site%d" % index) for index, c in enumerate(app_candidates)]
    text, _ = _rewrite(repo, "src/App.vue", "vue", app_candidates, decisions)
    assert "$t('app.site" in text
    assert ':placeholder="$t(' in text

    options_candidate = _has(candidates, "选项式组件", file="src/components/OptionsApi.vue")
    decision = _decision(options_candidate, "options.title")
    text, _ = _rewrite(repo, "src/components/OptionsApi.vue", "vue", [options_candidate], [decision])
    assert "this.$t('options.title')" in text

    module_candidate = _has(candidates, "暂无数据", file="src/utils/messages.ts")
    import_line = detect_vue_i18n_import(repo)
    assert import_line
    decision = _decision(module_candidate, "utils.empty")
    text, _ = _rewrite(
        repo, "src/utils/messages.ts", "vue", [module_candidate], [decision],
        i18n_instance_import=import_line,
    )
    assert "i18n.global.t('utils.empty')" in text
    assert 'import { i18n } from' in text


# --------------------------------------------------------------------------- Spring scenarios
def test_spring_scanner_covers_common_sites():
    repo = _copy("spring-common")
    candidates = _scan(repo, "springboot")
    assert _has(candidates, "你好，世界", kind="java_string")
    validation = [c for c in candidates if c.kind == "java_validation_message"]
    assert len(validation) == 5
    assert _has(candidates, "用户名不能为空", kind="java_validation_message")
    format_candidate = [c for c in candidates if c.kind == "java_format_string"]
    assert format_candidate and format_candidate[0].placeholders == ["0"]
    assert _has(candidates, "正常", kind="java_string")
    assert _has(candidates, "未知状态", kind="java_string")


def test_spring_rewrites_business_and_validation_messages():
    repo = _copy("spring-common")
    candidates = _scan(repo, "springboot")
    controller_texts = {"你好，世界", "用户名已存在", "暂无数据"}
    controller_candidates = [
        c
        for c in candidates
        if c.file.endswith("ScenarioController.java") and c.text in controller_texts
    ]
    decisions = [_decision(c, "controller.k%d" % index) for index, c in enumerate(controller_candidates)]
    text, _ = _rewrite(
        repo, "src/main/java/com/example/scenario/controller/ScenarioController.java",
        "springboot", controller_candidates, decisions,
        i18n_import="import com.example.scenario.common.I18nUtils;",
    )
    assert "I18nUtils.getMessage('controller.k0')" in text or 'I18nUtils.getMessage("controller.k0")' in text
    assert _parse_java(text)

    validation_candidate = _has(candidates, "用户名不能为空")
    decision = _decision(validation_candidate, "dto.username.not_blank")
    text, _ = _rewrite(
        repo, "src/main/java/com/example/scenario/dto/UserRequest.java",
        "springboot", [validation_candidate], [decision],
        i18n_import="import com.example.scenario.common.I18nUtils;",
    )
    assert 'message = "{dto.username.not_blank}"' in text
    assert _parse_java(text)


# --------------------------------------------------------------------------- full workflow
@pytest.fixture
async def db(tmp_path: Path):
    os.environ["DB_URL"] = os.environ.get("TEST_DB_URL") or (
        "sqlite+aiosqlite:///" + str(tmp_path / "scenario.db")
    )
    os.environ["DATA_DIR"] = str(tmp_path / "data")
    os.environ["LLM_PROVIDER"] = "mock"
    reset_settings_cache()
    reset_engine()
    set_llm(MockLLM())
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await reset_tables(engine)
    yield engine
    await engine.dispose()
    reset_engine()
    reset_settings_cache()


async def _run_scenario(db, name: str) -> tuple[I18nTask, TaskCheckpoint, Path]:
    repo = _copy(name)
    async with get_session_factory()() as session:
        project = Project(name=name, repo_url=str(repo), repo_provider="local", framework="auto")
        session.add(project)
        await session.flush()
        task = I18nTask(project_id=project.id, target_branch="feat/i18n-scenario", target_langs=["en-US"])
        session.add(task)
        await session.commit()
        task_id = task.id
    await run_task_now(task_id)
    async with get_session_factory()() as session:
        stmt = select(I18nTask).options(selectinload(I18nTask.project)).where(I18nTask.id == task_id)
        loaded = (await session.execute(stmt)).scalar_one()
        assert loaded.status == "WAITING_APPROVAL", (loaded.status, loaded.error_code, loaded.error_msg)
        checkpoint = (
            await session.execute(select(TaskCheckpoint).where(TaskCheckpoint.task_id == task_id))
        ).scalar_one()
        assert checkpoint.validation_report["passed"] is True
        return loaded, checkpoint, Path(loaded.workspace_path)


async def test_full_workflow_react_scenarios(db):
    task, checkpoint, workspace = await _run_scenario(db, "react-common")
    assert task.total_candidates > 10
    common = (workspace / "src/components/Common.tsx").read_text(encoding="utf-8")
    constants = (workspace / "src/constants.ts").read_text(encoding="utf-8")
    class_comp = (workspace / "src/components/ClassComp.tsx").read_text(encoding="utf-8")
    assert "t('" in common
    assert 'console.log("调试信息：组件渲染")' in common  # log untouched
    assert "// 负样本：注释里的中文不应被提取" in common  # comment untouched
    assert "data-testid" in common  # test hook untouched
    assert "i18n.t(" in constants and "import i18n from" in constants
    assert "i18n.t(" in class_comp
    assert checkpoint.approval_status == "pending"


async def test_full_workflow_vue_scenarios(db):
    task, checkpoint, workspace = await _run_scenario(db, "vue-common")
    app = (workspace / "src/App.vue").read_text(encoding="utf-8")
    options = (workspace / "src/components/OptionsApi.vue").read_text(encoding="utf-8")
    messages = (workspace / "src/utils/messages.ts").read_text(encoding="utf-8")
    assert "$t('" in app
    assert "<!-- 负样本：组件注释不应被提取 -->" in app
    assert "this.$t('" in options
    assert "i18n.global.t(" in messages


async def test_full_workflow_spring_scenarios(db):
    task, checkpoint, workspace = await _run_scenario(db, "spring-common")
    controller = (
        workspace / "src/main/java/com/example/scenario/controller/ScenarioController.java"
    ).read_text(encoding="utf-8")
    request = (workspace / "src/main/java/com/example/scenario/dto/UserRequest.java").read_text(
        encoding="utf-8"
    )
    validation_en = (
        workspace / "src/main/resources/i18n/ValidationMessages_en_US.properties"
    ).read_text(encoding="utf-8")
    assert "I18nUtils.getMessage(" in controller
    assert 'log.info("查询问候语");' in controller  # log untouched
    assert 'message = "{' in request
    assert "Username" in validation_en
    assert checkpoint.approval_status == "pending"
