"""Context engineering for the ReAct loop.

Two responsibilities:
  1. Build the message list in a Prefix-Cache-friendly order: everything stable goes first
     (system prompt, tool schemas, loaded skill, project memory), everything volatile last
     (working state, recalled episodes, recent turns). The LLM provider can then reuse the
     cached prefix across steps instead of re-billing it.
  2. Keep the volatile tail within a token budget by trimming from the lowest priority up,
     summarising older turns instead of dropping them silently.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from app.core.config import get_settings
from app.core.security import redact
from app.core.tokens import estimate_tokens_json

# Compile-log compaction: keep the lines that carry the actual diagnosis.
_ERROR_LINE = re.compile(r"(?i)\b(error|fatal|TS\d{4,}|exception|cannot find|is not|unexpected|failed)\b")
_LOCATOR = re.compile(r"^(.+?:\d+(:\d+)?|.*\.(?:ts|tsx|js|jsx|vue|java))\s*[:\-]?\s*", re.MULTILINE)


@dataclass
class ContextBudget:
    max_tokens: int
    recent_rounds: int
    artifact_inline_limit: int

    @classmethod
    def from_settings(cls) -> ContextBudget:
        s = get_settings()
        return cls(
            max_tokens=s.context_max_tokens,
            recent_rounds=s.context_recent_rounds,
            artifact_inline_limit=s.artifact_inline_token_limit,
        )


def compact_log(text: str, *, max_lines: int = 60) -> str:
    """Extract diagnostic lines (and their neighbours) from a long compiler log.

    A naive head-truncation drops the root cause when it sits in the middle; this keeps the
    `error`/`TSxxxx`/`file:line` lines with 2 lines of context around each.
    """
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text
    keep: set[int] = set()
    for i, ln in enumerate(lines):
        if _ERROR_LINE.search(ln) or _LOCATOR.match(ln):
            for j in range(max(0, i - 2), min(len(lines), i + 3)):
                keep.add(j)
    if not keep:
        keep = set(range(min(len(lines), max_lines)))
    ordered = sorted(keep)
    out: list[str] = []
    prev = None
    for i in ordered:
        if prev is not None and i != prev + 1:
            out.append(f"... ({i - prev - 1} lines omitted) ...")
        out.append(lines[i])
        prev = i
    if len(out) > max_lines * 2:
        out = out[:max_lines] + [f"... ({len(out) - max_lines} more diagnostic lines) ..."]
    total_omitted = len(lines) - len(keep)
    out.append(f"[log compacted: {len(lines)} lines -> {len(keep)} kept, {total_omitted} omitted]")
    return "\n".join(out)


def shrink_tool_output(text: str, limit_tokens: int, artifact_id: str = "") -> dict[str, Any]:
    """Return a compact summary for oversized tool output, plus the artifact id to page it."""
    tokens = len(text) // 4
    if tokens <= limit_tokens:
        return {"inline": text, "artifact_id": artifact_id, "truncated": False}
    lines = text.splitlines()
    head = "\n".join(lines[:40])
    summary = {
        "inline": (
            f"{head}\n... [output truncated: {len(lines)} lines, ~{tokens} tokens] "
            f"use read_artifact(artifact_id='{artifact_id}', offset, limit) to page through"
        ),
        "artifact_id": artifact_id,
        "truncated": True,
        "total_lines": len(lines),
    }
    return summary


@dataclass
class Turn:
    role: str
    content: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    tool_call_id: str = ""
    name: str = ""


class ContextManager:
    def __init__(self, budget: ContextBudget | None = None) -> None:
        self.budget = budget or ContextBudget.from_settings()
        self.stable_prefix: list[dict[str, Any]] = []
        self.history: list[Turn] = []
        self._prefix_tokens = 0

    # ------------------------------------------------------------------ stable prefix
    def set_system(self, text: str) -> None:
        self.stable_prefix = [{"role": "system", "content": redact(text)}]
        self._prefix_tokens = estimate_tokens_json(self.stable_prefix)

    def append_to_prefix(self, role: str, content: str) -> None:
        """Add stable material (loaded skill, project memory) to the cacheable prefix."""
        self.stable_prefix.append({"role": role, "content": redact(content)})
        self._prefix_tokens = estimate_tokens_json(self.stable_prefix)

    @property
    def prefix_tokens(self) -> int:
        return self._prefix_tokens

    # ------------------------------------------------------------------ volatile tail
    def add(self, turn: Turn) -> None:
        self.history.append(turn)

    def summarise_older(self, keep_rounds: int) -> tuple[list[dict[str, Any]], str]:
        """Return (recent messages, one-paragraph summary of everything older).

        The suffix must stay a VALID OpenAI conversation: a tool message may never appear
        without its preceding assistant tool_calls message. We therefore select complete
        assistant rounds from the end (a round may carry several parallel tool responses)
        instead of slicing by a fixed message count, then drop any leading orphan tool turns.
        """
        keep = max(1, keep_rounds)
        if not self.history:
            return [], ""
        selected: list[Turn] = []
        assistant_rounds = 0
        for turn in reversed(self.history):
            selected.append(turn)
            if turn.role == "assistant":
                assistant_rounds += 1
                if assistant_rounds >= keep:
                    break
        selected.reverse()
        # An assistant round can be preceded by tool messages belonging to an older assistant
        # whose message was cut off; such orphan tool turns are invalid, so drop them.
        while selected and selected[0].role == "tool":
            selected.pop(0)
        # The same can happen for an assistant message whose tool responses were cut in the
        # middle of a round: only keep it when all of its tool_call_ids are present after it.
        while selected and selected[0].role == "assistant" and selected[0].tool_calls:
            expected = {call.get("id") for call in selected[0].tool_calls}
            seen = {turn.tool_call_id for turn in selected[1:] if turn.role == "tool"}
            if expected and not expected <= seen:
                selected.pop(0)
            else:
                break
        older = self.history[: len(self.history) - len(selected)]
        if not older:
            return [self._to_msg(t) for t in selected], ""
        parts: list[str] = []
        for t in older:
            if t.role == "assistant" and t.tool_calls:
                names = ", ".join(
                    tc.get("function", {}).get("name", tc.get("name", "?")) for tc in t.tool_calls
                )
                parts.append(f"called {names}")
            elif t.role == "tool":
                first = t.content.strip().splitlines()[0] if t.content.strip() else ""
                parts.append(f"-> {first[:80]}")
        summary = "Earlier steps: " + "; ".join(parts)
        return [self._to_msg(t) for t in selected], summary

    # ------------------------------------------------------------------ assembly
    def build(self, working_state: dict[str, Any], recalled: list[str] | None = None) -> list[dict[str, Any]]:
        """Assemble the final message list: [stable prefix][dynamic tail within budget]."""
        recent, older_summary = self.summarise_older(self.budget.recent_rounds)
        tail: list[dict[str, Any]] = []
        if older_summary:
            tail.append({"role": "system", "content": older_summary})
        if recalled:
            tail.append(
                {
                    "role": "system",
                    "content": "Recalled experience:\n" + "\n".join(f"- {r}" for r in recalled),
                }
            )
        tail.append(
            {
                "role": "system",
                "content": "Working state:\n" + json.dumps(working_state, ensure_ascii=False, default=str),
            }
        )
        head = [*tail]
        tail.extend(recent)
        # Trim the lowest priority (oldest complete rounds) until we fit. Dropping a single
        # message could orphan tool responses, so drop the whole assistant round instead.
        budget_left = self.budget.max_tokens - self._prefix_tokens
        while tail and estimate_tokens_json(tail) > budget_left and len(recent) > 1:
            recent = recent[1:]
            while recent and recent[0].role == "tool":
                recent.pop(0)
            tail = [*head, *recent]
        return [*self.stable_prefix, *tail]

    @staticmethod
    def _to_msg(t: Turn) -> dict[str, Any]:
        msg: dict[str, Any] = {"role": t.role, "content": redact(t.content)}
        if t.tool_calls:
            msg["tool_calls"] = t.tool_calls
        if t.tool_call_id:
            msg["tool_call_id"] = t.tool_call_id
        if t.name:
            msg["name"] = t.name
        return msg
