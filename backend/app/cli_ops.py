"""Reusable deterministic operations behind the Typer CLI and the lightweight MCP server.

Everything here is offline and database-free. The framework-aware work is delegated to the
existing deterministic engine, so the Web workflow / CLI / MCP server can never drift apart:

  app.tools.scanners        AST candidate discovery (read-only)
  app.core.llm mock helpers heuristic classifier + dictionary translation
  app.tools.rewriters       byte-range source rewrite
  app.tools.locale_writer   idempotent language-pack merge
  app.tools.validator       AST re-parse / key / placeholder / residual gate
  app.orchestrator.planning framework detection + i18n helper import discovery

Public functions return dataclasses with a to_dict() view: app.cli renders them as
human-readable tables and app.mcp_server serializes them as JSON tool results.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.llm import mock_make_key, mock_needs_i18n, mock_translate
from app.orchestrator.planning import detect_framework
from app.tools.locale_writer import LocaleBundle, get_locale_writer, load_locale_table
from app.tools.rewriters import RewriteDecision, get_rewriter
from app.tools.rewriters.java_rewriter import DEFAULT_I18N_IMPORT
from app.tools.scanners import get_scanner, java_scanner, react_scanner, vue_scanner
from app.tools.scanners.base import SKIP_DIRS, Candidate
from app.tools.validator import ValidationReport, Validator, used_keys_in

SUPPORTED_FRAMEWORKS: tuple[str, ...] = ("react", "vue", "springboot")

# Mirrors app.orchestrator.workflow.FRAMEWORK_DEFAULTS without importing the DB layer: the CLI
# and MCP entry points must stay usable with no database configuration at all.
FRAMEWORK_DEFAULTS: dict[str, dict[str, str]] = {
    "react": {"i18n_library": "react-i18next", "locale_dir": "src/locales"},
    "vue": {"i18n_library": "vue-i18n", "locale_dir": "src/locales"},
    "springboot": {"i18n_library": "spring-messagesource", "locale_dir": "src/main/resources/i18n"},
}

SOURCE_EXTENSIONS: dict[str, set[str]] = {
    "react": react_scanner.SOURCE_EXTENSIONS,
    "vue": vue_scanner.SOURCE_EXTENSIONS,
    "springboot": java_scanner.SOURCE_EXTENSIONS,
}

# Same vendor/build exclusions the workflow uses when cloning into its isolated workspace.
COPY_IGNORE = shutil.ignore_patterns("node_modules", ".git", "dist")

DEFAULT_SOURCE_LANG = "zh-CN"
DEFAULT_TARGET_LANG = "en-US"


class CliOpsError(Exception):
    """A user-actionable failure (bad path, unsupported framework, failed validation...)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code

    def to_dict(self) -> dict[str, str]:
        return {"error": self.code, "message": str(self)}


# --------------------------------------------------------------------------- shared helpers
def _resolve_repo(repo: str | Path) -> Path:
    path = Path(repo).expanduser()
    if not path.is_dir():
        raise CliOpsError("REPO_NOT_FOUND", f"repository directory not found: {path}")
    return path.resolve()


def resolve_framework(repo: str | Path, framework: str = "auto") -> str:
    """auto -> detect_framework(repo); otherwise validate the explicit name."""
    source = _resolve_repo(repo)
    value = (framework or "auto").strip().lower()
    if value == "auto":
        value = detect_framework(source)
    if value not in SUPPORTED_FRAMEWORKS:
        expected = ", ".join(("auto", *SUPPORTED_FRAMEWORKS))
        raise CliOpsError(
            "UNSUPPORTED_FRAMEWORK", f"unsupported framework {value!r}; expected one of {expected}"
        )
    return value


def _module_specifier(rel: str) -> str:
    """Repo path -> import specifier: src/i18n.ts -> @/i18n (the @ alias points at src)."""
    stem = Path(rel).with_suffix("").as_posix()
    stem = stem.removesuffix("/index")
    if stem.startswith("src/"):
        return "@/" + stem[len("src/") :]
    return "./" + stem


