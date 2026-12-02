"""Post-rewrite validation. Deterministic, cheap, and the gate before HITL approval.

Checks (all must pass):
  1. syntax   - every changed file still parses with tree-sitter (zero ERROR nodes)
  2. keys     - every translation call used in code exists in every locale file
  3. placeholders - {{var}} sets match between source and every target language
  4. residual - no CJK text remains at sites the classifier approved (unapproved sites are fine)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import tree_sitter_html
import tree_sitter_java
import tree_sitter_javascript
import tree_sitter_typescript
from tree_sitter import Language, Parser

from app.tools.locale_writer import load_locale_table

CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
# Keys referenced from code: `t('key')`, `$t('key')`, `this.$t('key')` (JS) and
# `I18nUtils.getMessage("key")` plus Bean Validation `message = "{key}"` (Java).
T_CALL_RE = re.compile(r"""\bt\(\s*['"]([A-Za-z0-9_.\-]+)['"]""")
JAVA_CALL_RE = re.compile(r'I18nUtils\.getMessage\(\s*"([A-Za-z0-9_.\-]+)"')
JAVA_VALIDATION_RE = re.compile(r'message\s*=\s*"\{([A-Za-z0-9_.\-]+)\}"')
# `{{name}}` (JS frameworks) and positional `{{0}}` (Java MessageFormat).
PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z_$][\w$.]*|\d+)\s*\}\}")

_PARSERS: dict[str, Parser] = {}


def _parser_for(path: Path) -> Parser:
    ext = path.suffix.lower()
    if ext not in _PARSERS:
        if ext == ".tsx":
            lang = Language(tree_sitter_typescript.language_tsx())
        elif ext == ".ts":
            lang = Language(tree_sitter_typescript.language_typescript())
        elif ext == ".vue":
            lang = Language(tree_sitter_html.language())
        elif ext == ".java":
            lang = Language(tree_sitter_java.language())
        else:
            lang = Language(tree_sitter_javascript.language())
        _PARSERS[ext] = Parser(lang)
    return _PARSERS[ext]


def count_error_nodes(src: bytes, path: Path) -> list[tuple[int, str]]:
    parser = _parser_for(path)
    tree = parser.parse(src)
    errors: list[tuple[int, str]] = []
    stack = [tree.root_node]
    while stack:
        n = stack.pop()
        if n.type == "ERROR" or n.is_missing:
            errors.append(
                (
                    n.start_point[0] + 1,
                    src[n.start_byte : n.end_byte][:60].decode("utf-8", "replace"),
                )
            )
        stack.extend(n.children)
    return errors


@dataclass
class ValidationIssue:
    code: str
    file: str
    message: str
    line: int = 0

    def to_dict(self) -> dict:
        return {"code": self.code, "file": self.file, "line": self.line, "message": self.message}


@dataclass
class ValidationReport:
    passed: bool = True
    syntax_errors: list[ValidationIssue] = field(default_factory=list)
    missing_keys: list[ValidationIssue] = field(default_factory=list)
    placeholder_mismatches: list[ValidationIssue] = field(default_factory=list)
    residual_cjk: list[ValidationIssue] = field(default_factory=list)
    files_checked: int = 0
    keys_checked: int = 0

    @property
    def ok(self) -> bool:
        return self.passed

    def to_dict(self) -> dict:
        return {
            "passed": self.passed,
            "files_checked": self.files_checked,
            "keys_checked": self.keys_checked,
            "syntax_errors": [i.to_dict() for i in self.syntax_errors],
            "missing_keys": [i.to_dict() for i in self.missing_keys],
            "placeholder_mismatches": [i.to_dict() for i in self.placeholder_mismatches],
            "residual_cjk": [i.to_dict() for i in self.residual_cjk],
        }

    def summary(self) -> str:
        n = (
            len(self.syntax_errors)
            + len(self.missing_keys)
            + len(self.placeholder_mismatches)
            + len(self.residual_cjk)
        )
        if n == 0:
            return f"validation passed ({self.files_checked} files, {self.keys_checked} keys)"
        return (
            f"validation failed: {len(self.syntax_errors)} syntax, "
            f"{len(self.missing_keys)} missing keys, "
            f"{len(self.placeholder_mismatches)} placeholder mismatches, "
            f"{len(self.residual_cjk)} residual CJK"
        )


def _rescan(path: Path) -> list:
    """Re-run the framework's AST scanner on a rewritten file (dispatch by extension)."""
    from app.tools.scanners import ReactScanner, SpringScanner, VueScanner

    ext = path.suffix.lower()
    if ext == ".vue":
        return VueScanner().scan_file(path, path.name)
    if ext == ".java":
        return SpringScanner().scan_file(path, path.name)
    if ext in {".tsx", ".ts", ".jsx", ".js"}:
        return ReactScanner().scan_file(path, path.name)
    return []


