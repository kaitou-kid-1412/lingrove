"""Lightweight Model Context Protocol (MCP) server over stdio.

Implements MCP protocol 2024-11-05 with newline-delimited JSON-RPC 2.0 and no SDK dependency:

  initialize                 -> protocolVersion / tools capability / serverInfo
  notifications/initialized  -> ignored (notification, no response)
  ping                       -> empty result
  tools/list                 -> scan_repo / rewrite_repo / validate_repo JSON schemas
  tools/call                 -> {content: [{type: "text", text: ...}], isError?: bool}

Contract for IDE embedding (Cursor / Claude Code / ...):
  * stdout carries ONLY JSON-RPC messages, one JSON document per line;
  * every diagnostic goes to stderr;
  * unknown methods -> JSON-RPC error -32601, invalid params -> -32602,
    tool execution failures -> result with isError=true;
  * business failures (e.g. validation failed) keep a parseable payload and set isError.

Run with:  python -m app.mcp_server
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Callable
from typing import Any, TextIO

from app import cli_ops

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "lingrove"
SERVER_VERSION = "0.1.0"

logger = logging.getLogger("app.mcp_server")

FRAMEWORK_ENUM = ["auto", "react", "vue", "springboot"]

TOOLS: list[dict[str, Any]] = [
    {
        "name": "scan_repo",
        "description": (
            "AST-scan a local repository for i18n candidates (CJK text sites). Read-only: "
            "never modifies the repository. Returns candidate counts by kind, file distribution "
            "and sample sites."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {
                    "type": "string",
                    "description": "Absolute path to the repository directory to scan.",
                },
                "framework": {
                    "type": "string",
                    "enum": FRAMEWORK_ENUM,
                    "default": "auto",
                    "description": "Target framework; auto detects it from package.json / pom.xml.",
                },
            },
            "required": ["repo"],
        },
    },
    {
        "name": "rewrite_repo",
        "description": (
            "Run the deterministic offline migration pipeline on an isolated copy of a repository: "
            "scan -> heuristic classify -> rewrite -> mock translate -> locale merge -> validate. "
            "The source repository is never modified; the rewritten tree is written under 'out'."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {
                    "type": "string",
                    "description": "Absolute path to the source repository (never modified).",
                },
                "out": {
                    "type": "string",
                    "description": (
                        "Absolute path of the output directory: must be absent/empty and outside repo."
                    ),
                },
                "framework": {
                    "type": "string",
                    "enum": FRAMEWORK_ENUM,
                    "default": "auto",
                },
                "langs": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": ["en-US"],
                    "description": "Target language codes, e.g. [\"en-US\", \"ja-JP\"].",
                },
                "source_lang": {
                    "type": "string",
                    "default": "zh-CN",
                    "description": "Source language code.",
                },
                "locale_dir": {
                    "type": "string",
                    "description": "Override the framework default locale directory.",
                },
            },
            "required": ["repo", "out"],
        },
    },
    {
        "name": "validate_repo",
        "description": (
            "Deterministic post-rewrite gate: tree-sitter AST re-parse of every source file, "
            "translation-key alignment across locale files, {{placeholder}} consistency, and "
            "residual CJK detection. Read-only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {
                    "type": "string",
                    "description": "Absolute path to the already rewritten repository.",
                },
                "framework": {
                    "type": "string",
                    "enum": FRAMEWORK_ENUM,
                    "default": "auto",
                },
                "locale_dir": {
                    "type": "string",
                    "description": "Override the framework default locale directory.",
                },
                "langs": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Language codes, source language first; detected when omitted.",
                },
            },
            "required": ["repo"],
        },
    },
]


# --------------------------------------------------------------------------- tool handlers
def _require_str(args: dict[str, Any], name: str) -> str:
    value = args.get(name)
    if not isinstance(value, str) or not value.strip():
        raise cli_ops.CliOpsError(
            "INVALID_ARGUMENT", f"'{name}' is required and must be a non-empty string"
        )
    return value


def _optional_str(args: dict[str, Any], name: str) -> str | None:
    value = args.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise cli_ops.CliOpsError("INVALID_ARGUMENT", f"'{name}' must be a string")
    return value


def _framework(args: dict[str, Any]) -> str:
    value = args.get("framework", "auto")
    if value is None:
        return "auto"
    if not isinstance(value, str):
        raise cli_ops.CliOpsError("INVALID_ARGUMENT", "'framework' must be a string")
    return value


def _langs(args: dict[str, Any]) -> list[str] | str | None:
    value = args.get("langs", args.get("lang"))
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return value
    raise cli_ops.CliOpsError("INVALID_ARGUMENT", "'langs' must be a string or an array of strings")


def _tool_scan(args: dict[str, Any]) -> dict[str, Any]:
    repo = _require_str(args, "repo")
    return cli_ops.scan_repository(repo, framework=_framework(args)).to_dict()


def _tool_rewrite(args: dict[str, Any]) -> dict[str, Any]:
    repo = _require_str(args, "repo")
    out = _require_str(args, "out")
    return cli_ops.rewrite_repository(
        repo,
        out,
        framework=_framework(args),
        langs=_langs(args),
        source_lang=_optional_str(args, "source_lang") or cli_ops.DEFAULT_SOURCE_LANG,
        locale_dir=_optional_str(args, "locale_dir"),
    ).to_dict()


def _tool_validate(args: dict[str, Any]) -> dict[str, Any]:
    repo = _require_str(args, "repo")
    return cli_ops.validate_repository(
        repo,
        framework=_framework(args),
        locale_dir=_optional_str(args, "locale_dir"),
        langs=_langs(args),
    ).to_dict()


TOOL_HANDLERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "scan_repo": _tool_scan,
    "rewrite_repo": _tool_rewrite,
    "validate_repo": _tool_validate,
}


# --------------------------------------------------------------------------- JSON-RPC plumbing
def _response(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _error(
    req_id: Any, code: int, message: str, data: Any | None = None
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": error}


def _text_result(payload: Any, *, is_error: bool = False) -> dict[str, Any]:
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=True, indent=2)
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _initialize_result(params: Any) -> dict[str, Any]:
    params = params if isinstance(params, dict) else {}
    client = params.get("clientInfo") if isinstance(params.get("clientInfo"), dict) else {}
    logger.info(
        "initialize: client=%s requested_protocol=%s",
        client.get("name", "unknown"),
        params.get("protocolVersion", "unknown"),
    )
    return {
        "protocolVersion": PROTOCOL_VERSION,
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        "instructions": (
            "Deterministic, offline i18n toolkit. scan_repo inspects a local repo; "
            "rewrite_repo copies it into 'out' and rewrites the copy; validate_repo checks a "
            "rewritten repo. No network and no database are used."
        ),
    }


def _tools_call(req_id: Any, params: Any) -> dict[str, Any]:
    if not isinstance(params, dict):
        return _error(req_id, -32602, "invalid params: expected an object with 'name' and 'arguments'")
    name = params.get("name")
    arguments = params.get("arguments") or {}
    if not isinstance(name, str) or not name:
        return _error(req_id, -32602, "invalid params: 'name' must be a non-empty string")
    if not isinstance(arguments, dict):
        return _error(req_id, -32602, "invalid params: 'arguments' must be an object")
    handler = TOOL_HANDLERS.get(name)
    if handler is None:
        return _error(req_id, -32602, f"unknown tool: {name}")
    try:
        payload = handler(arguments)
    except cli_ops.CliOpsError as exc:
        return _response(req_id, _text_result({"error": exc.code, "message": str(exc)}, is_error=True))
    except Exception as exc:  # never leak a traceback to the client
        logger.exception("tool %s failed", name)
        return _response(
            req_id, _text_result({"error": "INTERNAL_ERROR", "message": str(exc)}, is_error=True)
        )
    passed = payload.get("passed", True)
    return _response(req_id, _text_result(payload, is_error=not passed))


def handle_message(message: dict[str, Any]) -> dict[str, Any] | None:
    """One JSON-RPC request/notification -> one response, or None for notifications."""
    req_id = message.get("id")
    is_notification = "id" not in message
    method = message.get("method")

    if method == "notifications/initialized":
        return None  # client ack: nothing to do, no response is allowed
    if not isinstance(method, str) or not method:
        error = _error(req_id, -32600, "invalid request: 'method' must be a string")
        return None if is_notification else error

    try:
        if method == "initialize":
            result: Any = _initialize_result(message.get("params"))
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            response = _tools_call(req_id, message.get("params"))
            return None if is_notification else response
        elif method == "shutdown":
            result = {}
        else:
            error = _error(req_id, -32601, f"method not found: {method}")
            return None if is_notification else error
    except Exception as exc:  # defensive: a bug must not kill the stdio loop
        logger.exception("unhandled error in %s", method)
        error = _error(req_id, -32603, f"internal error: {exc}")
        return None if is_notification else error
    return None if is_notification else _response(req_id, result)


# --------------------------------------------------------------------------- stdio loop
def _write(out: TextIO, payload: Any) -> None:
    out.write(json.dumps(payload, ensure_ascii=True) + "\n")
    out.flush()


def _dispatch_payload(payload: Any) -> Any | None:
    """Handle one parsed JSON value (single request or a batch)."""
    if isinstance(payload, list):
        if not payload:
            return _error(None, -32600, "invalid request: empty batch")
        responses = []
        for item in payload:
            if not isinstance(item, dict):
                responses.append(_error(None, -32600, "invalid request: expected an object"))
                continue
            response = handle_message(item)
            if response is not None:
                responses.append(response)
        return responses or None
    if not isinstance(payload, dict):
        return _error(None, -32600, "invalid request: expected a JSON object")
    return handle_message(payload)


def serve(stdin: TextIO | None = None, stdout: TextIO | None = None) -> int:
    """Process newline-delimited JSON-RPC until EOF. Returns the process exit code."""
    input_stream = stdin if stdin is not None else sys.stdin
    output_stream = stdout if stdout is not None else sys.stdout
    while True:
        line = input_stream.readline()
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            _write(output_stream, _error(None, -32700, f"parse error: {exc}"))
            continue
        response = _dispatch_payload(payload)
        if response is not None:
            _write(output_stream, response)
    return 0


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logger.info(
        "%s MCP server v%s listening on stdio (protocol %s)",
        SERVER_NAME,
        SERVER_VERSION,
        PROTOCOL_VERSION,
    )
    try:
        return serve()
    except KeyboardInterrupt:  # pragma: no cover - interactive shutdown
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