def _detect_i18n_import(repo: Path) -> str:
    """Spring: import line of the project's I18nUtils helper ("" when absent).

    Same discovery rule as app.orchestrator.planning.detect_i18n_import, but SKIP_DIRS is
    matched against the repository-relative path. The engine helper checks absolute path
    components, which would silently skip every file when --out (or the repo itself) lives
    under a directory named e.g. "out" / "build".
    """
    for path in sorted(repo.rglob("I18nUtils.java")):
        rel = path.relative_to(repo)
        if any(part in SKIP_DIRS or part == "target" for part in rel.parts):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        match = re.search(r"^\s*package\s+([\w.]+)\s*;", text, re.MULTILINE)
        if match:
            return f"import {match.group(1)}.I18nUtils;"
    return ""


def _detect_i18n_instance_import(repo: Path) -> str:
    """Vue: import line for the shared i18n instance ("" when it is not exported).

    Mirrors app.orchestrator.planning.detect_vue_i18n_import (dedicated module preferred, then
    the first exported createI18n instance) with the same relative-path SKIP_DIRS fix.
    """
    extensions = {".ts", ".js", ".mts", ".mjs"}
    candidates: list[str] = []
    for path in sorted(repo.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in extensions:
            continue
        rel_path = path.relative_to(repo)
        if any(part in SKIP_DIRS for part in rel_path.parts):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if "createI18n(" not in text:
            continue
        match = re.search(
            r"^\s*export\s+(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*createI18n\(",
            text,
            re.MULTILINE,
        )
        if not match:
            continue
        name = match.group(1)
        rel = rel_path.as_posix()
        specifier = _module_specifier(rel)
        candidates.append(f'import {{ {name} }} from "{specifier}";')
        if Path(rel).stem == "i18n":
            return candidates[-1]
    return candidates[0] if candidates else ""


def _framework_plan(repo: Path, framework: str, locale_dir: str | None = None) -> dict[str, str]:
    """Deterministic defaults per framework + project-specific import discovery (mock mode)."""
    plan = dict(FRAMEWORK_DEFAULTS[framework])
    if locale_dir:
        plan["locale_dir"] = str(locale_dir)
    if framework == "springboot":
        plan["i18n_import"] = _detect_i18n_import(repo) or DEFAULT_I18N_IMPORT
    elif framework == "vue":
        plan["i18n_instance_import"] = _detect_i18n_instance_import(repo)
    elif framework == "react":
        plan["i18n_instance_import"] = _detect_react_i18n_instance_import(repo)
    return plan


def _detect_react_i18n_instance_import(repo: Path) -> str:
    """Import line for the project's i18next instance (module/class-scope React copy).

    Mirrors app.orchestrator.planning.detect_react_i18n_import: only a module that actually
    exports/createInstance i18next counts, otherwise module-scope React copy is skipped.
    """
    candidates: list[Path] = []
    for rel in ("src/i18n.ts", "src/i18n.tsx", "src/i18n.js", "src/i18n/index.ts", "src/i18n/index.tsx"):
        path = repo / rel
        if path.is_file():
            candidates.append(path)
    suffixes = {".ts", ".tsx", ".js", ".mjs"}
    for path in sorted(repo.rglob("*i18n*")):
        if path.is_file() and path.suffix.lower() in suffixes and path not in candidates:
            candidates.append(path)
    for path in candidates:
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if "i18next" not in text and "createInstance" not in text:
            continue
        rel = path.relative_to(repo).as_posix()
        spec = _module_specifier(rel)
        if re.search(r"export\s+default\b", text):
            return f'import i18n from "{spec}";'
        match = re.search(r"export\s+(?:const|let|var)\s+([A-Za-z_$][\w$]*)", text)
        if match:
            return f'import {{ {match.group(1)} }} from "{spec}";'
        if re.search(r"export\s*\{[^}]*\bi18n\b[^}]*\}", text):
            return 'import { i18n } from "' + spec + '";'
    return ""


def _build_rewriter(framework: str, plan: dict[str, str]):
    """Same selection the workflow makes: framework rewriter + discovered import lines."""
    if framework == "springboot":
        return get_rewriter("springboot", i18n_import=plan.get("i18n_import") or DEFAULT_I18N_IMPORT)
    if framework == "vue" and plan.get("i18n_instance_import"):
        return get_rewriter("vue", i18n_instance_import=plan["i18n_instance_import"])
    if framework == "react" and plan.get("i18n_instance_import"):
        return get_rewriter("react", i18n_instance_import=plan["i18n_instance_import"])
    return get_rewriter(framework)


def _split_langs(langs: list[str] | str | None, default: list[str]) -> list[str]:
    if langs is None:
        raw = list(default)
    elif isinstance(langs, str):
        raw = langs.split(",")
    else:
        raw = list(langs)
    out: list[str] = []
    for part in raw:
        lang = str(part).strip()
        if lang and lang not in out:
            out.append(lang)
    return out


def _candidate_item(c: Candidate) -> dict[str, Any]:
    """Candidate -> the classify payload the mock heuristics expect (same shape as workflow)."""
    return {
        "id": c.id,
        "text": c.text,
        "kind": c.kind,
        "node_type": c.node_type,
        "file": c.file,
        "line": c.line,
        "attr": c.attr_name,
        "template": c.template,
        "placeholders": c.placeholders,
        "enclosing": c.enclosing,
        "line_code": c.line_code,
        "scope": c.scope,
        "context": c.context,
    }


def _unique_key(base: str, text: str, entries: dict[str, str]) -> str:
    """Disambiguate the (rare) case where two different texts hash to the same mechanical key."""
    if base not in entries or entries[base] == text:
        return base
    for i in range(2, 1000):
        candidate = f"{base}-{i}"
        if candidate not in entries or entries[candidate] == text:
            return candidate
    return base


def _issue_dicts(report: ValidationReport) -> list[dict[str, Any]]:
    groups = (
        report.syntax_errors,
        report.missing_keys,
        report.placeholder_mismatches,
        report.residual_cjk,
    )
    return [issue.to_dict() for group in groups for issue in group]


def _counts_by(items: list[Candidate], attr: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        key = str(getattr(item, attr))
        counts[key] = counts.get(key, 0) + 1
    return counts


def _iter_repo_files(repo: Path, framework: str):
    """Source files of a repository, skipping vendor/build dirs by RELATIVE path only.

    app.tools.scanners.base.iter_source_files tests every component of the absolute path
    against SKIP_DIRS, so a repository living under a directory named "out" / "build" / "dist"
    (all common --out names) would be scanned as empty. The scanner logic itself is reused; only
    the traversal is local so path ancestors can never hide a whole repository.
    """
    extensions = SOURCE_EXTENSIONS[framework]
    for path in sorted(repo.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in extensions:
            continue
        rel = path.relative_to(repo)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        yield path, rel.as_posix()


def _scan_repo(scanner, repo: Path, framework: str) -> list[Candidate]:
    candidates: list[Candidate] = []
    for path, rel in _iter_repo_files(repo, framework):
        candidates.extend(scanner.scan_file(path, rel))
    return candidates


# --------------------------------------------------------------------------- scan
@dataclass
class ScanResult:
    repo: str
    framework: str
    candidates: int
    files: int
    by_kind: dict[str, int] = field(default_factory=dict)
    by_file: dict[str, int] = field(default_factory=dict)
    samples: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "repo": self.repo,
            "framework": self.framework,
            "candidates": self.candidates,
            "files": self.files,
            "by_kind": self.by_kind,
            "by_file": self.by_file,
            "samples": self.samples,
        }


def scan_repository(repo: str | Path, *, framework: str = "auto") -> ScanResult:
    """AST-scan a repository and return candidate counts (read-only, no mutation)."""
    source = _resolve_repo(repo)
    fw = resolve_framework(source, framework)
    try:
        candidates = _scan_repo(get_scanner(fw), source, fw)
    except Exception as exc:  # tree-sitter / file errors become a user-facing failure
        raise CliOpsError("SCAN_FAILED", f"failed to scan {source}: {exc}") from exc
    by_kind = dict(sorted(_counts_by(candidates, "kind").items()))
    by_file = dict(sorted(_counts_by(candidates, "file").items(), key=lambda kv: (-kv[1], kv[0])))
    samples = [
        {"file": c.file, "line": c.line, "kind": c.kind, "text": c.text[:160]}
        for c in sorted(candidates, key=lambda c: (c.file, c.line))[:20]
    ]
    return ScanResult(
        repo=str(source),
        framework=fw,
        candidates=len(candidates),
        files=len(by_file),
        by_kind=by_kind,
        by_file=by_file,
        samples=samples,
    )


# --------------------------------------------------------------------------- classify
@dataclass
class ClassifyResult:
    decisions: list[RewriteDecision] = field(default_factory=list)
    entries: dict[str, str] = field(default_factory=dict)
    rejected: list[dict[str, Any]] = field(default_factory=list)
    rejected_by_reason: dict[str, int] = field(default_factory=dict)
    validation_keys: set[str] = field(default_factory=set)

    @property
    def approved(self) -> int:
        return len(self.decisions)


def classify_candidates(candidates: list[Candidate]) -> ClassifyResult:
    """Heuristic (mock_needs_i18n) classification + deterministic key making.

    Logs / comments / test fixtures are rejected with an auditable reason, matching the mock LLM
    behaviour the workflow uses in offline mode.
    """
    result = ClassifyResult()
    reasons: dict[str, int] = {}
    for c in candidates:
        item = _candidate_item(c)
        need, reason = mock_needs_i18n(item)
        if not need:
            result.rejected.append(
                {
                    "candidate_id": c.id,
                    "file": c.file,
                    "line": c.line,
                    "kind": c.kind,
                    "text": c.text,
                    "reason": reason,
                }
            )
            reasons[reason] = reasons.get(reason, 0) + 1
            continue
        template = c.template or c.text
        i18n_key = _unique_key(mock_make_key(item, template), template, result.entries)
        result.entries[i18n_key] = template
        result.decisions.append(
            RewriteDecision(candidate_id=c.id, i18n_key=i18n_key, placeholders=list(c.placeholders))
        )
        if c.kind == "java_validation_message":
            result.validation_keys.add(i18n_key)
    result.rejected_by_reason = dict(sorted(reasons.items()))
    return result


# --------------------------------------------------------------------------- rewrite
@dataclass
class RewriteResult:
    repo: str
    out_dir: str
    framework: str
    i18n_library: str
    locale_dir: str
    source_lang: str
    target_langs: list[str] = field(default_factory=list)
    scanned: int = 0
    approved: int = 0
    rejected: int = 0
    rejected_by_reason: dict[str, int] = field(default_factory=dict)
    files_changed: list[str] = field(default_factory=list)
    sites_replaced: int = 0
    skipped: list[str] = field(default_factory=list)
    keys: int = 0
    translations: int = 0
    locale_files: list[str] = field(default_factory=list)
    passed: bool = True
    issues: list[dict[str, Any]] = field(default_factory=list)
    validation: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "repo": self.repo,
            "out_dir": self.out_dir,
            "framework": self.framework,
            "i18n_library": self.i18n_library,
            "locale_dir": self.locale_dir,
            "source_lang": self.source_lang,
            "target_langs": self.target_langs,
            "scanned": self.scanned,
            "approved": self.approved,
            "rejected": self.rejected,
            "rejected_by_reason": self.rejected_by_reason,
            "files_changed": self.files_changed,
            "sites_replaced": self.sites_replaced,
            "skipped": self.skipped,
            "keys": self.keys,
            "translations": self.translations,
            "locale_files": self.locale_files,
            "passed": self.passed,
            "validation": self.validation,
            "issues": self.issues,
        }


def _resolve_out_dir(repo: Path, out_dir: str | Path) -> Path:
    out = Path(out_dir).expanduser()
    out_abs = out.resolve()
    if out_abs == repo or repo in out_abs.parents:
        raise CliOpsError("OUT_NOT_ISOLATED", f"--out must be outside the source repository: {out_abs}")
    if out_abs in repo.parents:
        raise CliOpsError("OUT_NOT_ISOLATED", f"--out must not contain the source repository: {out_abs}")
    if out.exists():
        if not out.is_dir():
            raise CliOpsError("OUT_NOT_DIRECTORY", f"--out exists and is not a directory: {out}")
        if any(out.iterdir()):
            raise CliOpsError(
                "OUT_NOT_EMPTY", f"--out directory is not empty: {out}; use a fresh or empty directory"
            )
    else:
        out.parent.mkdir(parents=True, exist_ok=True)
    return out


def _copy_isolated(source: Path, out: Path) -> None:
    try:
        shutil.copytree(source, out, dirs_exist_ok=True, ignore=COPY_IGNORE)
    except OSError as exc:
        raise CliOpsError("COPY_FAILED", f"failed to copy {source} -> {out}: {exc}") from exc


def _replaced_texts(
    candidates: list[Candidate], decisions: list[RewriteDecision]
) -> dict[str, list[str]]:
    approved_ids = {d.candidate_id for d in decisions}
    replaced: dict[str, list[str]] = {}
    for c in candidates:
        if c.id in approved_ids:
            replaced.setdefault(c.file, []).append(c.text)
    return replaced


def rewrite_repository(
    repo: str | Path,
    out_dir: str | Path,
    *,
    framework: str = "auto",
    langs: list[str] | str | None = None,
    source_lang: str = DEFAULT_SOURCE_LANG,
    locale_dir: str | None = None,
) -> RewriteResult:
    """Offline deterministic pipeline on an isolated copy of repo.

    scan -> heuristic classify -> rewrite -> mock translate -> locale merge -> validate.
    The source repository is never touched: everything happens in out_dir (copytree).
    """
    source = _resolve_repo(repo)
    fw = resolve_framework(source, framework)
    plan = _framework_plan(source, fw, locale_dir)
    source_lang = (source_lang or DEFAULT_SOURCE_LANG).strip()
    targets = [lang for lang in _split_langs(langs, [DEFAULT_TARGET_LANG]) if lang != source_lang]
    if not targets:
        raise CliOpsError(
            "INVALID_ARGUMENT",
            f"no target language left after removing source language {source_lang!r}",
        )
    out = _resolve_out_dir(source, out_dir)

    _copy_isolated(source, out)

    try:
        candidates = _scan_repo(get_scanner(fw), out, fw)
    except Exception as exc:
        raise CliOpsError("SCAN_FAILED", f"failed to scan {out}: {exc}") from exc
    if not candidates:
        raise CliOpsError("NO_CANDIDATES", f"no CJK text sites found in {out}")
    if fw == "react" and not plan.get("i18n_instance_import"):
        # No importable i18next instance: class/module-scope React copy cannot be rewritten
        # without emitting an undefined `t` reference, so exclude it before classification.
        candidates = [c for c in candidates if (getattr(c, "scope", "") or "component") == "component"]
        if not candidates:
            raise CliOpsError("NO_CANDIDATES", f"no component-scope CJK text sites found in {out}")

    classification = classify_candidates(candidates)
    decisions = classification.decisions
    entries = classification.entries

    rewriter = _build_rewriter(fw, plan)
    by_file: dict[str, list[Candidate]] = {}
    approved_ids = {d.candidate_id for d in decisions}
    for c in candidates:
        if c.id in approved_ids:
            by_file.setdefault(c.file, []).append(c)

    files_changed: list[str] = []
    skipped: list[str] = []
    sites_replaced = 0
    for rel in sorted(by_file):
        path = out / rel
        try:
            result = rewriter.rewrite_file(path, by_file[rel], decisions)
        except Exception as exc:
            raise CliOpsError("REWRITE_FAILED", f"failed to rewrite {rel}: {exc}") from exc
        skipped.extend(f"{rel}: {reason}" for reason in result.skipped)
        if not result.changed:
            continue
        rewriter.apply(path, result)
        files_changed.append(rel)
        sites_replaced += result.replaced

    translations: dict[str, dict[str, str]] = {
        key: {lang: mock_translate(text) for lang in targets} for key, text in entries.items()
    }

    locale_files: list[str] = []
    if entries:
        bundle = LocaleBundle(
            source_lang=source_lang,
            target_langs=targets,
            entries=entries,
            translations=translations,
            locale_dir=plan["locale_dir"],
            validation_keys=classification.validation_keys,
        )
        try:
            written = get_locale_writer(fw).write(out, bundle)
        except Exception as exc:
            raise CliOpsError("LOCALE_WRITE_FAILED", f"failed to write locale files: {exc}") from exc
        locale_files = [item.path for item in written]

    langs_all = [source_lang, *targets]
    locale_tables = {
        lang: load_locale_table(out, plan["locale_dir"], lang, fw) for lang in langs_all
    }
    try:
        report = Validator().validate(
            out,
            files_changed,
            plan["locale_dir"],
            langs_all,
            new_keys=set(entries),
            replaced_texts=_replaced_texts(candidates, decisions),
            framework=fw,
            locale_tables=locale_tables,
        )
    except Exception as exc:
        raise CliOpsError("VALIDATION_FAILED", f"validator crashed: {exc}") from exc

    return RewriteResult(
        repo=str(source),
        out_dir=str(out.resolve()),
        framework=fw,
        i18n_library=plan["i18n_library"],
        locale_dir=plan["locale_dir"],
        source_lang=source_lang,
        target_langs=targets,
        scanned=len(candidates),
        approved=len(decisions),
        rejected=len(classification.rejected),
        rejected_by_reason=classification.rejected_by_reason,
        files_changed=files_changed,
        sites_replaced=sites_replaced,
        skipped=skipped,
        keys=len(entries),
        translations=sum(len(v) for v in translations.values()),
        locale_files=locale_files,
        passed=report.passed,
        issues=_issue_dicts(report),
        validation=report.to_dict(),
    )


# --------------------------------------------------------------------------- validate
@dataclass
class ValidateResult:
    repo: str
    framework: str
    locale_dir: str
    langs: list[str] = field(default_factory=list)
    source_lang: str = DEFAULT_SOURCE_LANG
    passed: bool = True
    files_checked: int = 0
    keys_checked: int = 0
    locale_keys: dict[str, int] = field(default_factory=dict)
    undefined_keys: list[str] = field(default_factory=list)
    issues: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "repo": self.repo,
            "framework": self.framework,
            "locale_dir": self.locale_dir,
            "langs": self.langs,
            "source_lang": self.source_lang,
            "passed": self.passed,
            "files_checked": self.files_checked,
            "keys_checked": self.keys_checked,
            "locale_keys": self.locale_keys,
            "undefined_keys": self.undefined_keys,
            "issues": self.issues,
            "notes": self.notes,
        }