def used_keys_in(text: str, path: Path) -> set[str]:
    """Every i18n key the file references, through any framework's calling convention."""
    keys = (
        set(T_CALL_RE.findall(text)) | set(JAVA_CALL_RE.findall(text)) | set(JAVA_VALIDATION_RE.findall(text))
    )
    return keys


class Validator:
    def validate(
        self,
        repo_root: Path,
        changed_files: list[str],
        locale_dir: str,
        langs: list[str],
        *,
        new_keys: set[str] | None = None,
        replaced_texts: dict[str, list[str]] | None = None,
        framework: str = "react",
        locale_tables: dict[str, dict[str, str]] | None = None,
    ) -> ValidationReport:
        """Validate the rewritten workspace.

        new_keys        keys this run introduced; only those are checked for existence/placement,
                        so keys a repository already had (pre-existing i18n) are not flagged.
        replaced_texts  file -> source texts that were approved and must no longer appear in the
                        code. Checked by content rather than line number because hook insertion
                        shifts lines after the rewrite.
        locale_tables   optional pre-built lang -> {key: text} tables (the checkpoint restore path
                        already has them); otherwise they are loaded with the framework's layout.
        """
        report = ValidationReport()
        if locale_tables is None:
            locale_tables = {
                lang: load_locale_table(repo_root, locale_dir, lang, framework) for lang in langs
            }
        locales = locale_tables
        source = locales.get(langs[0], {}) if langs else {}
        scope = new_keys if new_keys is not None else None

        for rel in changed_files:
            path = repo_root / rel
            if not path.exists():
                report.syntax_errors.append(ValidationIssue("FILE_MISSING", rel, 0, f"{rel} not found"))
                continue
            if path.suffix == ".properties":
                continue  # locale files are validated through the key/placeholder checks below
            src = path.read_bytes()
            report.files_checked += 1

            # 1. syntax
            for line, snippet in count_error_nodes(src, path):
                report.syntax_errors.append(
                    ValidationIssue("SYNTAX_ERROR", rel, line, f"parse error near {snippet!r}")
                )

            text = src.decode("utf-8", errors="replace")
            used_keys = used_keys_in(text, path)
            if scope is not None:
                used_keys &= scope
            report.keys_checked += len(used_keys)

            # 2. keys exist in every language
            for key in sorted(used_keys):
                for lang, table in locales.items():
                    if key not in table:
                        report.missing_keys.append(
                            ValidationIssue("MISSING_KEY", rel, 0, f"key '{key}' missing in {lang}")
                        )

            # 3. placeholders consistent across languages
            for key in sorted(used_keys):
                src_text = source.get(key)
                if src_text is None:
                    continue
                src_ph = set(PLACEHOLDER_RE.findall(src_text))
                for lang, table in locales.items():
                    tgt = table.get(key)
                    if tgt is None:
                        continue
                    if set(PLACEHOLDER_RE.findall(tgt)) != src_ph:
                        report.placeholder_mismatches.append(
                            ValidationIssue(
                                "PLACEHOLDER_MISMATCH",
                                rel,
                                0,
                                f"key '{key}': {lang} placeholders differ from {langs[0]}",
                            )
                        )

            # 4. residual: re-scan the rewritten file and compare candidate nodes exactly.
            #    A substring search would false-positive ("登录" inside an untouched
            #    console.error("登录失败")); only whole candidate nodes count.
            if replaced_texts and rel in replaced_texts:
                wanted = {t.strip() for t in replaced_texts[rel] if len(t.strip()) >= 2}
                remaining = {c.text.strip() for c in _rescan(path)}
                for needle in sorted(wanted & remaining):
                    report.residual_cjk.append(
                        ValidationIssue("RESIDUAL_CJK", rel, 0, f"still present: {needle[:80]}")
                    )

        report.passed = not (
            report.syntax_errors
            or report.missing_keys
            or report.placeholder_mismatches
            or report.residual_cjk
        )
        return report


class PathSandbox:
    """Confines every file operation to the task workspace (path-traversal guard)."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def resolve(self, rel: str) -> Path:
        candidate = (self.root / rel).resolve()
        if candidate != self.root and self.root not in candidate.parents:
            raise PermissionError(f"path escapes workspace: {rel}")
        return candidate

    def read(self, rel: str) -> str:
        return self.resolve(rel).read_text(encoding="utf-8")

    def write(self, rel: str, content: str) -> None:
        path = self.resolve(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
