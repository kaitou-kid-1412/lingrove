"""Guardrails for the ReAct loop: loop detection, budget fuses and tool risk classification.

Everything here is deterministic and runs BEFORE a tool executes, so a misbehaving model
can never reach a destructive action unnoticed.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum

from app.core.config import get_settings


class RiskLevel(str, Enum):
    READ_ONLY = "READ_ONLY"
    LOCAL_MUTATION = "LOCAL_MUTATION"
    REMOTE_MUTATION = "REMOTE_MUTATION"


class GuardrailError(Exception):
    """Raised when a guardrail blocks the loop. `code` identifies which one."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def canonical_args_hash(tool_name: str, args: dict) -> str:
    payload = json.dumps({"tool": tool_name, "args": args}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(payload.encode()).hexdigest()[:16]


@dataclass
class LoopState:
    recent: list[str] = field(default_factory=list)  # args hashes, oldest first
    last_signatures: list[str] = field(default_factory=list)  # validation error signatures
    nudges: int = 0

    def record(self, args_hash: str) -> None:
        self.recent.append(args_hash)
        if len(self.recent) > 10:
            self.recent.pop(0)

    def record_signature(self, sig: str) -> None:
        self.last_signatures.append(sig)
        if len(self.last_signatures) > 10:
            self.last_signatures.pop(0)


class LoopDetector:
    """Detects (a) the same tool+args being called repeatedly and (b) no progress on errors.

    Identical call 2x consecutively, or >=3x within the last 5 steps, triggers a reflective
    nudge; 3 identical error signatures in a row aborts the loop and hands over to a human.
    """

    def __init__(
        self,
        *,
        window: int = 5,
        max_repeat_in_window: int = 3,
        max_consecutive: int = 2,
        max_stalled: int = 3,
    ) -> None:
        self.window = window
        self.max_repeat_in_window = max_repeat_in_window
        self.max_consecutive = max_consecutive
        self.max_stalled = max_stalled

    def check_call(self, state: LoopState, tool_name: str, args: dict) -> str | None:
        """Return a nudge message when a repeat is detected, else None.

        `state.recent` holds hashes of calls made BEFORE this one, so "N consecutive" means
        the previous N-1 calls were all identical to the current one.
        """
        h = canonical_args_hash(tool_name, args)
        prior = state.recent[-self.window :]
        consecutive = len(prior) >= self.max_consecutive - 1 and all(
            x == h for x in prior[-(self.max_consecutive - 1) :]
        )
        in_window = prior.count(h) + 1 >= self.max_repeat_in_window
        state.record(h)
        if consecutive or in_window:
            state.nudges += 1
            return (
                f"You already called `{tool_name}` with identical arguments. "
                "Repeating it will produce the same result. Change strategy: inspect the "
                "actual error, read a different file, or finish with what you have."
            )
        return None

    def check_signature(self, state: LoopState, signature: str) -> bool:
        """Record a validation signature; return True when the loop is stalled (no progress)."""
        state.record_signature(signature)
        tail = state.last_signatures[-self.max_stalled :]
        return len(tail) == self.max_stalled and len(set(tail)) == 1


@dataclass
class Budget:
    max_steps: int
    max_tokens: int
    max_cost_usd: float
    steps: int = 0
    tokens: int = 0
    cost_usd: float = 0.0

    @classmethod
    def from_settings(cls) -> Budget:
        s = get_settings()
        return cls(
            max_steps=s.agent_max_steps,
            max_tokens=s.agent_max_tokens,
            max_cost_usd=s.agent_max_cost_usd,
        )

    def consume(self, *, tokens: int = 0, cost_usd: float = 0.0) -> None:
        self.steps += 1
        self.tokens += tokens
        self.cost_usd += cost_usd
        if self.steps > self.max_steps:
            raise GuardrailError("MAX_STEPS", f"agent exceeded max_steps={self.max_steps}")
        if self.tokens > self.max_tokens:
            raise GuardrailError("MAX_TOKENS", f"agent exceeded max_tokens={self.max_tokens}")
        if self.cost_usd > self.max_cost_usd:
            raise GuardrailError("MAX_COST", f"agent exceeded max_cost_usd={self.max_cost_usd}")


# Tools exposed to the ReAct loop, with their risk class. Anything not listed is READ_ONLY.
TOOL_RISK: dict[str, RiskLevel] = {
    "list_files": RiskLevel.READ_ONLY,
    "read_file": RiskLevel.READ_ONLY,
    "search_code": RiskLevel.READ_ONLY,
    "read_artifact": RiskLevel.READ_ONLY,
    "load_skill": RiskLevel.READ_ONLY,
    "finish_plan": RiskLevel.READ_ONLY,
    "write_file": RiskLevel.LOCAL_MUTATION,
}


def risk_of(tool_name: str) -> RiskLevel:
    return TOOL_RISK.get(tool_name, RiskLevel.READ_ONLY)