def detect_locale_langs(repo: str | Path, locale_dir: str, framework: str) -> list[str]:
    """Language codes present in the framework's locale layout (source language first)."""
    root = Path(repo) / locale_dir
    langs: list[str] = []
    if framework == "springboot":
        for path in sorted(root.glob("messages_*.properties")):
            stem = path.name[len("messages_") : -len(".properties")]
            if stem:
                langs.append(stem.replace("_", "-"))
    else:
        for path in sorted(root.glob("*.json")):
            langs.append(path.stem)
    unique: list[str] = []
    for lang in langs:
        if lang not in unique:
            unique.append(lang)
    return sorted(unique, key=lambda lang: (lang != DEFAULT_SOURCE_LANG, lang))


def _residual_texts(
    candidates: list[Candidate],
    source_values: set[str],
    allowed_files: set[str] | None = None,
) -> dict[str, list[str]]:
    """File -> source texts still present in code even though a locale key exists for them.

    Standalone validate cannot know this run's decisions, so any approved-looking text still
    present at a candidate site is treated as residual. Both the raw text and the {{var}}
    template are compared, because the locale stores the template. When allowed_files is given
    only already-migrated files are considered, so untouched test/log sites never false-positive.
    """
    residual: dict[str, list[str]] = {}
    for c in candidates:
        if allowed_files is not None and c.file not in allowed_files:
            continue
        text = c.text.strip()
        template = (c.template or "").strip()
        if text not in source_values and template not in source_values:
            continue
        bucket = residual.setdefault(c.file, [])
        for value in (text, template):
            if len(value) >= 2 and value not in bucket:
                bucket.append(value)
    return residual


