"""Shared building blocks for the deterministic AST scanners.

A scanner only *finds and locates* CJK text sites; deciding whether a site is user-facing is
the classifier's job (LLM in agent mode, heuristics in mock mode). Every scanner therefore
emits the same `Candidate` shape with exact byte offsets into the original file.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from functools import lru_cache

CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
# Directories that never contain user-facing product copy.
SKIP_DIRS = {
    "node_modules",
    "dist",
    "build",
    "out",
    ".git",
    ".next",
    ".nuxt",
    "coverage",
    "__mocks__",
    "public",
    ".venv",
    "__pycache__",
    "target",
}


@dataclass
class Candidate:
    id: str
    file: str
    kind: str  # framework-specific, e.g. jsx_text | vue_attr | java_string
    node_type: str
    text: str
    start_byte: int
    end_byte: int
    line: int
    col: int
    quote: str = ""  # enclosing quote char for string-like kinds
    attr_name: str = ""  # for attribute kinds
    template: str = ""  # interpolation normalised to {{var}}
    placeholders: list[str] = field(default_factory=list)  # placeholder identifiers, e.g. total
    placeholder_exprs: list[str] = field(default_factory=list)  # original expressions, e.g. filtered.length
    context: str = ""  # a few lines around the site, for the LLM
    line_code: str = ""  # the candidate's own source line (precise local signal)
    enclosing: str = ""  # nearest enclosing function/component/element when discoverable
    scope: str = ""  # vue: template | setup | options | module (drives $t vs t vs this.$t)

    def to_dict(self) -> dict:
        return asdict(self)


def stable_id(file: str, start: int, end: int, text: str) -> str:
    h = hashlib.sha1(f"{file}:{start}:{end}:{text}".encode()).hexdigest()[:12]
    return h


def line_of(text: str, line_idx: int) -> str:
    lines = text.split("\n")
    return lines[line_idx] if 0 <= line_idx < len(lines) else ""


def context_lines(text: str, line_idx: int, radius: int = 2) -> str:
    """Return +/- `radius` lines around a 0-based line index.

    Uses the AST node's own line number instead of converting byte offsets (CJK text is
    multi-byte, so a byte offset lands on the wrong line in a char-indexed table).
    """
    lines = text.split("\n")
    lo, hi = max(0, line_idx - radius), min(len(lines), line_idx + radius + 1)
    return "\n".join(lines[lo:hi])


def has_cjk(text: str) -> bool:
    return bool(CJK_RE.search(text))


@lru_cache(maxsize=256)
def _glob_regex(pattern: str) -> "re.Pattern[str]":
    """Translate a plan glob to a path-aware regex.

    Semantics: `*` stays inside one path segment, `**` crosses segments and `**/` matches
    zero or more directories. This matters because models write
    `src/components/**/*.vue` meaning "components and all subdirectories", while Python's
    fnmatch would require at least one subdirectory and match nothing for flat components.
    """
    out: list[str] = ["^"]
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "*":
            if index + 1 < len(pattern) and pattern[index + 1] == "*":
                index += 2
                if index < len(pattern) and pattern[index] == "/":
                    out.append("(?:.*/)?")
                    index += 1
                else:
                    out.append(".*")
            else:
                out.append("[^/]*")
                index += 1
        elif char == "?":
            out.append("[^/]")
            index += 1
        else:
            out.append(re.escape(char))
            index += 1
    out.append("$")
    return re.compile("".join(out))


def path_matches(rel: str, pattern: str) -> bool:
    """Match a repo-relative path against a plan pattern.

    LLM-produced plans mix three notations: directory prefixes (`src/components/`), globs
    (`src/components/**/*.vue`, `src/__tests__/**`) and exact files. A naive
    `rel.startswith(pattern)` silently ignored all globs: a real DeepSeek plan used
    `src/components/**/*.vue`, which matched nothing and hid every component. This helper
    accepts all three forms, always on the REPO-relative path.
    """
    pattern = pattern.strip()
    if not pattern:
        return False
    if any(char in pattern for char in "*?["):
        return bool(_glob_regex(pattern).match(rel))
    pattern = pattern.rstrip("/")
    return rel == pattern or rel.startswith(pattern + "/")


def iter_source_files(root, extensions: set[str], include: list[str] | None = None):
    """Yield (path, posix_rel_path) for every source file, skipping vendor/build dirs."""

    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in extensions:
            continue
        rel = path.relative_to(root).as_posix()
        # Judge vendor/build directories on the REPO-relative path only: absolute path
        # components (e.g. a checkout under /tmp/out/...) must never hide the whole repo.
        if any(part in SKIP_DIRS for part in rel.split("/")):
            continue
        if include and not any(path_matches(rel, p) for p in include):
            continue
        yield path, rel


def normalize_placeholder(expr: str) -> str:
    """Turn a source expression into a readable, valid JS identifier placeholder.

    `user.name` -> `user_name`; `count + 1` -> `count_1` (no runs of underscores); an
    expression starting with a digit is prefixed so it stays a valid identifier.
    """
    ident = re.sub(r"[^A-Za-z0-9_$]", "_", expr.strip())
    ident = re.sub(r"_+", "_", ident).strip("_")
    if not ident:
        return "value"
    if ident[0].isdigit():
        ident = "v_" + ident
    return ident
