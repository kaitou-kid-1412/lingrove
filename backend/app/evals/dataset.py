"""Ground-truth datasets for the offline evaluation harness (M4).

Every demo fixture ships a ground_truth.json that lists:

* expect - text sites that MUST be internationalised;
* reject - sites that MUST stay untouched (logs, comments, tests, enum labels, ...).

The harness scores both the agent pipeline and the rule-only baseline against these files.
Matching follows the fixture contract: a site is covered by a scanner candidate from the same
file when the site text is a substring of the candidate text, or equals its normalised
template (interpolated expressions become {{placeholder}} markers).

Reject entries whose reason mentions "debatable" stay in the dataset for reporting but are
excluded from scoring: the demo-react-ts fixture notes that the mock classifier deliberately
disagrees on them and the case is out of the benchmark until a real model is wired in.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# backend/app/evals/dataset.py -> parents[3] is the repository root (the one holding fixtures/).
FIXTURES_DIR = Path(__file__).resolve().parents[3] / "fixtures"

DEFAULT_FIXTURES: tuple[str, ...] = ("demo-react-ts", "demo-vue3", "demo-springboot")

FRAMEWORK_BY_FIXTURE: dict[str, str] = {
    "demo-react-ts": "react",
    "demo-vue3": "vue",
    "demo-springboot": "springboot",
}

SUPPORTED_FRAMEWORKS: tuple[str, ...] = ("react", "vue", "springboot")

_EXCLUDED_REASON_MARKERS = ("debatable",)


@dataclass(frozen=True)
class GroundTruthSite:
    """One expected or rejected copy site from a fixture ground truth."""

    file: str
    text: str
    kind: str = ""
    reason: str = ""
    scored: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "text": self.text,
            "kind": self.kind,
            "reason": self.reason,
            "scored": self.scored,
        }


@dataclass
class EvalCase:
    """One benchmark fixture: its repository, framework and ground-truth sites."""

    name: str
    repo: Path
    framework: str
    source_lang: str = "zh-CN"
    expect: list[GroundTruthSite] = field(default_factory=list)
    reject: list[GroundTruthSite] = field(default_factory=list)
    description: str = ""
    notes: str = ""

    @property
    def scored_expect(self) -> list[GroundTruthSite]:
        return [site for site in self.expect if site.scored]

    @property
    def scored_reject(self) -> list[GroundTruthSite]:
        return [site for site in self.reject if site.scored]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "repo": str(self.repo),
            "framework": self.framework,
            "source_lang": self.source_lang,
            "expect": len(self.expect),
            "reject": len(self.reject),
            "scored_expect": len(self.scored_expect),
            "scored_reject": len(self.scored_reject),
        }


def fixtures_dir(path: Path | str | None = None) -> Path:
    """Resolve the fixtures root, defaulting to the repository's fixtures/ directory."""
    root = Path(path) if path is not None else FIXTURES_DIR
    if not root.is_dir():
        raise FileNotFoundError(f"fixtures directory not found: {root}")
    return root


def list_fixtures(path: Path | str | None = None) -> list[str]:
    """Names of every fixture that ships a ground_truth.json.

    DEFAULT_FIXTURES keeps its declared order (react, vue, springboot) so evaluation summaries
    are stable; fixtures discovered outside that list are appended alphabetically.
    """
    root = fixtures_dir(path)
    found = {
        item.parent.name
        for item in root.glob("*/ground_truth.json")
        if item.parent.name in FRAMEWORK_BY_FIXTURE
    }
    ordered = [name for name in DEFAULT_FIXTURES if name in found]
    ordered.extend(sorted(found - set(DEFAULT_FIXTURES)))
    return ordered or list(DEFAULT_FIXTURES)


def _parse_site(raw: Any, *, role: str) -> GroundTruthSite:
    if not isinstance(raw, dict):
        raise ValueError(f"invalid {role} entry (expected an object): {raw!r}")
    file = str(raw.get("file") or "").strip()
    text = str(raw.get("text") or "").strip()
    if not file or not text:
        raise ValueError(f"invalid {role} entry (file/text required): {raw!r}")
    reason = str(raw.get("reason") or "")
    # Only reject entries can be excluded from scoring, and only when the fixture flags them.
    excluded = any(marker in reason.lower() for marker in _EXCLUDED_REASON_MARKERS)
    scored = role == "expect" or not excluded
    return GroundTruthSite(
        file=file,
        text=text,
        kind=str(raw.get("kind") or ""),
        reason=reason,
        scored=scored,
    )


def load_case(name: str, path: Path | str | None = None) -> EvalCase:
    """Load one fixture's ground truth into an EvalCase."""
    root = fixtures_dir(path)
    repo = root / name
    ground_truth = repo / "ground_truth.json"
    if not ground_truth.is_file():
        available = ", ".join(list_fixtures(path))
        raise ValueError(f"unknown evaluation fixture '{name}'; available: {available}")
    try:
        raw = json.loads(ground_truth.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid ground truth for '{name}': {exc}") from exc
    framework = str(raw.get("framework") or FRAMEWORK_BY_FIXTURE.get(name, ""))
    if framework not in SUPPORTED_FRAMEWORKS:
        raise ValueError(f"fixture '{name}' declares unsupported framework: {framework!r}")
    expect = [_parse_site(item, role="expect") for item in raw.get("expect") or []]
    reject = [_parse_site(item, role="reject") for item in raw.get("reject") or []]
    if not expect:
        raise ValueError(f"fixture '{name}' has no expect sites")
    return EvalCase(
        name=name,
        repo=repo,
        framework=framework,
        source_lang=str(raw.get("source_lang") or "zh-CN"),
        expect=expect,
        reject=reject,
        description=str(raw.get("description") or ""),
        notes=str(raw.get("notes") or ""),
    )


def load_cases(names: Sequence[str] | None = None, path: Path | str | None = None) -> list[EvalCase]:
    """Load the selected fixtures (all discovered ones when names is None)."""
    selected = list(names) if names is not None else list_fixtures(path)
    seen: set[str] = set()
    cases: list[EvalCase] = []
    for raw_name in selected:
        name = str(raw_name).strip()
        if not name or name in seen:
            continue
        seen.add(name)
        cases.append(load_case(name, path))
    if not cases:
        raise ValueError("no evaluation fixtures selected")
    return cases
