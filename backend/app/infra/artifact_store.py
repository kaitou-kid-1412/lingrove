"""Artifact storage: large tool outputs are persisted to disk and referenced by id.

Local filesystem implementation now; swap for S3/OSS/MinIO by implementing ArtifactStore.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Protocol

from app.core.config import get_settings


class ArtifactStore(Protocol):
    def save(self, task_id: str, name: str, content: str) -> str: ...
    def save_json(self, task_id: str, name: str, payload: object) -> str: ...
    def load(self, artifact_id: str) -> str: ...
    def load_json(self, artifact_id: str) -> object: ...
    def page_text(self, artifact_id: str, offset: int, limit: int) -> dict: ...


class LocalArtifactStore:
    """Content-addressed files under `<data_dir>/artifacts/<task_id>/<artifact_id>.txt`."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root else get_settings().artifact_root
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, task_id: str, artifact_id: str) -> Path:
        # Path-traversal guard: only safe identifiers may reach the filesystem.
        if not task_id.isalnum() or not artifact_id.replace("-", "").isalnum():
            raise ValueError("invalid artifact identifier")
        return self.root / task_id / f"{artifact_id}.txt"

    def save(self, task_id: str, name: str, content: str) -> str:
        artifact_id = f"{uuid.uuid4().hex[:16]}"
        path = self._path(task_id, artifact_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return artifact_id

    def save_json(self, task_id: str, name: str, payload: object) -> str:
        return self.save(task_id, name, json.dumps(payload, ensure_ascii=False, indent=2))

    def load(self, artifact_id: str, task_id: str = "") -> str:
        if not task_id:
            matches = list(self.root.glob(f"*/{artifact_id}.txt"))
            if not matches:
                raise FileNotFoundError(artifact_id)
            return matches[0].read_text(encoding="utf-8")
        return self._path(task_id, artifact_id).read_text(encoding="utf-8")

    def load_json(self, artifact_id: str, task_id: str = "") -> object:
        return json.loads(self.load(artifact_id, task_id))

    def page_text(self, artifact_id: str, offset: int, limit: int, task_id: str = "") -> dict:
        text = self.load(artifact_id, task_id)
        lines = text.splitlines()
        window = lines[offset : offset + limit]
        return {
            "artifact_id": artifact_id,
            "offset": offset,
            "limit": limit,
            "total_lines": len(lines),
            "lines": window,
            "has_more": offset + limit < len(lines),
        }
