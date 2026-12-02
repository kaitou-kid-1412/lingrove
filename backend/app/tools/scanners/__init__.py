"""AST scanners for supported frameworks (one per framework, same `Candidate` output)."""

from app.tools.scanners.base import CJK_RE, Candidate
from app.tools.scanners.java_scanner import SpringScanner
from app.tools.scanners.react_scanner import ReactScanner
from app.tools.scanners.vue_scanner import VueScanner

SCANNERS = {"react": ReactScanner, "vue": VueScanner, "springboot": SpringScanner}

SUPPORTED_FRAMEWORKS = tuple(SCANNERS)


def get_scanner(framework: str):
    try:
        return SCANNERS[framework]()
    except KeyError as exc:
        raise ValueError(f"unsupported framework: {framework}") from exc


__all__ = [
    "Candidate",
    "CJK_RE",
    "ReactScanner",
    "SpringScanner",
    "VueScanner",
    "get_scanner",
    "SUPPORTED_FRAMEWORKS",
]
