"""Layered metrics for the evaluation harness (pure functions, no I/O).

Layers:
  L1 classification: precision / recall / F1 / false-positive rate against the ground truth.
  L2 pipeline:       build_passed, placeholder_ok, glossary_hit_rate, failure_category.
  L3 stability:      pass@k (at least one of k trials succeeds) and pass^k (all k succeed).

Ground-truth matching follows the fixture contract: a site is covered by a candidate from
the same file when the site text is a substring of the candidate text, or equals the
candidate's normalised template (interpolated expressions become {{placeholder}} markers).
Scores are counted over ground-truth SITES, not over candidates.

pass@k uses the unbiased estimator from the Codex/HumanEval report:

    pass@k = 1 - C(n - c, k) / C(n, k)

where n is the number of trials, c the number of passing trials and k the requested budget.
pass^k is the stricter "all k trials pass" probability, estimated as (c / n) ** k.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from math import comb
from typing import Any

from app.evals.dataset import GroundTruthSite

FAILURE_CATEGORIES: tuple[str, ...] = (
    "SCAN_MISS",
    "CLASSIFY_FP",
    "REWRITE_SYNTAX",
    "PLACEHOLDER_MISMATCH",
    "LOOP_ABORT",
)

# Term glossary used by the deterministic mock translator. A translation "hits" a term when
# the target text contains the expected English fragment (case-insensitive); this is an L2
# proxy for terminology consistency, not a semantic judgement.
DEFAULT_GLOSSARY: dict[str, str] = {
    "登录": "log in",
    "用户名": "username",
    "密码": "password",
    "删除": "delete",
    "编辑": "edit",
    "保存": "save",
    "取消": "cancel",
    "状态": "status",
    "操作": "actions",
    "暂无数据": "no data",
    "成功": "success",
    "失败": "failed",
    "金额": "amount",
    "订单": "order",
    "欢迎": "welcome",
    "加载中": "loading",
    "首页": "home",
    "设置": "settings",
}


def mean(values: Iterable[float]) -> float:
    """Arithmetic mean rounded to 6 decimals (0.0 for an empty sequence)."""
    numbers = [float(value) for value in values]
    return round(sum(numbers) / len(numbers), 6) if numbers else 0.0


def _ratio(numerator: float, denominator: float, *, default: float = 0.0) -> float:
    return round(numerator / denominator, 6) if denominator else default


@dataclass(frozen=True)
class CandidateView:
    """The minimal candidate projection the metrics need."""

    id: str
    file: str
    text: str
    template: str = ""


def candidate_view(candidate: Any) -> CandidateView:
    """Accept a scanner Candidate, an EvalResult-like row dict or an existing view."""
    if isinstance(candidate, CandidateView):
        return candidate
    if isinstance(candidate, dict):
        return CandidateView(
            id=str(candidate.get("id") or ""),
            file=str(candidate.get("file") or ""),
            text=str(candidate.get("text") or ""),
            template=str(candidate.get("template") or ""),
        )
    return CandidateView(
        id=str(getattr(candidate, "id", "") or ""),
        file=str(getattr(candidate, "file", "") or ""),
        text=str(getattr(candidate, "text", "") or ""),
        template=str(getattr(candidate, "template", "") or ""),
    )


def candidate_views(candidates: Iterable[Any]) -> list[CandidateView]:
    return [candidate_view(candidate) for candidate in candidates]


def matching_candidates(
    site: GroundTruthSite, candidates: Sequence[CandidateView]
) -> list[CandidateView]:
    """Candidates from the site's file whose text/template covers the site text."""
    return [
        candidate
        for candidate in candidates
        if candidate.file == site.file
        and (site.text in candidate.text or (candidate.template and site.text == candidate.template))
    ]


@dataclass
class GroundTruthScore:
    """L1 classification metrics for one fixture/trial."""

    expected_total: int = 0
    expected_hit: int = 0
    rejected_total: int = 0
    rejected_approved: int = 0
    missed_expect: list[dict[str, Any]] = field(default_factory=list)
    false_positive_sites: list[dict[str, Any]] = field(default_factory=list)

    @property
    def true_positive(self) -> int:
        return self.expected_hit

    @property
    def false_negative(self) -> int:
        return self.expected_total - self.expected_hit

    @property
    def false_positive(self) -> int:
        return self.rejected_approved

    @property
    def true_negative(self) -> int:
        return self.rejected_total - self.rejected_approved

    @property
    def precision(self) -> float:
        return _ratio(self.true_positive, self.true_positive + self.false_positive)

    @property
    def recall(self) -> float:
        return _ratio(self.true_positive, self.true_positive + self.false_negative)

    @property
    def f1(self) -> float:
        precision, recall = self.precision, self.recall
        return _ratio(2 * precision * recall, precision + recall)

    @property
    def false_positive_rate(self) -> float:
        return _ratio(self.false_positive, self.false_positive + self.true_negative)

    def to_dict(self) -> dict[str, Any]:
        return {
            "expected_total": self.expected_total,
            "expected_hit": self.expected_hit,
            "rejected_total": self.rejected_total,
            "rejected_approved": self.rejected_approved,
            "true_positive": self.true_positive,
            "false_negative": self.false_negative,
            "false_positive": self.false_positive,
            "true_negative": self.true_negative,
            "precision": self.precision,
            "recall": self.recall,
            "f1": self.f1,
            "false_positive_rate": self.false_positive_rate,
            "missed_expect": self.missed_expect,
            "false_positive_sites": self.false_positive_sites,
        }


