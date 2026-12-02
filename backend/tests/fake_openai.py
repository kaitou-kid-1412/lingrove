"""A minimal OpenAI-compatible server for tests.

It lets the suite exercise the *real* provider code path (`OpenAILLM`) end to end — HTTP
request shaping, JSON-schema output, tool calls, usage accounting — without any external
service or API key. Response bodies reuse the mock heuristics so the assertions stay
deterministic; what is being tested is the transport and parsing layer, not model quality.

Shape returned (subset of the OpenAI schema that the client reads):

    {"id": "...", "object": "chat.completion", "model": "...",
     "choices": [{"index": 0, "message": {...}, "finish_reason": "stop"|"tool_calls"}],
     "usage": {"prompt_tokens": n, "completion_tokens": m, "total_tokens": n+m,
               "prompt_tokens_details": {"cached_tokens": k}}}
"""

from __future__ import annotations

import json
import socket
import threading
import time

import uvicorn
from fastapi import FastAPI, Request

from app.core.llm import mock_needs_i18n, mock_translate

PLAN_ARGS = {
    "framework": "react",
    "i18n_library": "react-i18next",
    "locale_dir": "src/locales",
    "key_style": "flat.dot",
    "source_lang": "zh-CN",
    "include_paths": [],
    "ignore_paths": [],
    "notes": "fake provider: plan emitted through a real tool call",
}


def _classify(items: list[dict]) -> dict:
    out = []
    for it in items:
        need, reason = mock_needs_i18n(it)
        text = it.get("text", "")
        entry = {
            "id": it["id"],
            "need_i18n": need,
            "reason": reason,
            "source_text": text,
            "confidence": 0.9,
        }
        if need:
            key = it.get("i18n_key") or _key_for(it)
            entry.update(
                {
                    "i18n_key": key,
                    "template_text": it.get("template") or text,
                    "placeholders": it.get("placeholders") or [],
                }
            )
        out.append(entry)
    return {"items": out}


def _key_for(item: dict) -> str:
    import hashlib
    import re

    path = re.sub(r"\.(tsx?|jsx?|vue|java)$", "", item.get("file", "file"))
    parts = [p for p in re.split(r"[^a-z0-9]+", path.lower()) if p and p not in {"src", "app"}]
    return "-".join(parts[-2:] or ["common"]) + "." + hashlib.sha1(item["text"].encode()).hexdigest()[:8]


def _translate(items: list[dict]) -> dict:
    return {
        "items": [
            {
                "i18n_key": it["i18n_key"],
                "source_text": it["source_text"],
                "translated_text": mock_translate(it["source_text"]),
            }
            for it in items
        ]
    }


def build_app() -> FastAPI:
    app = FastAPI()
    # Requests seen, so a test can assert on the exact wire format the client produced.
    app.state.requests = []

    @app.post("/v1/chat/completions")
    async def completions(request: Request) -> dict:
        body = await request.json()
        app.state.requests.append(
            {
                "headers": dict(request.headers),
                "body": body,
            }
        )
        messages = body.get("messages", [])
        system = "\n".join(m.get("content") or "" for m in messages if m.get("role") == "system")
        user = next((m.get("content") or "" for m in reversed(messages) if m.get("role") == "user"), "")
        prompt_tokens = max(1, sum(len(m.get("content") or "") for m in messages) // 4)

        if body.get("tools"):
            # Planning round: behave like an agent that finishes immediately.
            message = {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "finish_plan", "arguments": json.dumps(PLAN_ARGS)},
                    }
                ],
            }
            finish = "tool_calls"
            content = ""
        elif "ClassificationBatch" in system:
            try:
                payload = json.loads(user)
            except json.JSONDecodeError:
                payload = {"items": []}
            content = json.dumps(_classify(payload.get("items", [])), ensure_ascii=False)
            message = {"role": "assistant", "content": content}
            finish = "stop"
        elif "TranslationBatch" in system:
            try:
                payload = json.loads(user)
            except json.JSONDecodeError:
                payload = {"items": []}
            content = json.dumps(_translate(payload.get("items", [])), ensure_ascii=False)
            message = {"role": "assistant", "content": content}
            finish = "stop"
        else:
            content = "pong"
            message = {"role": "assistant", "content": content}
            finish = "stop"

        return {
            "id": "chatcmpl-fake",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": body.get("model", "fake"),
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": max(1, len(content) // 4),
                "total_tokens": prompt_tokens + max(1, len(content) // 4),
                "prompt_tokens_details": {"cached_tokens": 0},
            },
        }

    return app


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class FakeOpenAI:
    """Runs the fake endpoint in a background thread; `base_url` matches the client's needs."""

    def __init__(self) -> None:
        self.port = _free_port()
        self.app = build_app()
        self._config = uvicorn.Config(
            self.app, host="127.0.0.1", port=self.port, log_level="warning", lifespan="off"
        )
        self._server = uvicorn.Server(self._config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    @property
    def requests(self) -> list[dict]:
        return self.app.state.requests

    def __enter__(self) -> FakeOpenAI:
        self._thread.start()
        deadline = time.time() + 10
        while not self._server.started and time.time() < deadline:
            time.sleep(0.02)
        if not self._server.started:
            raise RuntimeError("fake OpenAI server did not start")
        return self

    def __exit__(self, *exc) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=10)
