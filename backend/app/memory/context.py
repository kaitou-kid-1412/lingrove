"""Typed long-term memory context injected into a migration run.

A `ProjectContext` is the read model of `project_memories`: it is loaded once per run and
used in three places:

1. `MigrationPlan.ignore_paths` / candidate filtering - human ignore rules are honoured
   before any model call (never spend tokens on a site the reviewer rejected).
2. classifier prompt - conventions + glossary are injected as constraints.
3. translator prompt - human-verified glossary translations are mandatory; they are also
   enforced deterministically after the model returns (a model must not override a reviewer).
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ProjectMemory
from app.memory.store import load_project_memories


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _first_text(value: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        raw = value.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return ""


@dataclass(slots=True)
class ProjectContext:
    project_id: str
    conventions: list[dict[str, Any]] = field(default_factory=list)
    glossary: list[dict[str, Any]] = field(default_factory=list)
    ignore_paths: list[str] = field(default_factory=list)
    ignore_sites: list[dict[str, str]] = field(default_factory=list)
    memory_count: int = 0

    # ---------------------------------------------------------------- parsing
    @classmethod
    def from_rows(cls, project_id: str, rows: list[ProjectMemory]) -> "ProjectContext":
        ctx = cls(project_id=project_id, memory_count=len(rows))
        for row in rows:
            value = _as_dict(row.mem_value)
            if row.memory_type == "convention":
                text = _first_text(value, ("text", "note", "convention", "value")) or row.mem_key
                ctx.conventions.append({"key": row.mem_key, "text": text})
            elif row.memory_type == "glossary":
                term = _first_text(value, ("term", "source", "text")) or row.mem_key
                translations = value.get("translations")
                if not isinstance(translations, dict):
                    translations = {}
                    lang = _first_text(value, ("lang", "target_lang"))
                    target = _first_text(value, ("target", "translation", "translated_text"))
                    if lang and target:
                        translations[lang] = target
                clean = {str(k): str(v) for k, v in translations.items() if str(v).strip()}
                if clean:
                    ctx.glossary.append({"key": row.mem_key, "term": term, "translations": clean})
            elif row.memory_type == "ignore_rule":
                pattern = _first_text(value, ("pattern", "path", "glob"))
                text = _first_text(value, ("text", "source"))
                file_pattern = _first_text(value, ("file", "file_pattern"))
                if text:
                    ctx.ignore_sites.append({"file": file_pattern, "text": text})
                elif pattern:
                    ctx.ignore_paths.append(pattern)
                elif file_pattern:
                    ctx.ignore_paths.append(file_pattern)
                else:
                    ctx.ignore_paths.append(row.mem_key)
        return ctx

    # ---------------------------------------------------------------- queries
    def glossary_lookup(self, source_text: str) -> dict[str, str]:
        """Exact, case-sensitive glossary match (deterministic; no fuzzy substitution)."""
        needle = (source_text or "").strip()
        for item in self.glossary:
            if item["term"].strip() == needle:
                return dict(item["translations"])
        return {}

    def is_ignored_site(self, file_path: str, text: str) -> bool:
        for site in self.ignore_sites:
            pattern = site.get("file") or ""
            if pattern and not (
                fnmatch.fnmatch(file_path, pattern)
                or file_path == pattern
                or file_path.startswith(pattern.rstrip("*"))
            ):
                continue
            needle = site.get("text") or ""
            if not needle:
                continue
            if fnmatch.fnmatch(text, needle) or text == needle:
                return True
        return False

    def prompt_brief(self, *, max_conventions: int = 8, max_glossary: int = 30) -> str:
        """Compact, deterministic block appended to classifier / translator prompts."""
        lines: list[str] = []
        if self.conventions:
            lines.append("Project conventions (MUST follow):")
            for item in self.conventions[:max_conventions]:
                lines.append(f"- {item['text']}")
        if self.glossary:
            lines.append("Human-verified domain glossary (MUST use these translations):")
            for item in self.glossary[:max_glossary]:
                pairs = "; ".join(f"{lang}={target}" for lang, target in item["translations"].items())
                lines.append(f"- {item['term']} -> {pairs}")
        if self.ignore_sites:
            examples = "; ".join(
                (f"{s['file']}: " if s.get("file") else "") + f"「{s['text']}」"
                for s in self.ignore_sites[:10]
            )
            lines.append(f"Human-marked NOT user-facing (never internationalise): {examples}")
        return chr(10).join(lines)

    def stats(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "conventions": len(self.conventions),
            "glossary": len(self.glossary),
            "ignore_paths": len(self.ignore_paths),
            "ignore_sites": len(self.ignore_sites),
            "memories": self.memory_count,
        }


async def load_project_context(session: AsyncSession, project_id: str) -> ProjectContext:
    rows = await load_project_memories(session, project_id)
    return ProjectContext.from_rows(project_id, rows)
