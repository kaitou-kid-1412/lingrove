# Security Policy

## Supported versions

Lingrove is pre-1.0; security fixes land on `main` and the latest tagged release.

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Use GitHub's private vulnerability reporting:

1. Go to the repository's **Security** tab.
2. Click **Report a vulnerability**.
3. Include a description, reproduction steps and affected component.

You can expect an acknowledgement within a few days. Please give us reasonable time to ship a fix before public disclosure.

## Secret handling

- `backend/.env` contains provider keys and is gitignored.
- Tracked files are scanned in CI and by a pre-commit hook (`backend/scripts/check_secrets.py`).
- Clone/push tokens are injected per operation and are never persisted in `.git/config`.
- If you believe a credential was committed, revoke it immediately and open a private report.
