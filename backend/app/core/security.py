"""Secrets handling: token encryption at rest and credential redaction in logs/prompts."""

from __future__ import annotations

import re
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import get_settings

# Patterns for credentials that must never reach logs, traces, SSE payloads or LLM prompts.
_REDACTION_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Git hosting tokens (GitLab PAT glpat-..., GitHub ghp_/gho_/github_pat_)
    (re.compile(r"\bglpat-[A-Za-z0-9_\-]{10,}\b"), "glpat-***"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{10,}\b"), "github_pat_***"),
    (re.compile(r"\bgh[pos]_[A-Za-z0-9]{20,}\b"), "gh***"),
    # Generic bearer / token / api key assignments
    (re.compile(r"(?i)\b(Bearer)\s+[A-Za-z0-9._\-]{10,}"), r"\1 ***"),
    (
        re.compile(
            r"(?i)\b(api[_-]?key|access[_-]?token|secret|password)\b(\s*[:=]\s*)(['\"]?)[^\s'\",}]{4,}"
        ),
        r"\1\2***",
    ),
    # Credentials embedded in URLs (https://user:token@host/...)
    (re.compile(r"(https?://)([^/\s:@]+):([^/\s@]+)@", re.IGNORECASE), r"\1\2:***@"),
    # OpenAI-style keys
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b"), "sk-***"),
]


def redact(text: str) -> str:
    """Mask credential-looking substrings. Applied at every log/trace/prompt boundary."""
    if not text:
        return text
    for pattern, repl in _REDACTION_PATTERNS:
        text = pattern.sub(repl, text)
    return text


@lru_cache
def _fernet() -> Fernet:
    key = get_settings().secret_key.strip()
    try:
        return Fernet(key.encode())
    except (ValueError, TypeError) as exc:  # pragma: no cover - misconfiguration guard
        raise RuntimeError(
            "SECRET_KEY is not a valid Fernet key. Generate one with: "
            'python -c "from cryptography.fernet import Fernet; '
            'print(Fernet.generate_key().decode())"'
        ) from exc


def encrypt_secret(plain: str) -> str:
    if not plain:
        return ""
    return _fernet().encrypt(plain.encode()).decode()


def decrypt_secret(cipher: str) -> str:
    if not cipher:
        return ""
    try:
        return _fernet().decrypt(cipher.encode()).decode()
    except InvalidToken as exc:
        raise RuntimeError("Unable to decrypt stored secret: SECRET_KEY changed or data corrupted") from exc
