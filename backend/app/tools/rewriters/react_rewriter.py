"""Deterministic AST rewriter for React / TSX.

Rewrites ONLY the byte ranges the classifier approved, back-to-front so earlier offsets stay
valid. The LLM never emits file contents here — it only decided *which* sites and *which key*.
Everything below is pure text surgery, and the result is re-parsed by the validator.

Per-kind rewrite
  jsx_text        <span>保存</span>             -> <span>{t('k')}</span>
  jsx_string      title="提示"                 -> title={t('k')}
  jsx_expr_string {cond ? "是" : "否"}           -> {cond ? t('k') : t('k')}
  jsx_expression  aria-label={`共${n}条`}       -> aria-label={t('k', { n })}
  string          const s = "普通"             -> const s = t('k')
  template        `hello ${a} 世界`            -> t('k', { a })
"""

from __future__ import annotations

import re
from pathlib import Path

import tree_sitter_javascript
import tree_sitter_typescript
from tree_sitter import Language, Parser

from app.tools.rewriters.base import FileRewriteResult, RewriteDecision, args_for
from app.tools.scanners import Candidate

USE_TRANSLATION_IMPORT = "import { useTranslation } from 'react-i18next';"
HOOK_LINE = "const { t } = useTranslation();"


_PARSERS: dict[str, Parser] = {}


def _parser_for(path: Path) -> Parser:
    ext = path.suffix.lower()
    if ext not in _PARSERS:
        if ext == ".tsx":
            lang = Language(tree_sitter_typescript.language_tsx())
        elif ext == ".ts":
            lang = Language(tree_sitter_typescript.language_typescript())
        else:
            lang = Language(tree_sitter_javascript.language())
        _PARSERS[ext] = Parser(lang)
    return _PARSERS[ext]