def validate_repository(
    repo: str | Path,
    *,
    framework: str = "auto",
    locale_dir: str | None = None,
    langs: list[str] | str | None = None,
) -> ValidateResult:
    """Read-only gate over an already rewritten repository.

    Re-parses every source file with tree-sitter, checks every referenced key exists in each
    locale, compares {{placeholder}} sets across languages, and reports residual CJK at sites
    whose text is already present in the source-language pack.
    """
    source = _resolve_repo(repo)
    fw = resolve_framework(source, framework)
    # Validation only needs the locale layout, not the migration import lines.
    plan = dict(FRAMEWORK_DEFAULTS[fw])
    if locale_dir:
        plan["locale_dir"] = str(locale_dir)
    notes: list[str] = []

    requested = _split_langs(langs, [])
    if requested:
        langs_all = requested
    else:
        detected = detect_locale_langs(source, plan["locale_dir"], fw)
        langs_all = detected or [DEFAULT_SOURCE_LANG, DEFAULT_TARGET_LANG]
        if not detected:
            notes.append(
                f"no locale files found under {plan['locale_dir']}; assuming {', '.join(langs_all)}"
            )
    source_lang = langs_all[0]

    try:
        locale_tables = {
            lang: load_locale_table(source, plan["locale_dir"], lang, fw) for lang in langs_all
        }
    except Exception as exc:
        raise CliOpsError("LOCALE_READ_FAILED", f"failed to read locale tables: {exc}") from exc
    locale_keys = {lang: len(table) for lang, table in locale_tables.items()}
    if not any(locale_keys.values()):
        notes.append("locale tables are empty; every referenced key will be reported as missing")

    source_files = [rel for _, rel in _iter_repo_files(source, fw)]
    try:
        candidates = _scan_repo(get_scanner(fw), source, fw)
    except Exception as exc:
        raise CliOpsError("SCAN_FAILED", f"failed to scan {source}: {exc}") from exc

    # Keys referenced from code and the files that already use translation calls: residual
    # checking only makes sense for files the migration actually touched.
    migrated_files: set[str] = set()
    code_keys: set[str] = set()
    for rel in source_files:
        path = source / rel
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        keys = used_keys_in(text, path)
        if keys:
            migrated_files.add(rel)
            code_keys |= keys
    pack_keys: set[str] = set()
    for table in locale_tables.values():
        pack_keys |= set(table)
    undefined_keys = sorted(code_keys - pack_keys)
    if undefined_keys:
        preview = ", ".join(undefined_keys[:10])
        suffix = "" if len(undefined_keys) <= 10 else ", ..."
        notes.append(
            f"{len(undefined_keys)} code-referenced key(s) absent from every locale pack "
            f"(pre-existing i18n or doc/comment examples, not introduced by this rewrite): "
            f"{preview}{suffix}"
        )
    # Match the workflow's semantics: only keys the locale packs manage are gated on every
    # language. With no pack at all there is nothing to align, so fall back to strict checking.
    scope = (code_keys & pack_keys) if pack_keys else None

    source_values = {
        value.strip()
        for value in locale_tables.get(source_lang, {}).values()
        if value and len(value.strip()) >= 2
    }
    replaced_texts = _residual_texts(candidates, source_values, migrated_files)

    try:
        report = Validator().validate(
            source,
            source_files,
            plan["locale_dir"],
            langs_all,
            new_keys=scope,
            replaced_texts=replaced_texts or None,
            framework=fw,
            locale_tables=locale_tables,
        )
    except Exception as exc:
        raise CliOpsError("VALIDATION_FAILED", f"validator crashed: {exc}") from exc

    return ValidateResult(
        repo=str(source),
        framework=fw,
        locale_dir=plan["locale_dir"],
        langs=langs_all,
        source_lang=source_lang,
        passed=report.passed,
        files_checked=report.files_checked,
        keys_checked=report.keys_checked,
        locale_keys=locale_keys,
        undefined_keys=undefined_keys,
        issues=_issue_dicts(report),
        notes=notes,
    )


__all__ = [
    "CliOpsError",
    "ClassifyResult",
    "FRAMEWORK_DEFAULTS",
    "RewriteResult",
    "SUPPORTED_FRAMEWORKS",
    "ScanResult",
    "ValidateResult",
    "classify_candidates",
    "detect_locale_langs",
    "resolve_framework",
    "rewrite_repository",
    "scan_repository",
    "validate_repository",
]
