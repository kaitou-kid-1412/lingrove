"""Deterministic AST scanner for Vue Single-File Components (.vue).

An SFC is parsed once with the HTML grammar, which models the file exactly as Vue needs it:
`<template>` is an element tree (text nodes, attributes), `<script>` is a `script_element`
whose `raw_text` is then parsed with the TypeScript/JavaScript grammar, `<style>` is ignored.

Candidate kinds (all offsets are byte offsets into the original .vue file)
  * vue_text              <span>暂无数据</span>                  -> {{ $t('k') }}
  * vue_text (interp)     <span>共 {{ total }} 条</span>         -> {{ $t('k', { total }) }}
  * vue_attr              <input placeholder="请输入用户名">      -> :placeholder="$t('k')"
  * vue_bind_string       :title="cond ? '是' : '否'"             -> :title="cond ? $t('a') : $t('b')"
  * vue_mustache_string   {{ status === 'ok' ? '正常' : '异常' }} -> {{ status === 'ok' ? $t('a') : $t('b') }}
  * vue_script_string     const label = "标签";                 -> const label = t('k');
  * vue_script_template   `共${n}条`                            -> t('k', { n })
  * vue_module_string     export const TITLE = "标题";           -> i18n.global.t('k')
  * vue_module_template   export const MSG = `共${n}条`;         -> i18n.global.t('k', { n })
  * comment               <!-- 注释 --> / // 注释               never rewritten (negative)

A Vue project also keeps user copy in plain TS/JS modules (utils, stores, route meta, request
interceptors). Those files have no component instance, so neither `$t` nor `this.$t` exists:
the only deterministic option is the global instance, `i18n.global.t(...)`, which means the
rewriter must also import the app's i18n instance into that module.

`scope` tells the rewriter which translation function is valid at the site:
  template -> `$t`, setup -> `t` (useI18n injected), options -> `this.$t`, module -> skipped.
"""

from __future__ import annotations

import re
from pathlib import Path

import tree_sitter_html
import tree_sitter_javascript
import tree_sitter_typescript
from tree_sitter import Language, Parser

from app.tools.scanners.base import (
    CJK_RE,
    Candidate,
    context_lines,
    has_cjk,
    iter_source_files,
    line_of,
    normalize_placeholder,
    stable_id,
)

# .vue = component; .ts/.js = plain modules (utils, stores, router) that also hold user copy.
SOURCE_EXTENSIONS = {".vue", ".ts", ".tsx", ".js", ".jsx", ".mts", ".mjs"}
# Attributes that carry identifiers / styling / control flow, never human copy.
NON_TEXT_ATTRS = {
    "class",
    "id",
    "style",
    "key",
    "ref",
    "src",
    "href",
    "to",
    "type",
    "name",
    "value",
    "size",
    "color",
    "icon",
    "width",
    "height",
    "span",
    "offset",
    "prop",
    "for",
    "model-value",
    "modelValue",
    "path",
    "route",
    "tag",
    "component",
    "is",
    "index",
    "tabindex",
}
MUSTACHE_RE = re.compile(rb"\{\{(.*?)\}\}", re.DOTALL)

_HTML_PARSER: Parser | None = None
_JS_PARSERS: dict[str, Parser] = {}


def _html_parser() -> Parser:
    global _HTML_PARSER
    if _HTML_PARSER is None:
        _HTML_PARSER = Parser(Language(tree_sitter_html.language()))
    return _HTML_PARSER


def _script_parser(lang: str) -> Parser:
    if lang not in _JS_PARSERS:
        if lang == "ts":
            _JS_PARSERS[lang] = Parser(Language(tree_sitter_typescript.language_typescript()))
        else:
            _JS_PARSERS[lang] = Parser(Language(tree_sitter_javascript.language()))
    return _JS_PARSERS[lang]


def parse_sfc(src: bytes):
    return _html_parser().parse(src)


def _attr_of(tag_node, src: bytes) -> dict[str, str]:
    """name -> raw value ("" for bare attributes such as `setup`) for a start_tag.

    The HTML grammar exposes no field names on `attribute` nodes in this version, so the
    children are addressed by node type instead of `child_by_field_name`.
    """
    out: dict[str, str] = {}
    for c in tag_node.children:
        if c.type != "attribute":
            continue
        name_node = next((x for x in c.named_children if x.type == "attribute_name"), None)
        if name_node is None:
            continue
        name = src[name_node.start_byte : name_node.end_byte].decode()
        val = next((x for x in c.named_children if x.type == "quoted_attribute_value"), None)
        if val is not None and val.named_child_count:
            v = val.named_children[0]  # attribute_value
            out[name] = src[v.start_byte : v.end_byte].decode()
        else:
            out[name] = ""
    return out


