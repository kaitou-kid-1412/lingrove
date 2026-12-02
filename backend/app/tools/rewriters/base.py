"""Shared types for the deterministic rewriters."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.tools.scanners.base import normalize_placeholder

_VALID_IDENT = re.compile(r"^[A-Za-z_$][\w$]*$")


@dataclass
class RewriteDecision:
    """One approved (candidate, key) pair coming out of the classification stage."""

    candidate_id: str
    i18n_key: str
    placeholders: list[str] = field(default_factory=list)


@dataclass
class FileRewriteResult:
    file: str
    changed: bool
    replaced: int
    original: str
    rewritten: str
    # React: byte offsets (in the ORIGINAL) of component bodies needing the hook.
    hook_targets: list[int] = field(default_factory=list)
    needs_import: bool = False
    skipped: list[str] = field(default_factory=list)
    # Non-hook import needed for module/class-scope sites (e.g. the i18next instance).
    instance_import: str = ""


def args_for(placeholders: list[str], exprs: list[str] | None = None) -> str:
    """Build the interpolation object for a translation call.

    `placeholders` are the `{{ident}}` names used in the locale text; `exprs` are the original
    source expressions they were derived from (same order). `{{total}}` from `filtered.length`
    therefore becomes `{ total: filtered.length }`, never a reference to a non-existent variable.

    Safety rules (a real DeepSeek run exposed the first one):
      * the object KEY must be a valid JS identifier (`user.name` as a key is a syntax error);
      * when no source expression exists for a placeholder we must not invent a variable
        reference, so the pair is dropped instead of emitting an undefined identifier.
    """
    if not placeholders:
        return ""
    exprs = exprs or []
    by_ident = {normalize_placeholder(e): e for e in exprs if e}
    pairs: list[str] = []
    for i, p in enumerate(placeholders):
        if not _VALID_IDENT.match(p):
            continue
        expr = by_ident.get(p)
        if expr is None and i < len(exprs):
            expr = exprs[i]
        if not expr:
            continue
        pairs.append(f"{p}: {expr}")
    if not pairs:
        return ""
    return ", { " + ", ".join(pairs) + " }"
