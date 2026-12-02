"""HITL feedback -> durable long-term memory.

The reviewer is the highest-confidence source of truth in this system. Every human action in
the approval panel therefore becomes memory immediately:

* a hand-edited translation   -> `glossary` (human_verified) for the exact source term
* a key marked as "ignore"    -> `ignore_rule` (human_verified) for that file + source text

Both are read back at the start of the next run, so the feedback loop closes: the next task
on the same project never asks the model about an ignored site again and reuses the reviewed
terminology. The function is deliberately small and deterministic: same edits -> same rows
(upsert by project + type + key, with human_verified outranking machine memories).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.memory.store import memory_key, upsert_memory


async def record_human_feedback(
    session: AsyncSession,
    *,
    project_id: str,
    edits: dict[str, Any] | None,
    entries: dict[str, str],
    key_files: dict[str, str] | None = None,
    task_id: str = "",
    default_lang: str = "en-US",
) -> dict[str, Any]:
    """Persist reviewer edits as human-verified memory. Returns a summary for the event log."""
    edits = edits or {}
    key_files = key_files or {}
    translations = edits.get("translations") or {}
    ignore_keys = edits.get("ignore_keys") or []
    lang = (edits.get("lang") or default_lang or "en-US").strip()
    feedback = (edits.get("feedback") or "").strip()

    glossary: list[dict[str, Any]] = []
    for key, translated in translations.items():
        source = (entries.get(key) or "").strip()
        translated = (translated or "").strip()
        if not source or not translated:
            continue
        row = await upsert_memory(
            session,
            project_id=project_id,
            memory_type="glossary",
            mem_key=memory_key("glossary", source),
            mem_value={
                "term": source,
                "translations": {lang: translated},
                "i18n_key": key,
                "file": key_files.get(key, ""),
                "task_id": task_id,
            },
            source="human_verified",
        )
        glossary.append({"id": row.id, "term": source, "lang": lang, "target": translated})

    ignore_rules: list[dict[str, Any]] = []
    for key in ignore_keys:
        source = (entries.get(key) or "").strip()
        file_path = key_files.get(key, "")
        if not source:
            continue
        row = await upsert_memory(
            session,
            project_id=project_id,
            memory_type="ignore_rule",
            mem_key=memory_key("ignore_rule", "site", file_path, source),
            mem_value={
                "kind": "site",
                "file": file_path,
                "text": source,
                "reason": feedback or "reviewer marked it as not user-facing",
                "task_id": task_id,
            },
            source="human_verified",
        )
        ignore_rules.append({"id": row.id, "file": file_path, "text": source})

    return {
        "learned": len(glossary) + len(ignore_rules),
        "glossary": glossary,
        "ignore_rules": ignore_rules,
        "lang": lang,
        "feedback": feedback,
    }