def _tag_name(node, src: bytes) -> str:
    for c in node.children:
        if c.type in {"start_tag", "self_closing_tag"}:
            t = next((x for x in c.children if x.type == "tag_name"), None)
            if t is not None:
                return src[t.start_byte : t.end_byte].decode()
    return ""


def _enclosing_element(node, src: bytes) -> str:
    n = node.parent
    while n is not None:
        if n.type == "element":
            return f"<{_tag_name(n, src)}>"
        n = n.parent
    return ""


def _enclosing_function(node, src: bytes) -> str:
    n = node
    while n is not None:
        if n.type in {"function_declaration", "method_definition", "function_expression"}:
            c = n.child_by_field_name("name")
            if c is not None:
                return src[c.start_byte : c.end_byte].decode()
        if n.type == "arrow_function":
            p = n.parent
            if p is not None and p.type == "variable_declarator":
                c = p.child_by_field_name("name")
                if c is not None:
                    return src[c.start_byte : c.end_byte].decode()
        if n.type == "property_identifier" and n.parent is not None and n.parent.type == "pair":
            return src[n.start_byte : n.end_byte].decode()
        n = n.parent
    return ""


def _inside_import(node) -> bool:
    n = node
    while n is not None:
        if n.type in {"import_statement", "import_alias", "import_clause"}:
            return True
        n = n.parent
    return False


def _inside_export_default(node) -> bool:
    """True when the node sits inside `export default { ... }` / `export default defineComponent(...)`.

    Only a *default* export is the component options object; named exports such as
    `export const X = "..."` are module scope (no `this`), and must not be treated as options.
    """
    n = node
    while n is not None:
        if n.type == "export_statement":
            return any(c.type == "default" for c in n.children)
        n = n.parent
    return False


def _iter_string_literals(root):
    """Yield (string_fragment_node, "") and (template_string_node, "") for a JS/TS tree.

    For a plain string the fragment is yielded; its `.parent` is the `string` node with quotes.
    """
    stack = [root]
    while stack:
        n = stack.pop()
        if n.type == "comment":
            continue
        if n.type == "string":
            frag = next((c for c in n.children if c.type == "string_fragment"), None)
            if frag is not None:
                yield frag, ""
            continue
        if n.type == "template_string":
            yield n, ""
            continue
        stack.extend(reversed(n.children))


def _quote_of(string_node, data: bytes) -> str:
    return data[string_node.start_byte : string_node.start_byte + 1].decode()


_TEST_CALLEES = {"describe", "it", "test", "expect", "assert", "toEqual", "toBe", "toMatch"}


def _callee_name(node) -> str:
    """Name of a call's callee: `f` for f(...), `toBe` for expect(x).toBe(...)."""
    fn = node.child_by_field_name("function")
    if fn is None:
        return ""
    if fn.type == "member_expression":
        prop = fn.child_by_field_name("property")
        return prop.text.decode("utf-8", "replace") if prop is not None else ""
    return fn.text.decode("utf-8", "replace")


def _inside_test_call(node) -> bool:
    """True for strings used as test descriptions / assertion operands (never user copy).

    Walks up through the enclosing calls: `toBe` / `toEqual` / `describe` / `it` / `test`
    anywhere above the literal means it is test copy, not product copy.
    """
    n = node
    while n is not None:
        if n.type == "call_expression" and _callee_name(n) in _TEST_CALLEES:
            return True
        if n.type in {"function_declaration", "method_definition", "class_declaration"}:
            return False
        n = n.parent
    return False


def _norm_template(data: bytes, node) -> tuple[str, list[str], list[str]]:
    """Rebuild a template literal's shape: `共${n}条` -> `共{{n}}条`.

    Returns (template, placeholder_idents, original_expressions).
    """
    parts: list[str] = []
    names: list[str] = []
    exprs: list[str] = []
    for child in node.children:
        if child.type == "string_fragment":
            parts.append(data[child.start_byte : child.end_byte].decode("utf-8"))
        elif child.type == "template_substitution":
            inner = ""
            if child.named_child_count:
                c = child.named_children[0]
                inner = data[c.start_byte : c.end_byte].decode("utf-8")
            ident = normalize_placeholder(inner)
            names.append(ident)
            exprs.append(inner)
            parts.append("{{" + ident + "}}")
    return "".join(parts), names, exprs


