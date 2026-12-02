"""Deterministic rule-only baseline for the M4 evaluation (no DB, no network, no LLM).

The baseline is intentionally simple: scan with the AST scanner, ACCEPT every candidate, build
mechanical keys from the file path plus a content hash, translate with the deterministic mock
dictionary, rewrite with the framework rewriter, merge the locale packs and validate the
result with the same AST validator the agent pipeline uses.

It exists as the control group: every accuracy gap between it and the agent pipeline comes
from the classification step (rules cannot tell user-facing copy from logs, comments, tests
or enum labels). Because it accepts everything, validation normally fails on residual CJK
sites (comments/logs the rewriter refuses to touch) - that is the expected baseline result,
not a bug in the harness.

The repo argument is MODIFIED IN PLACE (files are rewritten and locale packs are written), so
the caller must pass a disposable copy. The runner does exactly that; the ground-truth
fixtures are never touched.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.llm import mock_make_key, mock_translate
from app.orchestrator.planning import detect_framework, detect_i18n_import, detect_vue_i18n_import
from app.tools.locale_writer import LocaleBundle, get_locale_writer
from app.tools.rewriters import RewriteDecision, get_rewriter
from app.tools.rewriters.java_rewriter import DEFAULT_I18N_IMPORT
from app.tools.scanners import Candidate, get_scanner
from app.tools.validator import Validator

# Default locale directories per framework (mirrors FRAMEWORK_DEFAULTS in the workflow).
LOCALE_DIRS: dict[str, str] = {
    "react": "src/locales",
    "vue": "src/locales",
    "springboot": "src/main/resources/i18n",
}

DEFAULT_SOURCE_LANG = "zh-CN"
DEFAULT_TARGET_LANGS: tuple[str, ...] = ("en-US",)


@dataclass
class RuleBaselineResult:
    """Everything one deterministic baseline pass produces."""

    framework: str
    source_lang: str
    target_langs: list[str]
    locale_dir: str
    candidates: list[Candidate] = field(default_factory=list)
    approved_ids: set[str] = field(default_factory=set)
    entries: dict[str, str] = field(default_factory=dict)
    translations: dict[str, dict[str, str]] = field(default_factory=dict)
    changed_files: list[str] = field(default_factory=list)
    validation: dict[str, Any] = field(default_factory=dict)
    passed: bool = False
    duration_ms: int = 0

    def to_summary(self) -> dict[str, Any]:
        return {
            "framework": self.framework,
            "source_lang": self.source_lang,
            "target_langs": list(self.target_langs),
            "locale_dir": self.locale_dir,
            "candidates": len(self.candidates),
            "approved": len(self.approved_ids),
            "keys": len(self.entries),
            "changed_files": len(self.changed_files),
            "validation_passed": bool(self.validation.get("passed")),
            "duration_ms": self.duration_ms,
        }


def _mechanical_key(candidate: Candidate) -> str:
    """Deterministic key: path stem + hash of the normalised template."""
    return mock_make_key(candidate.to_dict(), candidate.template or candidate.text)


def _rewriter_for(framework: str, repo: Path):
    if framework == "springboot":
        return get_rewriter(
            "springboot", i18n_import=detect_i18n_import(repo) or DEFAULT_I18N_IMPORT
        )
    if framework == "vue":
        # Empty detection means there is no importable i18n instance: the rewriter must skip
        # module-scope sites instead of emitting a call that cannot compile.
        return get_rewriter("vue", i18n_instance_import=detect_vue_i18n_import(repo))
    return get_rewriter(framework)


def _rewrite_all(
    repo: Path, framework: str, candidates: list[Candidate], decisions: list[RewriteDecision]
) -> list[str]:
    rewriter = _rewriter_for(framework, repo)
    by_file: dict[str, list[Candidate]] = {}
    for candidate in candidates:
        by_file.setdefault(candidate.file, []).append(candidate)
    changed: list[str] = []
    for rel, file_candidates in by_file.items():
        result = rewriter.rewrite_file(repo / rel, file_candidates, decisions)
        if not result.changed:
            continue
        rewriter.apply(repo / rel, result)
        changed.append(rel)
    return changed


def _write_locales(
    repo: Path,
    framework: str,
    entries: dict[str, str],
    translations: dict[str, dict[str, str]],
    *,
    source_lang: str,
    target_langs: list[str],
    locale_dir: str,
    validation_keys: set[str],
) -> list[str]:
    bundle = LocaleBundle(
        source_lang=source_lang,
        target_langs=target_langs,
        entries=entries,
        translations=translations,
        locale_dir=locale_dir,
        validation_keys=validation_keys,
    )
    results = get_locale_writer(framework).write(repo, bundle)
    return [result.path for result in results if result.added]


def run_rule_baseline(
    repo: Path | str,
    framework: str | None = None,
    *,
    source_lang: str = DEFAULT_SOURCE_LANG,
    target_langs: list[str] | None = None,
) -> RuleBaselineResult:
    """Run the deterministic baseline on a disposable copy of one fixture repository."""
    started = time.perf_counter()
    repo = Path(repo)
    detected = framework or detect_framework(repo)
    if detected not in LOCALE_DIRS:
        raise ValueError(f"unsupported framework: {detected!r}")
    langs = list(target_langs or DEFAULT_TARGET_LANGS)
    locale_dir = LOCALE_DIRS[detected]

    scanner = get_scanner(detected)
    candidates = scanner.scan_repo(repo)
    approved_ids = {candidate.id for candidate in candidates}

    decisions: list[RewriteDecision] = []
    entries: dict[str, str] = {}
    for candidate in candidates:
        key = _mechanical_key(candidate)
        decisions.append(
            RewriteDecision(
                candidate_id=candidate.id,
                i18n_key=key,
                placeholders=list(candidate.placeholders),
            )
        )
        entries.setdefault(key, candidate.template or candidate.text)

    changed_files: list[str] = []
    translations: dict[str, dict[str, str]] = {}
    if entries:
        changed_files = _rewrite_all(repo, detected, candidates, decisions)
        translations = {
            key: {lang: mock_translate(text) for lang in langs} for key, text in entries.items()
        }
        by_id = {decision.candidate_id: decision for decision in decisions}
        validation_keys = {
            by_id[candidate.id].i18n_key
            for candidate in candidates
            if candidate.id in by_id and candidate.kind == "java_validation_message"
        }
        changed_files.extend(
            _write_locales(
                repo,
                detected,
                entries,
                translations,
                source_lang=source_lang,
                target_langs=langs,
                locale_dir=locale_dir,
                validation_keys=validation_keys,
            )
        )

    replaced_texts: dict[str, list[str]] = {}
    for candidate in candidates:
        replaced_texts.setdefault(candidate.file, []).append(candidate.text)

    report = Validator().validate(
        repo,
        changed_files,
        locale_dir,
        [source_lang, *langs],
        new_keys=set(entries),
        replaced_texts=replaced_texts,
        framework=detected,
    )
    return RuleBaselineResult(
        framework=detected,
        source_lang=source_lang,
        target_langs=langs,
        locale_dir=locale_dir,
        candidates=candidates,
        approved_ids=approved_ids,
        entries=entries,
        translations=translations,
        changed_files=changed_files,
        validation=report.to_dict(),
        passed=report.passed,
        duration_ms=int((time.perf_counter() - started) * 1000),
    )
