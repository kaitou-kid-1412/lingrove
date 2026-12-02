"""Deterministic AST scanner for Java / Spring Boot sources (tree-sitter-java).

Candidate kinds (byte offsets into the original file)
  * java_string             Result.fail("用户不存在")                  -> I18nUtils.getMessage("k")
  * java_format_string      String.format("共 %d 条", n)               -> I18nUtils.getMessage("k", n)
  * java_validation_message @NotBlank(message = "用户名不能为空")     -> message = "{k}"
  * java_annotation_string  @Operation(summary = "用户列表")           never rewritten (API doc / config)
  * comment                 // 注释 /* 注释 */                        never rewritten (negative)

Why annotation values are special: Java requires annotation attribute values to be
compile-time constants, so a method call is illegal there. Bean Validation resolves
`"{key}"` against `ValidationMessages*.properties` instead — the classic pitfall this
platform turns into an episodic memory.
"""

from __future__ import annotations

import re
from pathlib import Path

import tree_sitter_java
from tree_sitter import Language, Parser

from app.tools.scanners.base import (
    CJK_RE,
    Candidate,
    context_lines,
    has_cjk,
    iter_source_files,
    line_of,
    stable_id,
)

SOURCE_EXTENSIONS = {".java"}
# Jakarta / javax Bean Validation constraints whose `message` attribute is user-facing.
VALIDATION_ANNOTATIONS = {
    "AssertTrue",
    "AssertFalse",
    "NotNull",
    "NotEmpty",
    "NotBlank",
    "Size",
    "Min",
    "Max",
    "DecimalMin",
    "DecimalMax",
    "Negative",
    "NegativeOrZero",
    "Positive",
    "PositiveOrZero",
    "Past",
    "PastOrPresent",
    "Future",
    "FutureOrPresent",
    "Pattern",
    "Email",
    "Length",
    "Range",
    "Count",
}
# Methods whose first String argument is a printf-style format string.
FORMAT_METHODS = {"format", "formatted"}
_PRINTF = re.compile(r"%(?:\d+\$)?[-#+ 0,(]*\d*(?:\.\d+)?[a-zA-Z%]")

_PARSER: Parser | None = None


def _parser() -> Parser:
    global _PARSER
    if _PARSER is None:
        _PARSER = Parser(Language(tree_sitter_java.language()))
    return _PARSER


def parse_java(src: bytes):
    return _parser().parse(src)


def _text(src: bytes, n) -> str:
    return src[n.start_byte : n.end_byte].decode("utf-8", errors="replace")


def _fragment(string_literal):
    return next((c for c in string_literal.children if c.type == "string_fragment"), None)


def _quote(string_literal, src: bytes) -> str:
    return src[string_literal.start_byte : string_literal.start_byte + 1].decode()


def _enclosing_method(node, src: bytes) -> str:
    n = node
    while n is not None:
        if n.type in {"method_declaration", "constructor_declaration"}:
            c = n.child_by_field_name("name")
            return _text(src, c) if c is not None else ""
        n = n.parent
    return ""


def _enclosing_class(node, src: bytes) -> str:
    n = node
    while n is not None:
        if n.type in {"class_declaration", "interface_declaration", "enum_declaration", "record_declaration"}:
            c = n.child_by_field_name("name")
            return _text(src, c) if c is not None else ""
        n = n.parent
    return ""


def _in_switch_label(node) -> bool:
    """A `case "中文":` label must stay a constant expression: never a candidate."""
    n = node
    while n is not None:
        if n.type == "switch_label":
            return True
        n = n.parent
    return False


def _annotation_of(node):
    n = node
    while n is not None:
        if n.type == "annotation":
            return n
        if n.type in {"method_declaration", "class_declaration", "field_declaration"}:
            return None
        n = n.parent
    return None


def _annotation_name(annotation, src: bytes) -> str:
    name = next((c for c in annotation.children if c.type == "identifier"), None)
    if name is None:
        return ""
    text = _text(src, name)
    return text.rsplit(".", 1)[-1]


def _format_template(fmt: str) -> tuple[str, list[str]]:
    """`共 %d 条，%s` -> (`共 {{0}} 条，{{1}}`, ['0', '1']); `%%` stays a literal percent sign."""
    names: list[str] = []
    out: list[str] = []
    pos = 0
    for m in _PRINTF.finditer(fmt):
        out.append(fmt[pos : m.start()])
        token = m.group(0)
        if token == "%%":
            out.append("%%")
        else:
            idx = str(len(names))
            names.append(idx)
            out.append("{{" + idx + "}}")
        pos = m.end()
    out.append(fmt[pos:])
    return "".join(out), names