class VueScanner:
    framework = "vue"

    # ------------------------------------------------------------------ public
    def scan_file(self, path: Path, rel_path: str | None = None) -> list[Candidate]:
        try:
            src = path.read_bytes()
        except OSError:
            return []
        rel = rel_path or path.name
        if path.suffix.lower() not in SOURCE_EXTENSIONS or not CJK_RE.search(
            src.decode("utf-8", errors="ignore")
        ):
            return []
        text = src.decode("utf-8", errors="replace")
        if path.suffix.lower() != ".vue":
            return self._scan_module_file(path, src, text, rel)
        tree = parse_sfc(src)
        out: list[Candidate] = []

        def add(kind: str, node, span: tuple[int, int], text_value: str, **kw) -> None:
            s, e = span
            line_idx = _line_index(src, s)
            out.append(
                Candidate(
                    id=stable_id(rel, s, e, text_value),
                    file=rel,
                    kind=kind,
                    node_type=node.type,
                    text=text_value,
                    start_byte=s,
                    end_byte=e,
                    line=line_idx + 1,
                    col=s - (src.rfind(b"\n", 0, s) + 1),
                    context=context_lines(text, line_idx),
                    line_code=line_of(text, line_idx),
                    **kw,
                )
            )

        for top in tree.root_node.children:
            if top.type == "script_element":
                self._scan_script(top, src, rel, add)
            elif top.type == "style_element":
                continue  # CSS is never user copy; `content:` pseudo-text is out of scope
            elif top.type == "comment":
                self._add_comment(top, src, rel, add)
            else:
                self._scan_template(top, src, rel, add)
        return out

    def scan_repo(self, root: Path, *, include: list[str] | None = None) -> list[Candidate]:
        out: list[Candidate] = []
        for path, rel in iter_source_files(root, SOURCE_EXTENSIONS, include):
            out.extend(self.scan_file(path, rel))
        return out

    # ------------------------------------------------------------------ plain modules
    def _scan_module_file(self, path: Path, src: bytes, text: str, rel: str) -> list[Candidate]:
        """Scan a `.ts`/`.js` module: user copy here can only be reached via `i18n.global.t`."""
        lang = "ts" if path.suffix.lower() in {".ts", ".tsx", ".mts"} else "js"
        out: list[Candidate] = []
        tree = _script_parser(lang).parse(src)

        def add(kind: str, node, span: tuple[int, int], value: str, **kw) -> None:
            s_, e_ = span
            line_idx = src.count(b"\n", 0, s_)
            out.append(
                Candidate(
                    id=stable_id(rel, s_, e_, value),
                    file=rel,
                    kind=kind,
                    node_type=node.type,
                    text=value,
                    start_byte=s_,
                    end_byte=e_,
                    line=line_idx + 1,
                    col=s_ - (src.rfind(b"\n", 0, s_) + 1),
                    context=context_lines(text, line_idx),
                    line_code=line_of(text, line_idx),
                    **kw,
                )
            )

        stack = [tree.root_node]
        while stack:
            n = stack.pop()
            if n.type == "comment":
                txt = src[n.start_byte : n.end_byte].decode("utf-8", errors="replace")
                if has_cjk(txt):
                    add("comment", n, (n.start_byte, n.end_byte), txt, enclosing="module", scope="module")
                continue
            if n.type == "string":
                frag = next((c for c in n.children if c.type == "string_fragment"), None)
                if frag is not None and not _inside_import(frag) and not _inside_test_call(frag):
                    txt = src[frag.start_byte : frag.end_byte].decode("utf-8", errors="replace")
                    if has_cjk(txt):
                        add(
                            "vue_module_string",
                            frag,
                            (frag.start_byte, frag.end_byte),
                            txt,
                            quote=_quote_of(n, src),
                            enclosing=_enclosing_function(frag, src),
                            scope="module",
                        )
                continue
            if n.type == "template_string":
                raw_t = src[n.start_byte : n.end_byte]
                if has_cjk(raw_t.decode("utf-8", errors="replace")):
                    tmpl, names, exprs = _norm_template(src, n)
                    add(
                        "vue_module_template",
                        n,
                        (n.start_byte, n.end_byte),
                        raw_t.decode("utf-8", errors="replace"),
                        template=tmpl,
                        placeholders=names,
                        placeholder_exprs=exprs,
                        enclosing=_enclosing_function(n, src),
                        scope="module",
                    )
                continue
            stack.extend(reversed(n.children))
        return out

    # ------------------------------------------------------------------ template
    def _scan_template(self, node, src: bytes, rel: str, add) -> None:
        t = node.type
        if t == "comment":
            self._add_comment(node, src, rel, add)
            return
        if t == "text":
            self._scan_text(node, src, rel, add)
            return
        if t == "attribute":
            self._scan_attribute(node, src, rel, add)
            return
        for c in node.children:
            self._scan_template(c, src, rel, add)

    def _add_comment(self, node, src: bytes, rel: str, add) -> None:
        raw = src[node.start_byte : node.end_byte].decode("utf-8", errors="replace")
        if has_cjk(raw):
            add("comment", node, (node.start_byte, node.end_byte), raw, scope="template")

    def _scan_text(self, node, src: bytes, rel: str, add) -> None:
        raw = src[node.start_byte : node.end_byte]
        mustaches = [(m.start(), m.end()) for m in MUSTACHE_RE.finditer(raw)]
        # CJK outside every mustache = literal template text (interpolations become placeholders)
        outside: list[bytes] = []
        last = 0
        for s, e in mustaches:
            outside.append(raw[last:s])
            last = e
        outside.append(raw[last:])
        if has_cjk(b"".join(outside).decode("utf-8", errors="replace")):
            lead = len(raw) - len(raw.lstrip())
            trail = len(raw) - len(raw.rstrip())
            start, end = node.start_byte + lead, node.end_byte - trail
            trimmed = raw[lead : len(raw) - trail if trail else len(raw)]
            parts: list[str] = []
            names: list[str] = []
            exprs: list[str] = []
            last = lead
            for s, e in mustaches:
                parts.append(raw[last:s].decode("utf-8", errors="replace"))
                expr = raw[s + 2 : e - 2].decode("utf-8", errors="replace").strip()
                ident = normalize_placeholder(expr)
                names.append(ident)
                exprs.append(expr)
                parts.append("{{" + ident + "}}")
                last = e
            parts.append(raw[last:].decode("utf-8", errors="replace"))
            add(
                "vue_text",
                node,
                (start, end),
                trimmed.decode("utf-8", errors="replace"),
                template="".join(parts),
                placeholders=names,
                placeholder_exprs=exprs,
                enclosing=_enclosing_element(node, src),
                scope="template",
            )
            return
        # CJK only inside mustaches: scan each interpolation as a JS/TS expression.
        for s, e in mustaches:
            expr_src = raw[s + 2 : e - 2]
            base = node.start_byte + s + 2
            self._scan_expression(
                expr_src, base, "vue_mustache_string", "vue_mustache_template", "", node, src, add, "template"
            )

    def _scan_attribute(self, node, src: bytes, rel: str, add) -> None:
        name_node = next((x for x in node.named_children if x.type == "attribute_name"), None)
        if name_node is None:
            return
        attr = src[name_node.start_byte : name_node.end_byte].decode()
        value = next((x for x in node.named_children if x.type == "quoted_attribute_value"), None)
        if value is None or not value.named_child_count:
            return
        v = value.named_children[0]  # attribute_value (quotes are the parent's anonymous children)
        raw_value = src[v.start_byte : v.end_byte]
        if not has_cjk(raw_value.decode("utf-8", errors="replace")):
            return
        is_bind = attr.startswith(":") or attr.startswith("v-bind:")
        if attr.startswith(("@", "#")) or (attr.startswith("v-") and not attr.startswith("v-bind:")):
            return  # events, slots, structural directives: their values are code, not copy
        base_name = attr.lstrip(":").replace("v-bind:", "", 1) if is_bind else attr
        if not is_bind and (base_name in NON_TEXT_ATTRS or base_name.startswith("data-")):
            return
        quote = src[value.start_byte : value.start_byte + 1].decode()
        if is_bind:
            # `:title="cond ? '是' : '否'"` -> the attribute value is an expression
            self._scan_expression(
                raw_value,
                v.start_byte,
                "vue_bind_string",
                "vue_bind_template",
                base_name,
                node,
                src,
                add,
                "template",
            )
            return
        add(
            "vue_attr",
            v,
            (v.start_byte, v.end_byte),
            raw_value.decode("utf-8", errors="replace"),
            quote=quote,
            attr_name=attr,
            enclosing=_enclosing_element(node, src),
            scope="template",
        )

    def _scan_expression(
        self,
        expr_src: bytes,
        base: int,
        str_kind: str,
        tmpl_kind: str,
        attr: str,
        node,
        src: bytes,
        add,
        scope: str,
    ) -> None:
        """Scan a JS expression (mustache / bound attribute) for CJK string literals."""
        if not has_cjk(expr_src.decode("utf-8", errors="replace")):
            return
        tree = _script_parser("js").parse(expr_src)
        for lit, _ in _iter_string_literals(tree.root_node):
            if lit.type == "string_fragment":
                txt = expr_src[lit.start_byte : lit.end_byte].decode("utf-8", errors="replace")
                if not has_cjk(txt):
                    continue
                parent = lit.parent  # the `string` node incl. quotes
                add(
                    str_kind,
                    parent,
                    (base + parent.start_byte, base + parent.end_byte),
                    txt,
                    quote=_quote_of(parent, expr_src),
                    attr_name=attr,
                    enclosing=_enclosing_element(node, src),
                    scope=scope,
                )
            else:  # template_string
                raw = expr_src[lit.start_byte : lit.end_byte]
                if not has_cjk(raw.decode("utf-8", errors="replace")):
                    continue
                tmpl, names, exprs = _norm_template(expr_src, lit)
                add(
                    tmpl_kind,
                    lit,
                    (base + lit.start_byte, base + lit.end_byte),
                    raw.decode("utf-8", errors="replace"),
                    template=tmpl,
                    placeholders=names,
                    placeholder_exprs=exprs,
                    attr_name=attr,
                    enclosing=_enclosing_element(node, src),
                    scope=scope,
                )

    # ------------------------------------------------------------------ script
    def _scan_script(self, node, src: bytes, rel: str, add) -> None:
        start_tag = next((c for c in node.children if c.type == "start_tag"), None)
        attrs = _attr_of(start_tag, src) if start_tag is not None else {}
        is_setup = "setup" in attrs
        lang = "ts" if attrs.get("lang", "").lower() in {"ts", "typescript"} else "js"
        raw = next((c for c in node.named_children if c.type == "raw_text"), None)
        if raw is None:
            return
        content = src[raw.start_byte : raw.end_byte]
        if not has_cjk(content.decode("utf-8", errors="replace")):
            return
        tree = _script_parser(lang).parse(content)

        def scope_for(n) -> str:
            if is_setup:
                return "setup"
            return "options" if _inside_export_default(n) else "module"

        stack = [tree.root_node]
        while stack:
            n = stack.pop()
            if n.type == "comment":
                txt = content[n.start_byte : n.end_byte].decode("utf-8", errors="replace")
                if has_cjk(txt):
                    add(
                        "comment",
                        n,
                        (raw.start_byte + n.start_byte, raw.start_byte + n.end_byte),
                        txt,
                        enclosing="script",
                        scope="script",
                    )
                continue
            if n.type == "string":
                frag = next((c for c in n.children if c.type == "string_fragment"), None)
                if frag is not None and not _inside_import(frag):
                    txt = content[frag.start_byte : frag.end_byte].decode("utf-8", errors="replace")
                    if has_cjk(txt):
                        add(
                            "vue_script_string",
                            frag,
                            (raw.start_byte + frag.start_byte, raw.start_byte + frag.end_byte),
                            txt,
                            quote=_quote_of(n, content),
                            enclosing=_enclosing_function(frag, content),
                            scope=scope_for(frag),
                        )
                continue
            if n.type == "template_string":
                raw_t = content[n.start_byte : n.end_byte]
                if has_cjk(raw_t.decode("utf-8", errors="replace")):
                    tmpl, names, exprs = _norm_template(content, n)
                    add(
                        "vue_script_template",
                        n,
                        (raw.start_byte + n.start_byte, raw.start_byte + n.end_byte),
                        raw_t.decode("utf-8", errors="replace"),
                        template=tmpl,
                        placeholders=names,
                        placeholder_exprs=exprs,
                        enclosing=_enclosing_function(n, content),
                        scope=scope_for(n),
                    )
                continue
            stack.extend(reversed(n.children))


def _line_index(src: bytes, byte_pos: int) -> int:
    return src.count(b"\n", 0, byte_pos)
