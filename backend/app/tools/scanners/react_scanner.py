"""Deterministic AST scanner for React / TSX / TS / JS sources (tree-sitter).

Extracts every CJK-bearing text site with exact byte offsets and enough context for the
LLM to judge whether it is user-facing. The scanner never guesses — it only finds and locates.

Candidate kinds
  * jsx_text        -> <span>用户名</span>            rewrite: <span>{t('k')}</span>
  * jsx_string      -> title="提示"  (JSX attribute)   rewrite: title={t('k')}
  * jsx_expression  -> aria-label={`共${n}条`}         rewrite: aria-label={t('k', {n})}
  * string          -> const s = "普通字符串"          rewrite: const s = t('k')
  * jsx_expr_string -> {cond ? "是" : "否"}            rewrite: {cond ? t('k') : t('k')}
  * template        -> `hello ${a} 世界`               rewrite: t('k', {a})
  * comment         -> // 注释                        never rewritten (classified negative)
"""

from __future__ import annotations

import re
from pathlib import Path

import tree_sitter_javascript
import tree_sitter_typescript
from tree_sitter import Language, Parser

from app.tools.scanners.base import (
    CJK_RE,
    Candidate,
    context_lines,
    iter_source_files,
    line_of,
    normalize_placeholder,
    stable_id,
)

__all__ = ["Candidate", "ReactScanner", "NON_TEXT_JSX_ATTRS", "SOURCE_EXTENSIONS"]
# JSX attributes that carry identifiers / styling, not human text.
NON_TEXT_JSX_ATTRS = {
    "className",
    "id",
    "key",
    "htmlFor",
    "src",
    "href",
    "type",
    "name",
    "value",
    "rel",
    "target",
    "style",
    "data-testid",
    "role",
    "width",
    "height",
    "viewBox",
    "fill",
    "stroke",
    "d",
    "path",
    "to",
    "as",
    "lang",
    "dir",
    "tabIndex",
    "variant",
    "size",
    "color",
}

SOURCE_EXTENSIONS = {".tsx", ".ts", ".jsx", ".js"}

_PARSERS: dict[str, Parser] = {}


def _get_parser(ext: str) -> Parser:
    if ext not in _PARSERS:
        lang = (
            Language(tree_sitter_typescript.language_tsx())
            if ext == ".tsx"
            else Language(tree_sitter_typescript.language_typescript())
            if ext == ".ts"
            else Language(tree_sitter_javascript.language())
        )
        _PARSERS[ext] = Parser(lang)
    return _PARSERS[ext]


def _norm_template(src: bytes, node) -> tuple[str, list[str], list[str]]:
    """Rebuild a template string's literal shape: `共${n}条` -> `共{{n}}条`.

    Returns (template, placeholder_idents, original_expressions) so the rewriter can emit
    `{ n: n }` (or `{ total: filtered.length }` for non-identifier expressions).
    """
    parts: list[str] = []
    names: list[str] = []
    exprs: list[str] = []
    for child in node.children:
        if child.type == "string_fragment":
            parts.append(src[child.start_byte : child.end_byte].decode("utf-8"))
        elif child.type == "template_substitution":
            inner = ""
            if child.named_child_count:
                c = child.named_children[0]
                inner = src[c.start_byte : c.end_byte].decode("utf-8")
            ident = normalize_placeholder(inner)
            names.append(ident)
            exprs.append(inner)
            parts.append("{{" + ident + "}}")
    return "".join(parts), names, exprs


def _func_name(node, src: bytes) -> str:
    if node.type in {"function_declaration", "method_definition"}:
        c = node.child_by_field_name("name")
        if c is not None:
            return src[c.start_byte : c.end_byte].decode()
        for child in node.children:
            if child.type == "property_identifier":
                return src[child.start_byte : child.end_byte].decode()
        return ""
    parent = node.parent
    if parent is not None and parent.type == "variable_declarator":
        c = parent.child_by_field_name("name")
        return src[c.start_byte : c.end_byte].decode() if c is not None else ""
    return ""


def _scope_of(node, src: bytes) -> str:
    """Where does this site live: component (hook available) / class / module.

    * component: inside an uppercase React component; `const { t } = useTranslation()` is in
      scope (including nested callbacks/closures inside that component).
    * class: inside a class component; hooks are illegal, an i18next instance is required.
    * module: module-level constants or plain helper functions; no React context at all, so
      an imported i18n instance is the only correct target.
    """
    names: list[str] = []
    in_class = False
    current = node.parent
    while current is not None:
        if current.type in {"class_declaration", "class_body"}:
            in_class = True
        function_like = {
            "function_declaration",
            "function_expression",
            "arrow_function",
            "method_definition",
        }
        if current.type in function_like:
            name = _func_name(current, src)
            if name:
                names.append(name)
        current = current.parent
    if in_class:
        return "class"
    if any(name[:1].isupper() for name in names):
        return "component"
    return "module"