class SpringScanner:
    framework = "springboot"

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
        tree = parse_java(src)
        out: list[Candidate] = []

        def add(kind: str, node, span: tuple[int, int], value: str, **kw) -> None:
            s, e = span
            line_idx = src.count(b"\n", 0, s)
            out.append(
                Candidate(
                    id=stable_id(rel, s, e, value),
                    file=rel,
                    kind=kind,
                    node_type=node.type,
                    text=value,
                    start_byte=s,
                    end_byte=e,
                    line=line_idx + 1,
                    col=s - (src.rfind(b"\n", 0, s) + 1),
                    context=context_lines(text, line_idx),
                    line_code=line_of(text, line_idx),
                    **kw,
                )
            )

        stack = [tree.root_node]
        while stack:
            n = stack.pop()
            if n.type in {"line_comment", "block_comment", "traditional_comment"}:
                raw = _text(src, n)
                if has_cjk(raw):
                    add("comment", n, (n.start_byte, n.end_byte), raw, enclosing="comment")
                continue
            if n.type == "string_literal":
                frag = _fragment(n)
                if frag is not None:
                    self._classify_literal(n, frag, src, rel, add)
                continue
            stack.extend(reversed(n.children))
        return out

    def scan_repo(self, root: Path, *, include: list[str] | None = None) -> list[Candidate]:
        out: list[Candidate] = []
        for path, rel in iter_source_files(root, SOURCE_EXTENSIONS, include):
            out.extend(self.scan_file(path, rel))
        return out

    # ------------------------------------------------------------------ classification by context
    def _classify_literal(self, lit, frag, src: bytes, rel: str, add) -> None:
        value = _text(src, frag)
        if not has_cjk(value) or _in_switch_label(lit):
            return
        cls = _enclosing_class(lit, src)
        method = _enclosing_method(lit, src)
        common = {"enclosing": f"{cls}.{method}" if method else cls}

        # 1. Annotation attribute values (must stay compile-time constants).
        annotation = _annotation_of(lit)
        if annotation is not None:
            parent = lit.parent
            if parent is not None and parent.type == "element_value_pair":
                key_node = next((c for c in parent.children if c.type == "identifier"), None)
                key = _text(src, key_node) if key_node is not None else ""
                kind = (
                    "java_validation_message"
                    if key == "message" and _annotation_name(annotation, src) in VALIDATION_ANNOTATIONS
                    else "java_annotation_string"
                )
                add(
                    kind,
                    parent,
                    (lit.start_byte, lit.end_byte),
                    value,
                    quote=_quote(lit, src),
                    attr_name=f"{_annotation_name(annotation, src)}.{key}",
                    **common,
                )
            else:
                add(
                    "java_annotation_string",
                    lit,
                    (lit.start_byte, lit.end_byte),
                    value,
                    quote=_quote(lit, src),
                    attr_name=_annotation_name(annotation, src),
                    **common,
                )
            return

        # 2. printf-style format strings: the whole call is one unit.
        parent = lit.parent
        if parent is not None and parent.type == "argument_list":
            call = parent.parent
            if call is not None and call.type == "method_invocation":
                name_node = call.child_by_field_name("name")
                obj = call.child_by_field_name("object")
                callee = _text(src, name_node) if name_node is not None else ""
                receiver = _text(src, obj) if obj is not None else ""
                first = next((c for c in parent.named_children), None)
                if callee in FORMAT_METHODS and first is not None and first.id == lit.id:
                    tmpl, names = _format_template(value)
                    arg_exprs = [_text(src, c) for c in parent.named_children[1:]]
                    add(
                        "java_format_string",
                        call,
                        (call.start_byte, call.end_byte),
                        _text(src, call),
                        template=tmpl,
                        placeholders=names,
                        placeholder_exprs=arg_exprs,
                        attr_name=f"{receiver}.{callee}" if receiver else callee,
                        **common,
                    )
                    return
                # 3. Ordinary method argument.
                add(
                    "java_string",
                    lit,
                    (lit.start_byte, lit.end_byte),
                    value,
                    quote=_quote(lit, src),
                    attr_name=f"{receiver}.{callee}" if receiver else callee,
                    **common,
                )
                return

        # 4. Everything else: field initialisers, return statements, constructors, concatenation.
        add("java_string", lit, (lit.start_byte, lit.end_byte), value, quote=_quote(lit, src), **common)
