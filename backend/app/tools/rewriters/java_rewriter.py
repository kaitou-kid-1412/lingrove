"""Deterministic rewriter for Java / Spring Boot sources.

  java_string             Result.fail("用户不存在")            -> Result.fail(I18nUtils.getMessage("k"))
  java_format_string      String.format("共 %d 条", n)          -> I18nUtils.getMessage("k", n)
  java_validation_message @NotBlank(message = "用户名不能为空")  -> @NotBlank(message = "{k}")
  java_annotation_string  never rewritten (API docs / config stay constants; classify as false)

The helper import is injected once per file after the `package` statement. Its fully
qualified name is configurable (`MigrationPlan.i18n_import`) because the utility class is
project-specific.
"""

from __future__ import annotations

import re
from pathlib import Path

from app.tools.rewriters.base import FileRewriteResult, RewriteDecision
from app.tools.scanners.base import Candidate
from app.tools.scanners.java_scanner import parse_java

DEFAULT_I18N_IMPORT = "import com.example.common.util.I18nUtils;"
HELPER_CALL_RE = re.compile(rb"I18nUtils\.getMessage\(")


class SpringRewriter:
    framework = "springboot"

    def __init__(self, i18n_import: str = DEFAULT_I18N_IMPORT) -> None:
        self.i18n_import = i18n_import.strip()

    # ------------------------------------------------------------------ rewrite
    def rewrite_file(
        self, path: Path, candidates: list[Candidate], decisions: list[RewriteDecision]
    ) -> FileRewriteResult:
        src = path.read_text(encoding="utf-8")
        result = FileRewriteResult(file=path.name, changed=False, replaced=0, original=src, rewritten=src)
        by_id = {d.candidate_id: d for d in decisions}
        targets = sorted((c for c in candidates if c.id in by_id), key=lambda x: x.start_byte, reverse=True)
        if not targets:
            return result

        data = src.encode("utf-8")
        edits: list[tuple[int, int, bytes]] = []
        for c in targets:
            d = by_id[c.id]
            key = d.i18n_key
            if c.kind == "java_string":
                edits.append((c.start_byte, c.end_byte, f'I18nUtils.getMessage("{key}")'.encode()))
            elif c.kind == "java_format_string":
                args = ", ".join(c.placeholder_exprs)
                call = f'I18nUtils.getMessage("{key}"' + (f", {args}" if args else "") + ")"
                edits.append((c.start_byte, c.end_byte, call.encode()))
            elif c.kind == "java_validation_message":
                # Annotation attributes must be compile-time constants: a `{key}` reference
                # resolved by Bean Validation against ValidationMessages*.properties.
                edits.append((c.start_byte, c.end_byte, f'"{{{key}}}"'.encode()))
            else:
                result.skipped.append(c.id)

        for start, end, new in edits:
            data = data[:start] + new + data[end:]
        result.replaced = len(edits)
        result.changed = result.replaced > 0
        if not result.changed:
            return result
        result.rewritten = self._inject_import(data).decode("utf-8")
        return result

    # ------------------------------------------------------------------ import
    def _inject_import(self, data: bytes) -> bytes:
        """Add the I18nUtils import to a file that now calls it but neither imports nor declares it."""
        if not self.i18n_import or not HELPER_CALL_RE.search(data):
            return data
        if "I18nUtils" in _imports(data) or _declares_helper(data):
            return data
        root = parse_java(data).root_node
        pkg = next((n for n in root.children if n.type == "package_declaration"), None)
        if pkg is not None and _same_package(pkg, data, self.i18n_import):
            return data  # helper lives in this file's package: no import needed
        if pkg is not None:
            at = pkg.end_byte
            # keep the package statement's own newline, then add the import on its own line
            nl = data.index(b"\n", at) + 1 if b"\n" in data[at : at + 2] else at
            return data[:nl] + b"\n" + self.i18n_import.encode() + b"\n" + data[nl:]
        return self.i18n_import.encode() + b"\n" + data

    # ------------------------------------------------------------------ apply
    def finalize(self, result: FileRewriteResult) -> str:
        return result.rewritten

    def apply(self, path: Path, result: FileRewriteResult) -> str:
        final = self.finalize(result)
        path.write_text(final, encoding="utf-8")
        return final


def _imports(data: bytes) -> str:
    root = parse_java(data).root_node
    return b"\n".join(
        data[n.start_byte : n.end_byte] for n in root.children if n.type == "import_declaration"
    ).decode("utf-8", errors="replace")


def _declares_helper(data: bytes) -> bool:
    return b"class I18nUtils" in data


def _same_package(pkg, data: bytes, import_line: str) -> bool:
    """True when `import a.b.I18nUtils;` refers to the file's own `package a.b;`."""
    m = re.match(r"import\s+([\w.]+)\.I18nUtils", import_line)
    if not m:
        return False
    own = data[pkg.start_byte : pkg.end_byte].decode("utf-8", errors="replace")
    return f"package {m.group(1)};" in own