class ReactRewriter:
    framework = "react"

    def __init__(self, i18n_instance_import: str = "") -> None:
        # Import line for module/class-scope sites, e.g. `import i18n from "@/i18n";`.
        # When absent, those sites are skipped (never emit an undefined `t` reference).
        self.i18n_instance_import = i18n_instance_import.strip()

    # ------------------------------------------------------------------ rewrite
    def rewrite_file(
        self, path: Path, candidates: list[Candidate], decisions: list[RewriteDecision]
    ) -> FileRewriteResult:
        src = path.read_text(encoding="utf-8")
        result = FileRewriteResult(
            file=path.name,
            changed=False,
            replaced=0,
            original=src,
            rewritten=src,
            hook_targets=[],
            needs_import=False,
        )
        by_id = {d.candidate_id: d for d in decisions}
        targets = [c for c in candidates if c.id in by_id]
        if not targets:
            return result

        data = src.encode("utf-8")
        edits: list[tuple[int, int, bytes]] = []
        for c in sorted(targets, key=lambda x: x.start_byte, reverse=True):
            d = by_id[c.id]
            key = d.i18n_key
            args = args_for(d.placeholders or c.placeholders, c.placeholder_exprs)
            scope = getattr(c, "scope", "") or "module"
            if scope in {"module", "class"}:
                if not self.i18n_instance_import:
                    # No importable i18next instance: rewriting would produce an undefined
                    # `t`/`i18n` reference. Skip deterministically and report it.
                    result.skipped.append(c.id)
                    continue
                call = f"i18n.t('{key}'{args})"
                result.instance_import = self.i18n_instance_import
            else:
                call = f"t('{key}'{args})"

            if c.kind in {"jsx_text", "jsx_interpolated"}:
                edits.append((c.start_byte, c.end_byte, f"{{{call}}}".encode()))
            elif c.kind == "jsx_string":
                # Swap the whole quoted value, quotes included: "提示" -> {t('k')}
                edits.append((c.start_byte - 1, c.end_byte + 1, f"{{{call}}}".encode()))
            elif c.kind == "jsx_expr_string":
                # Inside a JSX expression container the braces already exist: "是" -> t('k')
                edits.append((c.start_byte - 1, c.end_byte + 1, call.encode()))
            elif c.kind == "jsx_expression":
                # Candidate spans the inner template_string only; the JSX `{ }` wrapper stays.
                edits.append((c.start_byte, c.end_byte, call.encode()))
            elif c.kind == "string":
                # The candidate is the string_fragment; the enclosing quotes go too:
                # setError("请输入") -> setError(t('k')). Never "t('k')" as a literal.
                q = c.quote or '"'
                edits.append((c.start_byte - len(q), c.end_byte + len(q), call.encode()))
            elif c.kind == "template":
                edits.append((c.start_byte, c.end_byte, call.encode()))
            else:
                result.skipped.append(c.id)
                continue

        for start, end, new in edits:
            data = data[:start] + new + data[end:]

        result.replaced = len(edits)
        result.changed = result.replaced > 0
        if not result.changed:
            return result

        rewritten = data.decode("utf-8")
        rewritten, result.hook_targets = self._find_hook_targets(rewritten, path)
        result.needs_import = bool(result.hook_targets)
        result.rewritten = rewritten
        return result

    # ------------------------------------------------------------------ hook discovery
    def _find_hook_targets(self, content: str, path: Path) -> tuple[str, list[int]]:
        """Return (content, offsets) where the hook must still be inserted.

        A target is the body of a React component (uppercase-named arrow / function) that
        contains a `t(` call site but no `useTranslation` call of its own. Offsets point just
        after the body's opening `{`.

        Expression-bodied arrows (`const Foo = () => (<div/>)`) have no block to host a hook,
        so they are converted in-place to a block body that already contains the hook; they
        therefore do not appear in the returned offsets.
        """
        parser = _parser_for(path)
        src = content.encode("utf-8")
        tree = parser.parse(src)
        targets: list[int] = []
        blockify: list[tuple[int, int, int]] = []  # (body_start, body_end, indent_of_arrow_line)

        for node in self._walk(tree.root_node):
            if node.type not in {"arrow_function", "function_declaration", "function_expression"}:
                continue
            name = self._function_name(node, src)
            if not name or not name[0].isupper():
                continue
            body = node.child_by_field_name("body")
            if body is None:
                continue
            body_src = src[body.start_byte : body.end_byte]
            if not re.search(rb"(?<![\w$.])t\(", body_src):
                continue
            if b"useTranslation" in body_src:
                continue
            # Indentation of the line the arrow/function starts on (its first non-space column).
            line_start = src.rfind(b"\n", 0, node.start_byte) + 1
            line = src[line_start : src.find(b"\n", node.start_byte)]
            indent = len(line) - len(line.lstrip())
            if body.type == "statement_block":
                targets.append(body.start_byte + 1)
            else:
                # Expression body. The WHOLE body span is replaced (so wrapping parens go
                # away), while the text we keep is the inner expression when the body is
                # `( expr )`, avoiding `return (( ... ))`.
                text_start, text_end = body.start_byte, body.end_byte
                if body.type == "parenthesized_expression" and body.named_child_count == 1:
                    inner = body.named_children[0]
                    text_start, text_end = inner.start_byte, inner.end_byte
                blockify.append((body.start_byte, body.end_byte, text_start, text_end, indent))

        if blockify:
            content, targets = self._blockify(content, blockify, targets)
        return content, sorted(targets)

    @staticmethod
    def _walk(node):
        stack = [node]
        while stack:
            n = stack.pop()
            yield n
            stack.extend(reversed(n.children))

    @staticmethod
    def _function_name(node, src: bytes) -> str:
        if node.type == "function_declaration":
            c = node.child_by_field_name("name")
            return src[c.start_byte : c.end_byte].decode() if c else ""
        # arrow assigned to a variable: const Foo = (...) => {}
        parent = node.parent
        if parent is not None and parent.type == "variable_declarator":
            c = parent.child_by_field_name("name")
            return src[c.start_byte : c.end_byte].decode() if c else ""
        return ""

    def _blockify(
        self,
        content: str,
        spans: list[tuple[int, int, int, int, int]],
        targets: list[int],
    ) -> tuple[str, list[int]]:
        """Convert `=> (expr)` to `=> { const { t } = useTranslation(); return expr; }`.

        Each span is (body_start, body_end, text_start, text_end, indent). Spans are applied
        back-to-front; `targets` offsets after each span are shifted.
        """
        data = content.encode("utf-8")
        for start, end, ts, te, indent in sorted(spans, reverse=True):
            # Re-indent by shifting every line uniformly: base indent of the first meaningful
            # line becomes pad + 4, so relative indentation inside the JSX is preserved.
            raw_lines = data[ts:te].decode("utf-8").strip("\n").split("\n")
            meaningful = [ln for ln in raw_lines if ln.strip()]
            # The first line starts at the node, so it has lost its leading whitespace; derive
            # the base indent from the remaining lines instead.
            rest = meaningful[1:] if len(meaningful) > 1 else meaningful
            base = min((len(ln) - len(ln.lstrip()) for ln in rest), default=0)
            pad = " " * indent
            target_base = indent + 4
            shifted: list[str] = []
            for ln in raw_lines:
                if not ln.strip():
                    shifted.append("")
                    continue
                cur = len(ln) - len(ln.lstrip())
                shifted.append(" " * (target_base + max(cur - base, 0)) + ln.lstrip())
            replacement = (
                "{\n"
                + pad
                + "  "
                + HOOK_LINE
                + "\n"
                + pad
                + "  return (\n"
                + "\n".join(shifted)
                + "\n"
                + pad
                + "  );\n"
                + pad
                + "}"
            )
            replacement_b = replacement.encode("utf-8")
            data = data[:start] + replacement_b + data[end:]
            # The blockified body already contains its hook, so it is NOT added to targets.
            delta = len(replacement_b) - (end - start)
            targets = [t + delta if t >= end else t for t in targets]
        return data.decode("utf-8"), targets

    # ------------------------------------------------------------------ imports & hooks
    def finalize(self, result: FileRewriteResult) -> str:
        """Insert hooks (back-to-front) and the react-i18next import into rewritten content."""
        data = result.rewritten.encode("utf-8")
        for offset in sorted(set(result.hook_targets), reverse=True):
            # Put the hook on its own line right after `{`, then make sure the code that
            # followed still starts on a fresh line.
            following = data[offset : offset + 1]
            indent = _indent_at(data, offset) or b"  "
            data = (
                data[:offset]
                + b"\n"
                + indent
                + HOOK_LINE.encode()
                + (b"" if following == b"\n" else b"\n" + indent)
                + data[offset:]
            )
        content = data.decode("utf-8")
        # Module/class-scope sites use the imported i18next instance instead of the hook.
        if result.instance_import and result.instance_import not in content:
            lines = content.split("\n")
            last_import = max((i for i, ln in enumerate(lines) if ln.startswith("import ")), default=-1)
            lines.insert(last_import + 1, result.instance_import)
            content = "\n".join(lines)
        # Any use of the hook (inserted here or by blockify) requires the import.
        if "useTranslation" in content and "react-i18next" not in content:
            lines = content.split("\n")
            last_import = max((i for i, ln in enumerate(lines) if ln.startswith("import ")), default=-1)
            lines.insert(last_import + 1, USE_TRANSLATION_IMPORT)
            content = "\n".join(lines)
        return content

    def apply(self, path: Path, result: FileRewriteResult) -> str:
        final = self.finalize(result)
        path.write_text(final, encoding="utf-8")
        return final


def _indent_at(data: bytes, offset: int) -> bytes:
    """Leading whitespace for the hook line inserted at `offset` (just after a body `{`).

    When the `{` is at the end of a statement line (`const Foo = () => {`), the hook is
    indented line-indent + 2. When the `{` sits alone on its line, the hook uses that indent.
    """
    line_start = data.rfind(b"\n", 0, offset) + 1
    line = data[line_start:offset]
    if not line.strip():
        return line
    base = len(line) - len(line.lstrip())
    return b" " * (base + 2)
