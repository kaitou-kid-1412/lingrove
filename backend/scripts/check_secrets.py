"""Fail when a real credential ever reaches the index (forgotten key, .env committed twice...).

Run as a pre-commit hook (.pre-commit-config.yaml) or manually in CI. Pattern-based: it does not
need to know the secret, so a leaked key is caught before `git push`.
"""

from __future__ import annotations

import re
import sys

PATTERNS = [
    (re.compile(r"sk-[A-Za-z0-9]{24,}"), "OpenAI/DeepSeek style API key"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "AWS access key id"),
    (re.compile(r"ghp_[A-Za-z0-9]{30,}"), "GitHub personal access token"),
    (re.compile(r"glpat-[A-Za-z0-9_-]{18,}"), "GitLab personal access token"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "private key block"),
]
# Local-only fixtures may legitimately look like secrets.
ALLOW = ("tests/", "fixtures/", "docs/")


def main(paths: list[str]) -> int:
    hits: list[str] = []
    for path in paths:
        if any(part in path for part in ALLOW):
            continue
        try:
            with open(path, encoding="utf-8", errors="ignore") as handle:
                text = handle.read()
        except OSError:
            continue
        for line_no, line in enumerate(text.splitlines(), 1):
            for pattern, label in PATTERNS:
                if pattern.search(line):
                    hits.append(f"{path}:{line_no}: {label}")
    if hits:
        print("Potential secrets detected (fix before committing):", file=sys.stderr)
        for hit in hits:
            print("  " + hit, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
