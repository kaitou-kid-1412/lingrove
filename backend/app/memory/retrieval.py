"""Episodic memory: verified "failure signature -> fix strategy" experience.

Storage is MySQL/SQLite friendly and dependency-free:

* a deterministic 64-dimension hashed character-bigram embedding is stored in the JSON
  `embedding` column (no vector database required at this scale);
* recall is a hybrid score: framework is an exact filter, then cosine similarity plus
  token overlap. Everything runs in pure Python (< 5 ms for thousands of rows).

A row is only written after a fix has been verified (the workflow / API is responsible for
calling `record_episodic(..., success=True)` only then), which is what keeps this memory
from becoming a garbage dump of unverified guesses.
"""

from __future__ import annotations

import hashlib
import math
import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import EpisodicMemory

_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_CJK_RE = re.compile(r"[一-鿿]")
EMBED_DIM = 64


def tokens(text: str) -> list[str]:
    lowered = (text or "").lower()
    out = _TOKEN_RE.findall(lowered)
    cjk = _CJK_RE.findall(lowered)
    out.extend("".join(cjk[i : i + 2]) for i in range(len(cjk) - 1))
    return out


def embed(text: str) -> list[float]:
    """Hashed character-bigram embedding, L2-normalised (deterministic across processes)."""
    vector = [0.0] * EMBED_DIM
    for token in tokens(text):
        digest = hashlib.sha1(token.encode("utf-8")).digest()
        idx = digest[0] % EMBED_DIM
        sign = 1.0 if digest[1] % 2 == 0 else -1.0
        vector[idx] += sign
    norm = math.sqrt(sum(v * v for v in vector))
    if norm:
        vector = [v / norm for v in vector]
    return vector


def cosine(a: list[float] | None, b: list[float] | None) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    return max(0.0, sum(x * y for x, y in zip(a, b)))


def overlap_score(query: str, candidate: str) -> float:
    q = set(tokens(query))
    c = set(tokens(candidate))
    if not q or not c:
        return 0.0
    return len(q & c) / math.sqrt(len(q) * len(c))


def similarity(query: str, memory: EpisodicMemory) -> float:
    """Hybrid retrieval score in [0, 1]."""
    parts = (memory.error_signature, memory.code_pattern, memory.root_cause, memory.fix_strategy)
    haystack = " ".join(part for part in parts if part)
    vector = memory.embedding if isinstance(memory.embedding, list) else embed(haystack)
    return 0.65 * cosine(embed(query), vector) + 0.35 * overlap_score(query, haystack)


async def record_episodic(
    session: AsyncSession,
    *,
    framework: str,
    error_signature: str,
    code_pattern: str = "",
    root_cause: str = "",
    fix_strategy: str = "",
    success: bool = True,
) -> EpisodicMemory:
    """Insert or update one verified experience.

    `success=True` means the fix was validated (compile / AST / placeholder checks passed);
    it increments `success_count`. Callers must not record unverified guesses.
    """
    signature = (error_signature or "").strip()[:255]
    if not signature:
        raise ValueError("error_signature is required")
    row = (
        await session.execute(
            select(EpisodicMemory).where(
                EpisodicMemory.framework == framework,
                EpisodicMemory.error_signature == signature,
                EpisodicMemory.is_active.is_(True),
            )
        )
    ).scalar_one_or_none()
    haystack = " ".join(part for part in (signature, code_pattern, root_cause, fix_strategy) if part)
    if row is None:
        row = EpisodicMemory(
            framework=framework,
            error_signature=signature,
            code_pattern=code_pattern,
            root_cause=root_cause,
            fix_strategy=fix_strategy,
            embedding=embed(haystack),
            hit_count=0,
            success_count=1 if success else 0,
            fail_count=0 if success else 1,
        )
        session.add(row)
        await session.flush()
        return row
    if code_pattern:
        row.code_pattern = code_pattern
    if root_cause:
        row.root_cause = root_cause
    if fix_strategy:
        row.fix_strategy = fix_strategy
    row.embedding = embed(haystack)
    if success:
        row.success_count = (row.success_count or 0) + 1
    else:
        row.fail_count = (row.fail_count or 0) + 1
    await session.flush()
    return row


async def recall_episodic(
    session: AsyncSession,
    *,
    framework: str,
    error_text: str,
    limit: int = 3,
    min_score: float = 0.05,
) -> list[EpisodicMemory]:
    """Top-K verified experiences for this framework + error text (increments hit_count)."""
    rows = (
        (
            await session.execute(
                select(EpisodicMemory).where(
                    EpisodicMemory.framework == framework, EpisodicMemory.is_active.is_(True)
                )
            )
        )
        .scalars()
        .all()
    )
    scored: list[tuple[float, EpisodicMemory]] = []
    for row in rows:
        score = similarity(error_text, row)
        if score >= min_score:
            scored.append((score, row))
    scored.sort(key=lambda item: item[0], reverse=True)
    top = [row for _, row in scored[: max(1, limit)]]
    for row in top:
        row.hit_count = (row.hit_count or 0) + 1
    if top:
        await session.flush()
    return top


async def list_episodic_memories(
    session: AsyncSession, *, framework: str | None = None, q: str | None = None, limit: int = 50
) -> list[EpisodicMemory]:
    stmt = select(EpisodicMemory).where(EpisodicMemory.is_active.is_(True))
    if framework:
        stmt = stmt.where(EpisodicMemory.framework == framework)
    rows = list((await session.execute(stmt.order_by(EpisodicMemory.updated_at.desc()).limit(500))).scalars())
    if q:
        needle = q.lower()
        rows = [
            row
            for row in rows
            if needle in row.error_signature.lower()
            or needle in (row.root_cause or "").lower()
            or needle in (row.fix_strategy or "").lower()
        ]
    return rows[: max(1, limit)]
