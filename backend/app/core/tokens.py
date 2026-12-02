"""Token estimation and cost accounting for LLM usage."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone


def estimate_tokens(text: str) -> int:
    """Cheap heuristic token counter (CJK chars ~1 token each, ~4 latin chars per token).

    Used for budgeting/truncation decisions before a real API response arrives; actual
    usage reported by the provider always overrides these estimates when available.
    """
    if not text:
        return 0
    cjk = sum(
        1
        for ch in text
        if "\u4e00" <= ch <= "\u9fff" or "\u3040" <= ch <= "\u30ff" or "\uac00" <= ch <= "\ud7af"
    )
    other = len(text) - cjk
    return cjk + math.ceil(other / 4)


def estimate_tokens_json(obj: object) -> int:
    return estimate_tokens(json.dumps(obj, ensure_ascii=False, default=str))


@dataclass
class TokenUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    cost_usd: float = 0.0

    def add(self, other: TokenUsage) -> None:
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.cached_tokens += other.cached_tokens
        self.cost_usd += other.cost_usd

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


# Per-million-token prices (USD, off-peak) for the current provider line-up.
# DeepSeek V4.1 official pricing (2026-12): deepseek-flash = $0.15 input / $0.60 output
# (cache hit $0.003); deepseek-v4-pro = $0.66 / $1.98 (cache hit $0.022).
# Peak hours (01:00-04:00 and 06:00-10:00 UTC, Mon-Fri) bill at 2x; see price_for().
# deepseek-chat is the legacy non-thinking alias of deepseek-flash (billed at Flash rates).
PRICING_TABLE: dict[str, tuple[float, float, float]] = {
    # model: (prompt, cached_prompt, completion)
    "default": (0.50, 0.10, 1.50),
    "deepseek-chat": (0.15, 0.003, 0.60),
    "deepseek-flash": (0.15, 0.003, 0.60),
    "deepseek-v4-flash": (0.15, 0.003, 0.60),
    "deepseek-v4-pro": (0.66, 0.022, 1.98),
    "deepseek-reasoner": (0.15, 0.003, 0.60),
    "gpt-4o-mini": (0.15, 0.075, 0.60),
    "gpt-4o": (2.50, 1.25, 10.00),
    "qwen-plus": (0.40, 0.08, 1.20),
    "glm-4-flash": (0.00, 0.00, 0.00),
    "glm-4-plus": (0.70, 0.14, 2.10),
}

DEEPSEEK_PEAK_MULTIPLIER = 2.0


def is_deepseek_peak(now: datetime | None = None) -> bool:
    """DeepSeek peak hours: 01:00-04:00 and 06:00-10:00 UTC, Monday-Friday.

    Chinese public holidays are excluded from peak billing by DeepSeek; this helper ignores
    them, so the estimate is a conservative upper bound on those days.
    """
    current = now or datetime.now(timezone.utc)
    if current.weekday() >= 5:
        return False
    return 1 <= current.hour < 4 or 6 <= current.hour < 10


def price_for(model: str, now: datetime | None = None) -> tuple[float, float, float]:
    """(prompt, cached_prompt, completion) USD per 1M tokens, applying peak multipliers."""
    prices = PRICING_TABLE.get(model, PRICING_TABLE["default"])
    if model.startswith("deepseek") and is_deepseek_peak(now):
        return (
            prices[0] * DEEPSEEK_PEAK_MULTIPLIER,
            prices[1] * DEEPSEEK_PEAK_MULTIPLIER,
            prices[2] * DEEPSEEK_PEAK_MULTIPLIER,
        )
    return prices


@dataclass
class UsageAccumulator:
    usage: TokenUsage = field(default_factory=TokenUsage)
    model: str = "unknown"

    def record(self, prompt_tokens: int, completion_tokens: int, cached_tokens: int = 0) -> TokenUsage:
        p, c_cached, c = price_for(self.model)
        uncached = max(prompt_tokens - cached_tokens, 0)
        cost = uncached / 1e6 * p + cached_tokens / 1e6 * c_cached + completion_tokens / 1e6 * c
        delta = TokenUsage(prompt_tokens, completion_tokens, cached_tokens, round(cost, 6))
        self.usage.add(delta)
        return delta
