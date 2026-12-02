"""Deterministic rewriter for Vue Single-File Components.

Only the byte ranges the classifier approved are touched, back-to-front. Which translation
function is valid at a site is decided by the scanner's `scope`:

  template  vue_text            暂无数据                -> {{ $t('k') }}
            vue_text (interp)   共 {{ total }} 条        -> {{ $t('k', { total }) }}
            vue_attr            placeholder="请输入"    -> :placeholder="$t('k')"
            vue_bind_string     :label="cond ? '编辑'"  -> :label="cond ? $t('k')"
            vue_mustache_string {{ c ? '正常' : '异常' }} -> {{ c ? $t('a') : $t('b') }}
  setup     vue_script_string   const s = "标签";       -> const s = t('k');
            vue_script_template `共${n}条`               -> t('k', { n })
  options   vue_script_string   return "标题"           -> return this.$t('k')
  module    plain .ts/.js modules and Options-API module scope have no component instance.
            They are rewritten to `i18n.global.t(...)` and the i18n instance is imported into
            the file, because neither `$t` nor `this.$t` exists outside a component.

`<script setup>` blocks that gained a `t(` call get `useI18n` injected deterministically
(import + `const { t } = useI18n();` right after the last import statement).
"""

from __future__ import annotations

import re
from pathlib import Path

from app.tools.rewriters.base import FileRewriteResult, RewriteDecision, args_for
from app.tools.scanners.base import Candidate
from app.tools.scanners.vue_scanner import _attr_of, _script_parser, parse_sfc

USE_I18N_IMPORT = 'import { useI18n } from "vue-i18n";'
HOOK_LINE = "const { t } = useI18n();"
T_CALL_RE = re.compile(rb"(?<![\w$.])t\(")
GLOBAL_T = "i18n.global.t"
# The i18n instance module (project-specific); the plan supplies the import line.
DEFAULT_I18N_INSTANCE_IMPORT = 'import { i18n } from "@/i18n";'
MODULE_EXTENSIONS = {".ts", ".tsx", ".js", ".jsx", ".mts", ".mjs"}


def _attribute_name_offsets(src: bytes) -> dict[int, int]:
    """Map attribute_value.start_byte -> attribute_name.start_byte for the whole file."""
    out: dict[int, int] = {}
    stack = [parse_sfc(src).root_node]
    while stack:
        n = stack.pop()
        if n.type == "attribute":
            name = next((x for x in n.named_children if x.type == "attribute_name"), None)
            val = next((x for x in n.named_children if x.type == "quoted_attribute_value"), None)
            if name is not None and val is not None and val.named_child_count:
                out[val.named_children[0].start_byte] = name.start_byte
        stack.extend(n.children)
    return out


