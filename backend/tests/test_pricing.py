"""Pricing table: DeepSeek V4.1 flash/v4-pro rates and peak-hour multiplier."""

from __future__ import annotations

from datetime import datetime, timezone

from app.core.tokens import (
    DEEPSEEK_PEAK_MULTIPLIER,
    UsageAccumulator,
    is_deepseek_peak,
    price_for,
)

OFFPEAK = datetime(2026, 12, 2, 5, 30, tzinfo=timezone.utc)   # Wednesday 05:30 UTC
PEAK = datetime(2026, 12, 2, 2, 30, tzinfo=timezone.utc)      # Wednesday 02:30 UTC
WEEKEND = datetime(2026, 12, 5, 2, 30, tzinfo=timezone.utc)   # Saturday peak window


def test_peak_window_detection():
    assert is_deepseek_peak(OFFPEAK) is False
    assert is_deepseek_peak(PEAK) is True
    assert is_deepseek_peak(WEEKEND) is False


def test_flash_and_pro_prices():
    assert price_for("deepseek-flash", OFFPEAK) == (0.15, 0.003, 0.60)
    assert price_for("deepseek-chat", OFFPEAK) == (0.15, 0.003, 0.60)  # legacy alias
    assert price_for("deepseek-v4-pro", OFFPEAK) == (0.66, 0.022, 1.98)
    assert price_for("deepseek-flash", PEAK) == (
        0.15 * DEEPSEEK_PEAK_MULTIPLIER,
        0.003 * DEEPSEEK_PEAK_MULTIPLIER,
        0.60 * DEEPSEEK_PEAK_MULTIPLIER,
    )


def test_non_deepseek_prices_ignore_peak():
    assert price_for("gpt-4o-mini", PEAK) == price_for("gpt-4o-mini", OFFPEAK)


def test_unknown_model_falls_back_to_default():
    assert price_for("some-unknown-model", OFFPEAK) == (0.50, 0.10, 1.50)


def test_accumulator_uses_price_for(monkeypatch):
    import app.core.tokens as tokens

    monkeypatch.setattr(tokens, "price_for", lambda model, now=None: (0.15, 0.003, 0.60))
    acc = UsageAccumulator(model="deepseek-chat")
    usage = acc.record(prompt_tokens=1_000_000, completion_tokens=1_000_000)
    assert usage.cost_usd == 0.75