def _enclosing_name(node, src: bytes) -> str:
    """Walk up to the nearest function / arrow / component and return a readable name."""
    n = node
    while n is not None:
        if n.type in {"function_declaration", "function_signature", "method_definition"}:
            c = n.child_by_field_name("name")
            if c:
                return src[c.start_byte : c.end_byte].decode()
        if n.type == "variable_declarator":
            c = n.child_by_field_name("name")
            if c:
                return src[c.start_byte : c.end_byte].decode()
        if n.type == "class_declaration":
            c = n.child_by_field_name("name")
            if c:
                return src[c.start_byte : c.end_byte].decode()
        n = n.parent
    return ""


class ReactScanner:
    framework = "react"

    def scan_file(self, path: Path, rel_path: str | None = None) -> list[Candidate]:
        try:
            src = path.read_bytes()
        except OSError:
            return []
        rel = rel_path or path.name
        ext = path.suffix.lower()
        if ext not in SOURCE_EXTENSIONS or not CJK_RE.search(src.decode("utf-8", errors="ignore")):
            return []
        parser = _get_parser(ext)
        tree = parser.parse(src)
        source_text = src.decode("utf-8", errors="replace")
        out: list[Candidate] = []

        def add(
            self_kind: str,
            node,
            text: str,
            *,
            quote: str = "",
            attr: str = "",
            template: str = "",
            placeholders: list[str] | None = None,
            placeholder_exprs: list[str] | None = None,
        ):
            s, e = node.start_byte, node.end_byte
            out.append(
                Candidate(
                    id=stable_id(rel, s, e, text),
                    file=rel,
                    kind=self_kind,
                    node_type=node.type,
                    text=text,
                    start_byte=s,
                    end_byte=e,
                    line=node.start_point[0] + 1,
                    col=node.start_point[1],
                    quote=quote,
                    attr_name=attr,
                    template=template,
                    placeholders=placeholders or [],
                    placeholder_exprs=placeholder_exprs or [],
                    context=context_lines(source_text, node.start_point[0]),
                    line_code=line_of(source_text, node.start_point[0]),
                    enclosing=_enclosing_name(node, src),
                    scope=_scope_of(node, src),
                )
            )

        def walk(node, attr_hint: str = "", in_jsx_expr: bool = False):
            t = node.type
            if t == "comment":
                txt = src[node.start_byte : node.end_byte].decode("utf-8", errors="replace")
                if CJK_RE.search(txt):
                    add("comment", node, txt)
                return
            if t == "jsx_text":
                raw = src[node.start_byte : node.end_byte].decode("utf-8", errors="replace")
                if CJK_RE.search(raw):
                    add("jsx_text", node, raw)
                return
            if t == "jsx_attribute":
                # The attribute name is the first named child (no stable field name across
                # tree-sitter-typescript versions, so do not rely on child_by_field_name).
                name_node = next(
                    (c for c in node.named_children if c.type == "property_identifier"),
                    None,
                )
                attr = src[name_node.start_byte : name_node.end_byte].decode() if name_node else ""
                if (
                    attr in NON_TEXT_JSX_ATTRS
                    or attr.startswith("data-")
                    or attr.startswith("aria-")
                    and attr == "aria-hidden"
                ):
                    return  # identifiers / styling / test hooks are never user copy
                for c in node.children:
                    walk(c, attr)
                return
            if t == "string":
                # string -> (quote, string_fragment*, quote). Only the fragment is the payload.
                frag = next((c for c in node.children if c.type == "string_fragment"), None)
                if frag is not None:
                    txt = src[frag.start_byte : frag.end_byte].decode("utf-8", errors="replace")
                    if CJK_RE.search(txt):
                        if attr_hint:
                            add("jsx_string", frag, txt, quote='"', attr=attr_hint)
                        elif in_jsx_expr:
                            # `cond ? "是" : "否"` -> the quotes go too: cond ? t('k') : t('k')
                            add(
                                "jsx_expr_string",
                                frag,
                                txt,
                                quote=src[node.start_byte : node.start_byte + 1].decode(),
                            )
                        else:
                            q = src[node.start_byte : node.start_byte + 1].decode()
                            add("string", frag, txt, quote=q)
                return
            if t == "template_string":
                raw = src[node.start_byte : node.end_byte].decode("utf-8", errors="replace")
                if CJK_RE.search(raw):
                    tmpl, names, exprs = _norm_template(src, node)
                    kind = "jsx_expression" if attr_hint else "template"
                    if in_jsx_expr and not attr_hint:
                        kind = "template"  # `{ `共${n}条` }` -> { t('k', { n }) } (same shape)
                    add(
                        kind,
                        node,
                        raw,
                        attr=attr_hint,
                        template=tmpl,
                        placeholders=names,
                        placeholder_exprs=exprs,
                    )
                return
            if t == "jsx_expression" and not attr_hint:
                # `{ cond ? "a" : "b" }` — string literals inside must lose their quotes.
                for c in node.children:
                    walk(c, attr_hint, in_jsx_expr=True)
                return
            for c in node.children:
                walk(c, attr_hint, in_jsx_expr)

        walk(tree.root_node)
        self._merge_jsx_interpolations(tree.root_node, src, source_text, rel, out)
        return out

    @staticmethod
    def _merge_jsx_interpolations(root, src: bytes, source_text: str, rel: str, out: list[Candidate]) -> None:
        """Merge "text {expr} text" sibling sequences into one interpolated candidate.

        JSX splits `<p>共 {count} 条记录</p>` into two jsx_text nodes around a jsx_expression.
        Rewriting the two text nodes separately produces `{t('a')}{count}{t('b')}` with two
        fragment keys, which is poor i18n and loses word order in other languages. We therefore
        emit ONE candidate spanning the whole run with a normalised template
        (`共 {{count}} 条记录`) so the translator sees the complete sentence.
        Expression containers that contain their own CJK literals (ternaries etc.) are left to
        the existing per-string handling and are never merged.
        """
        def walk_nodes(node):
            yield node
            for child in node.children:
                yield from walk_nodes(child)

        for element in walk_nodes(root):
            if element.type != "jsx_element":
                continue
            run_types = {"jsx_text", "jsx_expression"}
            children = [child for child in element.named_children if child.type in run_types]
            if not children:
                continue
            groups: list[list] = []
            current: list = []
            for child in element.named_children:
                if child.type in {"jsx_text", "jsx_expression"}:
                    current.append(child)
                elif current:
                    groups.append(current)
                    current = []
            if current:
                groups.append(current)

            for group in groups:
                texts = [child for child in group if child.type == "jsx_text"]
                exprs = [child for child in group if child.type == "jsx_expression"]
                if not texts or not exprs:
                    continue
                text_parts = [
                    src[child.start_byte : child.end_byte].decode("utf-8", "replace")
                    for child in texts
                ]
                if not any(CJK_RE.search(part) for part in text_parts):
                    continue
                expr_parts: list[str] = []
                exprs_ok = True
                for child in exprs:
                    raw_expr = src[child.start_byte : child.end_byte].decode("utf-8", "replace")
                    braced = raw_expr.startswith("{") and raw_expr.endswith("}")
                    inner = raw_expr[1:-1] if braced else raw_expr
                    if CJK_RE.search(raw_expr):
                        exprs_ok = False
                        break
                    expr_parts.append(inner.strip())
                if not exprs_ok or not all(expr_parts):
                    continue
                # Build "text {{expr}} text" preserving whitespace between parts.
                template_parts: list[str] = []
                placeholders: list[str] = []
                exprs_raw: list[str] = []
                by_start = sorted(group, key=lambda child: child.start_byte)
                expr_iter = iter(expr_parts)
                for child in by_start:
                    if child.type == "jsx_text":
                        raw_text = src[child.start_byte : child.end_byte].decode("utf-8", "replace")
                        template_parts.append(raw_text)
                    else:
                        expr = next(expr_iter)
                        ident = normalize_placeholder(expr)
                        placeholders.append(ident)
                        exprs_raw.append(expr)
                        template_parts.append("{{" + ident + "}}")
                template = re.sub(r"[ \t]*\n[ \t]*", " ", "".join(template_parts))
                template = re.sub(r"\s+", " ", template).strip()
                if not template:
                    continue
                first = by_start[0]
                last = by_start[-1]
                out[:] = [
                    c
                    for c in out
                    if not (
                        c.file == rel
                        and c.start_byte >= first.start_byte
                        and c.end_byte <= last.end_byte
                    )
                ]
                out.append(
                    Candidate(
                        id=stable_id(rel, first.start_byte, last.end_byte, template),
                        file=rel,
                        kind="jsx_interpolated",
                        node_type="jsx_interpolated",
                        text=template,
                        start_byte=first.start_byte,
                        end_byte=last.end_byte,
                        line=first.start_point[0] + 1,
                        col=first.start_point[1],
                        template=template,
                        placeholders=placeholders,
                        placeholder_exprs=exprs_raw,
                        context=context_lines(source_text, first.start_point[0]),
                        line_code=line_of(source_text, first.start_point[0]),
                        enclosing=_enclosing_name(first, src),
                        scope=_scope_of(first, src),
                    )
                )

    def scan_repo(self, root: Path, *, include: list[str] | None = None) -> list[Candidate]:
        results: list[Candidate] = []
        for path, rel in iter_source_files(root, SOURCE_EXTENSIONS, include):
            results.extend(self.scan_file(path, rel))
        return results
