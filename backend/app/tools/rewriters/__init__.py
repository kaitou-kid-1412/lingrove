"""Deterministic source rewriters."""

from app.tools.rewriters.base import FileRewriteResult, RewriteDecision
from app.tools.rewriters.java_rewriter import SpringRewriter
from app.tools.rewriters.react_rewriter import ReactRewriter
from app.tools.rewriters.vue_rewriter import VueRewriter

REWRITERS = {"react": ReactRewriter, "vue": VueRewriter, "springboot": SpringRewriter}


def get_rewriter(framework: str, **kwargs):
    """`kwargs` are framework-specific options, e.g. SpringRewriter(i18n_import=...)."""
    try:
        return REWRITERS[framework](**kwargs)
    except KeyError as exc:
        raise ValueError(f"unsupported framework: {framework}") from exc


__all__ = [
    "FileRewriteResult",
    "ReactRewriter",
    "RewriteDecision",
    "SpringRewriter",
    "VueRewriter",
    "get_rewriter",
]
