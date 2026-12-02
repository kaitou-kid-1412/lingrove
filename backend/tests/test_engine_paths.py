"""Regression: absolute path prefixes must never hide the repository.

A real checkout can live under directories called out / build / dist (CI workspaces do this
all the time). Skip-list checks must only look at the REPO-relative path, otherwise every
file looks like a build artifact and the scan returns zero candidates.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from app.orchestrator.planning import (
    build_planning_tools,
    detect_i18n_import,
    detect_vue_i18n_import,
)
from app.tools.scanners import get_scanner

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"


def _copy(fixture: str, tmp_path: Path, prefix: str) -> Path:
    root = tmp_path / prefix / "repo"
    shutil.copytree(
        FIXTURES / fixture,
        root,
        ignore=shutil.ignore_patterns("node_modules", ".git"),
    )
    return root


def test_react_scan_works_under_out_directory(tmp_path):
    root = _copy("demo-react-ts", tmp_path, "out")
    candidates = get_scanner("react").scan_repo(root)
    assert len(candidates) > 30
    assert any(c.text == "用户登录" for c in candidates)


def test_vue_scan_works_under_build_directory(tmp_path):
    root = _copy("demo-vue3", tmp_path, "build")
    candidates = get_scanner("vue").scan_repo(root)
    assert len(candidates) > 30


def test_spring_detector_works_under_dist_directory(tmp_path):
    root = _copy("demo-springboot", tmp_path, "dist")
    import_line = detect_i18n_import(root)
    assert "I18nUtils" in import_line


def test_vue_i18n_detector_works_under_out_directory(tmp_path):
    root = _copy("demo-vue3", tmp_path, "out")
    import_line = detect_vue_i18n_import(root)
    assert "i18n" in import_line


async def test_planning_tools_list_files_relative_skip(tmp_path):
    root = _copy("demo-react-ts", tmp_path, "out")
    tools = {spec.name: spec for spec in build_planning_tools(root)}
    assert "list_files" in tools
    output = await tools["list_files"].handler({"pattern": "**/*", "max_depth": 3})
    assert "package.json" in output
    assert "src/components/LoginForm.tsx" in output
async def test_plan_patterns_match_globs_and_prefixes():
    from app.tools.scanners.base import path_matches

    assert path_matches("src/components/LoginForm.vue", "src/components/*.vue")
    assert path_matches("src/components/LoginForm.vue", "src/components/")
    assert path_matches("src/components/LoginForm.vue", "src/components")
    assert path_matches("src/components/nested/Deep.vue", "src/components/**")
    assert not path_matches("src/views/UserList.vue", "src/components/*.vue")


def test_scan_with_glob_include(tmp_path):
    root = _copy("demo-vue3", tmp_path, "out")
    scanner = get_scanner("vue")
    all_candidates = scanner.scan_repo(root)
    only_components = scanner.scan_repo(root, include=["src/components/*.vue"])
    assert len(all_candidates) > len(only_components) > 0
    assert all(c.file.startswith("src/components/") for c in only_components)
def test_glob_double_star_matches_zero_or_more_dirs():
    from app.tools.scanners.base import path_matches

    assert path_matches("src/components/LoginForm.vue", "src/components/**/*.vue")
    assert path_matches("src/components/nested/Deep.vue", "src/components/**/*.vue")
    assert path_matches("src/views/UserList.vue", "src/views/**/*.vue")
    assert not path_matches("src/pages/UserList.vue", "src/views/**/*.vue")
    assert path_matches("src/__tests__/format.spec.ts", "src/__tests__/**")
