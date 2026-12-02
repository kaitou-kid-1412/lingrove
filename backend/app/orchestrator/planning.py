"""Read-only tools for the discovery / planning ReAct phase.

The agent explores the repository (list, read, grep) and ends by calling `finish_plan`
with a structured MigrationPlan. No tool here can modify anything.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app.core.config import get_settings
from app.orchestrator.guardrails import RiskLevel
from app.orchestrator.react_loop import ToolSpec

SKIP_DIRS = {
    "node_modules",
    "dist",
    "build",
    ".git",
    ".next",
    ".nuxt",
    "coverage",
    ".venv",
    "__pycache__",
    "out",
    "public",
}
MAX_FILE_BYTES = 200_000


def _safe(repo: Path, rel: str) -> Path:
    candidate = (repo / rel).resolve()
    if repo.resolve() not in candidate.parents and candidate != repo.resolve():
        raise PermissionError(f"path escapes repository: {rel}")
    return candidate


def _has_skip_part(repo: Path, path: Path) -> bool:
    """True when a REPO-relative path component is a vendor/build directory.

    Absolute path prefixes are intentionally ignored: a checkout living under /tmp/out/
    or a workspace named build must not make every file look like a build artifact.
    """
    try:
        parts = path.relative_to(repo).parts
    except ValueError:
        return True
    return any(part in SKIP_DIRS or part == "target" for part in parts)


def load_skill_text(framework: str) -> str:
    """Progressive disclosure: only the skill for the detected framework is loaded."""
    name = {
        "react": "react-i18next",
        "vue": "vue3-i18n",
        "springboot": "springboot-messagesource",
    }.get(framework)
    if not name:
        return ""
    path = get_settings().skills_dir / name / "SKILL.md"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def detect_framework(repo: Path) -> str:
    if (repo / "pom.xml").exists() or (repo / "build.gradle").exists():
        return "springboot"
    if (repo / "src" / "main").exists() and list(repo.rglob("*.java")):
        return "springboot"
    pkg = repo / "package.json"
    if pkg.exists():
        try:
            deps = json.loads(pkg.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            deps = {}
        all_deps = {**deps.get("dependencies", {}), **deps.get("devDependencies", {})}
        if "vue" in all_deps or "nuxt" in all_deps:
            return "vue"
        if "react" in all_deps or "next" in all_deps:
            return "react"
    if list(repo.rglob("*.vue")):
        return "vue"
    if list(repo.rglob("*.tsx")) or list(repo.rglob("*.jsx")):
        return "react"
    return "react"


I18N_HELPER_CLASS = "I18nUtils"


def detect_i18n_import(repo: Path) -> str:
    """Find the project's `I18nUtils` class and return its import line ("" when absent).

    Deterministic refinement of the plan: the helper's package is project-specific, so the
    rewriter cannot guess it. Mock mode has no planning agent, hence this detector.
    """
    for path in sorted(repo.rglob(f"{I18N_HELPER_CLASS}.java")):
        if _has_skip_part(repo, path):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        m = re.search(r"^\s*package\s+([\w.]+)\s*;", text, re.MULTILINE)
        if m:
            return f"import {m.group(1)}.{I18N_HELPER_CLASS};"
    return ""


def detect_react_i18n_import(repo: Path) -> str:
    """Return an import line for the project's i18next instance ("" when absent).

    React module-level constants and class components cannot use the `useTranslation` hook, so
    their copy must go through the application-wide i18next instance (`i18n.t`). The instance
    is project-specific, so this deterministic detector looks for a dedicated i18n module that
    creates/exports it. When the app only initialises i18next inline in an entry file (no
    exported instance), we return "" and the scanner's module/class sites are left untouched
    instead of emitting an undefined identifier.
    """
    candidates: list[Path] = []
    for rel in (
        "src/i18n.ts",
        "src/i18n.tsx",
        "src/i18n.js",
        "src/i18n/index.ts",
        "src/i18n/index.tsx",
        "src/i18n/index.js",
    ):
        path = repo / rel
        if path.is_file():
            candidates.append(path)
    # Any other file whose name mentions i18n and that exports something is a fallback.
    for path in sorted(repo.rglob("*i18n*")):
        suffixes = {".ts", ".tsx", ".js", ".mjs"}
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
        m = re.search(r"export\s+(?:const|let|var)\s+([A-Za-z_$][\w$]*)", text)
        if m:
            return f'import {{ {m.group(1)} }} from "{spec}";'
        if re.search(r"export\s*\{[^}]*\bi18n\b[^}]*\}", text):
            return f'import {{ i18n }} from "{spec}";'
    return ""


def detect_vue_i18n_import(repo: Path) -> str:
    """Return an import line for the Vue i18n instance, or "" when it cannot be imported.

    Plain modules cannot use `$t` / `this.$t`; they need `i18n.global.t(...)`, so the module
    must import the instance. Two shapes are recognised:

      a) a dedicated module exporting it:  src/i18n.ts -> `export const i18n = createI18n(...)`
      b) the instance created in an entry file and re-exported from there.

    When the app creates the instance inline (`main.ts: const i18n = createI18n(...)` with no
    export) there is nothing to import. Rewriting a module to use a non-existent binding would
    produce code that does not compile, so this returns "" and the rewriter leaves module-scope
    copy untouched; the caller reports it instead of guessing.
    """
    candidates: list[tuple[Path, str]] = []
    for path in sorted(repo.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in {".ts", ".js", ".mts", ".mjs"}:
            continue
        if _has_skip_part(repo, path):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if "createI18n(" not in text:
            continue
        m = re.search(
            r"^\s*export\s+(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*createI18n\(",
            text,
            re.MULTILINE,
        )
        if not m:
            continue
        name = m.group(1)
        rel = path.relative_to(repo).as_posix()
        spec = _module_specifier(rel)
        dedicated = Path(rel).stem == "i18n"
        candidates.append((Path(rel), f'import {{ {name} }} from "{spec}";'))
        if dedicated:
            return f'import {{ {name} }} from "{spec}";'
    return candidates[0][1] if candidates else ""


def _module_specifier(rel: str) -> str:
    """Repo path -> import specifier: `src/i18n.ts` -> `@/i18n` (the `@` alias points at src)."""
    stem = Path(rel).with_suffix("").as_posix()
    stem = stem.removesuffix("/index")
    if stem.startswith("src/"):
        return "@/" + stem[len("src/") :]
    return "./" + stem


def build_planning_tools(repo: Path) -> list[ToolSpec]:
    async def list_files(args: dict[str, Any]) -> str:
        pattern = args.get("pattern", "**/*")
        depth = int(args.get("max_depth", 4))
        out: list[str] = []
        for p in sorted(repo.glob(pattern)):
            rel = p.relative_to(repo)
            if any(part in SKIP_DIRS for part in rel.parts):
                continue
            if len(rel.parts) > depth:
                continue
            out.append(rel.as_posix() + ("/" if p.is_dir() else ""))
            if len(out) >= 300:
                out.append("... (truncated at 300 entries)")
                break
        return "\n".join(out) or "(no files matched)"

    async def read_file(args: dict[str, Any]) -> str:
        path = _safe(repo, args["path"])
        if not path.is_file():
            return f"(not a file: {args['path']})"
        if path.stat().st_size > MAX_FILE_BYTES:
            return f"(file too large: {path.stat().st_size} bytes; use search_code)"
        return path.read_text(encoding="utf-8", errors="replace")

    async def search_code(args: dict[str, Any]) -> str:
        query = args.get("query", "")
        if not query:
            return "(empty query)"
        try:
            rx = re.compile(query)
        except re.error as exc:
            return f"(invalid regex: {exc})"
        hits: list[str] = []
        for p in sorted(repo.rglob("*")):
            rel_parts = p.relative_to(repo).parts
            if not p.is_file() or any(part in SKIP_DIRS for part in rel_parts):
                continue
            if p.suffix.lower() in {
                ".png",
                ".jpg",
                ".jpeg",
                ".gif",
                ".woff",
                ".woff2",
                ".ttf",
                ".ico",
                ".lock",
            }:
                continue
            try:
                if p.stat().st_size > MAX_FILE_BYTES:
                    continue
                text = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for i, line in enumerate(text.splitlines(), 1):
                if rx.search(line):
                    rel = p.relative_to(repo).as_posix()
                    hits.append(f"{rel}:{i}: {line.strip()[:160]}")
                    if len(hits) >= 200:
                        return "\n".join(hits) + "\n... (truncated at 200 hits)"
        return "\n".join(hits) or "(no matches)"

    async def load_skill(args: dict[str, Any]) -> str:
        fw = args.get("framework", "")
        text = load_skill_text(fw)
        return text or f"(no skill for framework '{fw}')"

    async def finish_plan(args: dict[str, Any]) -> str:
        return json.dumps(args, ensure_ascii=False)

    return [
        ToolSpec(
            name="list_files",
            description="List files/directories under a glob pattern (relative to repo root).",
            parameters={
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "e.g. 'src/**/*' or '*"},
                    "max_depth": {"type": "integer"},
                },
            },
            handler=list_files,
        ),
        ToolSpec(
            name="read_file",
            description="Read a text file (package.json, config, a component).",
            parameters={
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
            handler=read_file,
        ),
        ToolSpec(
            name="search_code",
            description="Regex search across the repo; returns file:line matches.",
            parameters={
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
            handler=search_code,
        ),
        ToolSpec(
            name="load_skill",
            description="Load the migration skill (conventions + pitfalls) for a framework.",
            parameters={
                "type": "object",
                "properties": {"framework": {"type": "string", "enum": ["react", "vue", "springboot"]}},
                "required": ["framework"],
            },
            handler=load_skill,
        ),
        ToolSpec(
            name="finish_plan",
            description="Finish planning and return the MigrationPlan.",
            parameters={
                "type": "object",
                "properties": {
                    "framework": {"type": "string"},
                    "i18n_library": {"type": "string"},
                    "locale_dir": {"type": "string"},
                    "i18n_import": {
                        "type": "string",
                        "description": "Spring: import line of the I18nUtils helper",
                    },
                    "key_style": {"type": "string"},
                    "source_lang": {"type": "string"},
                    "include_paths": {"type": "array", "items": {"type": "string"}},
                    "ignore_paths": {"type": "array", "items": {"type": "string"}},
                    "notes": {"type": "string"},
                },
                "required": ["framework", "locale_dir"],
            },
            handler=finish_plan,
            risk=RiskLevel.READ_ONLY,
        ),
    ]
