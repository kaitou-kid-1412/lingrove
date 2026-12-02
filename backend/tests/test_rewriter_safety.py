"""Safety regressions from the first real DeepSeek runs.

A real model returned `t('dashboard.greeting', { user.name: user.name })` for a JSX text node
that had no placeholders (the adjacent {user.name} expression belongs to the surrounding JSX).
These tests lock in the deterministic guardrails: invented placeholders never reach the
rewriter, and args_for never emits an invalid object key / undefined variable.
"""

from __future__ import annotations

import shutil
from types import SimpleNamespace

import tree_sitter_typescript
from tree_sitter import Language, Parser

from app.orchestrator.workflow import sanitize_classification
from app.tools.rewriters import get_rewriter
from app.tools.rewriters.base import RewriteDecision, args_for
from app.tools.scanners import get_scanner

FIXTURE = __import__("pathlib").Path(__file__).resolve().parents[2] / "fixtures" / "demo-react-ts"


def test_args_for_drops_invalid_object_key():
    assert args_for(["user.name"], ["user.name"]) == ""
    assert args_for(["total"], ["total"]) == ", { total: total }"


def test_args_for_never_invents_a_variable():
    assert args_for(["missing"], []) == ""
    assert args_for(["missing"], [None]) == ""


def test_args_for_maps_expression_to_identifier():
    assert args_for(["total"], ["filtered.length"]) == ", { total: filtered.length }"


def test_sanitize_drops_model_invented_placeholder():
    candidate = SimpleNamespace(placeholders=[], template="", text="欢迎回来，")
    item = SimpleNamespace(placeholders=["user.name"], template_text="欢迎回来，{{user.name}}")
    placeholders, entry_text = sanitize_classification(candidate, item)
    assert placeholders == []
    assert entry_text == "欢迎回来，"


def test_sanitize_keeps_scanner_placeholders():
    candidate = SimpleNamespace(
        placeholders=["total", "currency"], template="共 {{total}} {{currency}}", text="共 ..."
    )
    item = SimpleNamespace(
        placeholders=["total", "currency"], template_text="共 {{total}} {{currency}}"
    )
    placeholders, entry_text = sanitize_classification(candidate, item)
    assert placeholders == ["total", "currency"]
    assert "{{total}}" in entry_text


def test_sanitize_falls_back_when_template_invents_placeholder():
    candidate = SimpleNamespace(placeholders=["total"], template="共 {{total}}", text="共 x")
    item = SimpleNamespace(placeholders=[], template_text="共 {{total}} {{user.name}}")
    placeholders, entry_text = sanitize_classification(candidate, item)
    assert placeholders == ["total"]
    assert entry_text == "共 {{total}}"


def test_rewriter_never_emits_invalid_object_key(tmp_path):
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE, repo, ignore=shutil.ignore_patterns("node_modules", ".git"))
    candidates = get_scanner("react").scan_repo(repo)
    # "欢迎回来，{user.name}" is now merged into ONE interpolated candidate.
    target = next(
        c for c in candidates if c.kind == "jsx_interpolated" and c.text.startswith("欢迎回来")
    )
    assert target.placeholders == ["user_name"]
    # A model inventing {{user.name}} must be sanitized back to the scanner placeholder.
    sanitized, entry_text = sanitize_classification(
        target, SimpleNamespace(placeholders=["user.name"], template_text=target.text)
    )
    assert sanitized == ["user_name"]
    assert "{{user_name}}" in entry_text
    decision = RewriteDecision(
        candidate_id=target.id, i18n_key="dashboard.greeting", placeholders=sanitized
    )
    result = get_rewriter("react").rewrite_file(
        repo / "src/pages/Dashboard.tsx",
        [c for c in candidates if c.file == target.file],
        [decision],
    )
    assert "t('dashboard.greeting', { user_name: user.name })" in result.rewritten
    assert "user.name:" not in result.rewritten
    parser = Parser(Language(tree_sitter_typescript.language_tsx()))
    tree = parser.parse(result.rewritten.encode("utf-8"))
    assert not tree.root_node.has_error