class VueRewriter:
    framework = "vue"

    def __init__(self, i18n_instance_import: str = DEFAULT_I18N_INSTANCE_IMPORT) -> None:
        self.i18n_instance_import = i18n_instance_import.strip()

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
        attr_names = _attribute_name_offsets(data)
        edits: list[tuple[int, int, bytes]] = []  # (start, end, replacement); start == end -> insertion

        for c in targets:
            d = by_id[c.id]
            args = args_for(d.placeholders or c.placeholders, c.placeholder_exprs)
            kind = c.kind
            if kind == "vue_text":
                edits.append((c.start_byte, c.end_byte, f"{{{{ $t('{d.i18n_key}'{args}) }}}}".encode()))
            elif kind == "vue_attr":
                # Keep the HTML quotes: placeholder="请输入" -> :placeholder="$t('k')".
                edits.append((c.start_byte, c.end_byte, f"$t('{d.i18n_key}')".encode()))
                name_start = attr_names.get(c.start_byte)
                if name_start is not None:
                    edits.append((name_start, name_start, b":"))
            elif kind in {"vue_bind_string", "vue_mustache_string"}:
                # The candidate spans the string node with its quotes.
                edits.append((c.start_byte, c.end_byte, f"$t('{d.i18n_key}')".encode()))
            elif kind in {"vue_bind_template", "vue_mustache_template"}:
                edits.append((c.start_byte, c.end_byte, f"$t('{d.i18n_key}'{args})".encode()))
            elif kind in {"vue_module_string", "vue_module_template"}:
                if not self.i18n_instance_import:
                    # No importable i18n instance: emitting `i18n.global.t` would not compile.
                    result.skipped.append(c.id)
                    continue
                call = f"{GLOBAL_T}('{d.i18n_key}'{args})"
                if kind == "vue_module_string":
                    q = len(c.quote or '"')
                    edits.append((c.start_byte - q, c.end_byte + q, call.encode()))
                else:
                    edits.append((c.start_byte, c.end_byte, call.encode()))
            elif kind in {"vue_script_string", "vue_script_template"}:
                # Module scope inside a .vue file has the same constraint as a plain module.
                if c.scope == "module" and not self.i18n_instance_import:
                    result.skipped.append(c.id)
                    continue
                fn = GLOBAL_T if c.scope == "module" else ("t" if c.scope == "setup" else "this.$t")
                call = f"{fn}('{d.i18n_key}'{args if kind.endswith('template') else ''})"
                if kind == "vue_script_string":
                    q = len(c.quote or '"')
                    edits.append((c.start_byte - q, c.end_byte + q, call.encode()))
                else:
                    edits.append((c.start_byte, c.end_byte, call.encode()))
            else:
                result.skipped.append(c.id)

        for start, end, new in sorted(edits, key=lambda e: (e[0], e[1]), reverse=True):
            data = data[:start] + new + data[end:]
        result.replaced = sum(1 for e in edits if e[0] != e[1])
        result.changed = result.replaced > 0
        if not result.changed:
            return result
        result.rewritten = self._inject_hook(data).decode("utf-8")
        if result.rewritten and GLOBAL_T.encode() in data:
            result.rewritten = self._inject_i18n_instance(result.rewritten)
        return result

    # ------------------------------------------------------------------ module import
    def _inject_i18n_instance(self, content: str) -> str:
        """Add `import { i18n } from '…'` to a module that now calls `i18n.global.t`."""
        if not self.i18n_instance_import or "i18n.global" not in content:
            return content
        if re.search(r"^\s*import\s+\{[^}]*\bi18n\b[^}]*\}\s+from", content, re.MULTILINE):
            return content  # already imports an `i18n` binding
        lines = content.split("\n")
        last_import = next(
            (i for i in reversed(range(len(lines))) if lines[i].lstrip().startswith("import ")),
            -1,
        )
        lines.insert(last_import + 1, self.i18n_instance_import)
        return "\n".join(lines)

    # ------------------------------------------------------------------ hook injection
    def _inject_hook(self, data: bytes) -> bytes:
        """Add `useI18n` to every `<script setup>` block that now calls `t(` but has no hook."""
        root = parse_sfc(data).root_node
        insertions: list[tuple[int, bytes]] = []
        for top in root.children:
            if top.type != "script_element":
                continue
            start_tag = next((c for c in top.children if c.type == "start_tag"), None)
            attrs = _attr_of(start_tag, data) if start_tag is not None else {}
            if "setup" not in attrs:
                continue
            raw = next((c for c in top.named_children if c.type == "raw_text"), None)
            if raw is None:
                continue
            content = data[raw.start_byte : raw.end_byte]
            if not T_CALL_RE.search(content) or b"useI18n" in content:
                continue
            lang = "ts" if attrs.get("lang", "").lower() in {"ts", "typescript"} else "js"
            tree = _script_parser(lang).parse(content)
            last_import_end = max(
                (n.end_byte for n in tree.root_node.named_children if n.type == "import_statement"),
                default=None,
            )
            if last_import_end is None:
                at, text = raw.start_byte, f"\n{USE_I18N_IMPORT}\n{HOOK_LINE}".encode()
            else:
                at = raw.start_byte + last_import_end
                text = f"\n{USE_I18N_IMPORT}\n{HOOK_LINE}".encode()
            insertions.append((at, text))
        for at, text in sorted(insertions, reverse=True):
            data = data[:at] + text + data[at:]
        return data

    # ------------------------------------------------------------------ apply
    def finalize(self, result: FileRewriteResult) -> str:
        return result.rewritten

    def apply(self, path: Path, result: FileRewriteResult) -> str:
        final = self.finalize(result)
        path.write_text(final, encoding="utf-8")
        return final