def score_ground_truth(
    expect: Sequence[GroundTruthSite],
    reject: Sequence[GroundTruthSite],
    candidates: Iterable[Any],
    approved_ids: Iterable[str],
) -> GroundTruthScore:
    """Compare approved candidates with the fixture ground truth.

    expect sites are true positives when at least one matching candidate was approved.
    reject sites are false positives when at least one matching candidate was approved.
    Sites with scored=False are reported by no metric (see dataset.py).
    """
    pool = candidate_views(candidates)
    approved = {str(candidate_id) for candidate_id in approved_ids}

    expect_hits = 0
    missed: list[dict[str, Any]] = []
    for site in expect:
        if not site.scored:
            continue
        matched = matching_candidates(site, pool)
        if any(candidate.id in approved for candidate in matched):
            expect_hits += 1
        else:
            missed.append(site.to_dict())

    rejected_approved = 0
    false_positives: list[dict[str, Any]] = []
    for site in reject:
        if not site.scored:
            continue
        matched = matching_candidates(site, pool)
        if any(candidate.id in approved for candidate in matched):
            rejected_approved += 1
            false_positives.append(site.to_dict())

    return GroundTruthScore(
        expected_total=sum(1 for site in expect if site.scored),
        expected_hit=expect_hits,
        rejected_total=sum(1 for site in reject if site.scored),
        rejected_approved=rejected_approved,
        missed_expect=missed,
        false_positive_sites=false_positives,
    )


def build_passed(validation: dict[str, Any] | None) -> bool:
    """L2 gate: the rewritten tree parses and the validator reports success."""
    if not validation or not validation.get("passed"):
        return False
    return not validation.get("syntax_errors")


def placeholder_ok(validation: dict[str, Any] | None) -> bool:
    """L2 gate: every {{placeholder}} set matches across languages (no mismatch reported)."""
    if validation is None:
        return False
    return not validation.get("placeholder_mismatches")


def glossary_hit_rate(
    entries: dict[str, str],
    translations: dict[str, dict[str, str]],
    glossary: dict[str, str] | None = None,
    target_langs: Sequence[str] | None = None,
) -> float:
    """Share of applicable glossary terms whose expected translation appears in the packs.

    Applicability is per (key, term): the term must occur in the key's source text. A pair
    counts as a hit when any target translation contains the expected fragment. Returns 1.0
    when no glossary term applies (nothing to violate).
    """
    terms = DEFAULT_GLOSSARY if glossary is None else glossary
    if not terms:
        return 1.0
    langs = list(target_langs) if target_langs else []
    hits = 0
    applicable = 0
    for key, source in entries.items():
        if not source:
            continue
        per_lang = translations.get(key) or {}
        if langs:
            texts = [str(per_lang.get(lang) or "") for lang in langs]
        else:
            texts = [str(text or "") for text in per_lang.values()]
        for term, expected in terms.items():
            if term not in source:
                continue
            applicable += 1
            wanted = expected.lower()
            if any(wanted in text.lower() for text in texts):
                hits += 1
    return _ratio(hits, applicable, default=1.0)


def failure_category(
    *,
    expect_total: int = 0,
    expect_hit: int = 0,
    false_positives: int = 0,
    validation: dict[str, Any] | None = None,
    loop_aborted: bool = False,
) -> str:
    """Single dominant failure category for one trial ("" when everything passed).

    Precedence: LOOP_ABORT > SCAN_MISS > CLASSIFY_FP > REWRITE_SYNTAX > PLACEHOLDER_MISMATCH.
    SCAN_MISS covers any expected site that was never internationalised (the scanner missed
    it or the classifier rejected it). Missing keys / residual CJK are rewrite defects, so
    they share REWRITE_SYNTAX with parse errors (they all mean the written tree is not sound).
    """
    if loop_aborted:
        return "LOOP_ABORT"
    if expect_hit < expect_total:
        return "SCAN_MISS"
    if false_positives:
        return "CLASSIFY_FP"
    if validation is None:
        return "REWRITE_SYNTAX"
    if validation.get("syntax_errors") or validation.get("missing_keys") or validation.get("residual_cjk"):
        return "REWRITE_SYNTAX"
    if validation.get("placeholder_mismatches"):
        return "PLACEHOLDER_MISMATCH"
    if not validation.get("passed"):
        return "REWRITE_SYNTAX"
    return ""


def failure_distribution(categories: Iterable[str]) -> dict[str, int]:
    """Histogram over failure categories plus a "none" bucket for passed trials."""
    distribution = {category: 0 for category in FAILURE_CATEGORIES}
    distribution["none"] = 0
    for category in categories:
        key = category or "none"
        distribution[key] = distribution.get(key, 0) + 1
    return distribution


def _validate_trials(n: int, c: int, k: int) -> None:
    if n <= 0:
        raise ValueError("n (number of trials) must be >= 1")
    if k <= 0:
        raise ValueError("k must be >= 1")
    if c < 0 or c > n:
        raise ValueError("c (number of passing trials) must be between 0 and n")


def pass_at_k(n: int, c: int, k: int) -> float:
    """Unbiased pass@k estimator: probability that at least one of k trials passes."""
    _validate_trials(n, c, k)
    if c == 0:
        return 0.0
    if k > n:
        # Not enough independent trials to draw k from: fall back to the empirical pass rate.
        return round(c / n, 6)
    return round(1.0 - comb(n - c, k) / comb(n, k), 6)


def pass_hat_k(n: int, c: int, k: int) -> float:
    """pass^k: probability that all k trials pass, estimated as (c / n) ** k."""
    _validate_trials(n, c, k)
    return round((c / n) ** k, 6)
