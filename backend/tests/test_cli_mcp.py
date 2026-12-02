"""CLI + MCP server tests: fully offline, no database, no network.

Coverage
  * Typer CLI scan / rewrite / validate through typer.testing.CliRunner on a temp copy of
    fixtures/demo-react-ts;
  * --out isolation rules (the source repository is never modified);
  * validation-failure exit code (CI gate);
  * a real MCP stdio JSON-RPC session: initialize -> initialized -> ping -> tools/list ->
    tools/call, with stdout purity and stderr-only logging assertions.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from app.cli import app
from app.cli_ops import CliOpsError, scan_repository
from app.mcp_server import PROTOCOL_VERSION, TOOLS, handle_message, serve

BACKEND = Path(__file__).resolve().parents[1]
FIXTURE = BACKEND.parent / "fixtures" / "demo-react-ts"
RUNNER = CliRunner()
MCP_TIMEOUT_SECONDS = 30


def _copy_fixture(tmp_path: Path) -> Path:
    assert FIXTURE.exists(), f"fixture missing: {FIXTURE}"
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE, repo, ignore=shutil.ignore_patterns("node_modules", ".git"))
    return repo


def _json_output(result) -> dict:
    # typer.echo writes reports to stdout; Click >= 8.2 keeps stderr in result.stderr.
    return json.loads(result.output.strip())


def _combined(result) -> str:
    return result.output + getattr(result, "stderr", "")


def _tool_payload(response: dict) -> dict:
    result = response["result"]
    assert result["isError"] is False, result
    assert result["content"][0]["type"] == "text"
    return json.loads(result["content"][0]["text"])


def _run_mcp(requests: list[dict]) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    python_path = env.get("PYTHONPATH")
    env["PYTHONPATH"] = f"{BACKEND}{os.pathsep}{python_path}" if python_path else str(BACKEND)
    payload = "\n".join(json.dumps(request) for request in requests) + "\n"
    return subprocess.run(
        [sys.executable, "-m", "app.mcp_server"],
        cwd=str(BACKEND),
        input=payload,
        capture_output=True,
        text=True,
        timeout=MCP_TIMEOUT_SECONDS,
        env=env,
        check=False,
    )


# --------------------------------------------------------------------------- CLI
def test_cli_help() -> None:
    result = RUNNER.invoke(app, ["--help"])
    assert result.exit_code == 0, _combined(result)
    for command in ("scan", "rewrite", "validate"):
        assert command in result.output


def test_scan_json(tmp_path: Path) -> None:
    repo = _copy_fixture(tmp_path)
    result = RUNNER.invoke(app, ["scan", str(repo), "--json"])
    assert result.exit_code == 0, _combined(result)
    data = _json_output(result)
    assert data["framework"] == "react"
    assert data["candidates"] > 0
    assert data["files"] >= 1
    assert sum(data["by_kind"].values()) == data["candidates"]
    assert data["by_file"]
    assert data["samples"]
    # scan is read-only: no locale pack may appear in the source repository
    assert not (repo / "src/locales/zh-CN.json").exists()


def test_scan_human_readable(tmp_path: Path) -> None:
    repo = _copy_fixture(tmp_path)
    result = RUNNER.invoke(app, ["scan", str(repo)])
    assert result.exit_code == 0, _combined(result)
    assert "framework  : react" in result.output
    assert "candidates :" in result.output
    assert "by kind:" in result.output


def test_rewrite_is_isolated_and_validate_passes(tmp_path: Path) -> None:
    repo = _copy_fixture(tmp_path)
    out = tmp_path / "out"

    rewrite = RUNNER.invoke(app, ["rewrite", str(repo), "--out", str(out), "--json"])
    assert rewrite.exit_code == 0, _combined(rewrite)
    data = _json_output(rewrite)
    assert data["passed"] is True
    assert data["framework"] == "react"
    assert data["approved"] > 0
    assert data["skipped"] == []
    assert data["files_changed"]
    assert data["sites_replaced"] >= data["approved"] // 2
    assert (out / "package.json").is_file()

    zh = json.loads((out / "src/locales/zh-CN.json").read_text(encoding="utf-8"))
    en = json.loads((out / "src/locales/en-US.json").read_text(encoding="utf-8"))
    assert zh and set(zh) == set(en)

    login = (out / "src/components/LoginForm.tsx").read_text(encoding="utf-8")
    assert "import { useTranslation } from 'react-i18next';" in login
    assert "useTranslation()" in login
    assert "t(" in login
    # rejected sites stay untouched (auditable negative sample)
    assert 'console.error("登录失败", err);' in login

    # The source repository is never modified by the isolated pipeline.
    source_login = (repo / "src/components/LoginForm.tsx").read_text(encoding="utf-8")
    assert "useTranslation" not in source_login
    assert not (repo / "src/locales/zh-CN.json").exists()

    validate = RUNNER.invoke(app, ["validate", str(out), "--json"])
    assert validate.exit_code == 0, _combined(validate)
    report = _json_output(validate)
    assert report["passed"] is True
    assert report["files_checked"] >= 1
    assert report["locale_keys"]["zh-CN"] == report["locale_keys"]["en-US"] > 0
    # pre-existing i18n key from the fixture: reported, but not a failure (same rule as workflow)
    assert "users.count" in report["undefined_keys"]


def test_rewrite_rejects_out_inside_source(tmp_path: Path) -> None:
    repo = _copy_fixture(tmp_path)
    result = RUNNER.invoke(app, ["rewrite", str(repo), "--out", str(repo)])
    assert result.exit_code == 2
    assert "OUT_NOT_ISOLATED" in _combined(result)


def test_rewrite_rejects_non_empty_out(tmp_path: Path) -> None:
    repo = _copy_fixture(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    (out / "keep.txt").write_text("keep", encoding="utf-8")
    result = RUNNER.invoke(app, ["rewrite", str(repo), "--out", str(out)])
    assert result.exit_code == 2
    assert "OUT_NOT_EMPTY" in _combined(result)
    assert (out / "keep.txt").exists()


def test_validate_fails_with_nonzero_exit_on_missing_key(tmp_path: Path) -> None:
    repo = _copy_fixture(tmp_path)
    helper = repo / "src/utils/helpers.ts"
    broken = helper.read_text(encoding="utf-8") + '\nexport const broken = t("missing.key");\n'
    helper.write_text(broken, encoding="utf-8")

    result = RUNNER.invoke(app, ["validate", str(repo), "--json"])
    assert result.exit_code == 1
    report = _json_output(result)
    assert report["passed"] is False
    codes = {issue["code"] for issue in report["issues"]}
    assert "MISSING_KEY" in codes


def test_scan_rejects_unsupported_framework(tmp_path: Path) -> None:
    repo = _copy_fixture(tmp_path)
    with pytest.raises(CliOpsError) as excinfo:
        scan_repository(repo, framework="angular")
    assert excinfo.value.code == "UNSUPPORTED_FRAMEWORK"


# --------------------------------------------------------------------------- MCP
def test_mcp_stdio_session(tmp_path: Path) -> None:
    repo = _copy_fixture(tmp_path)
    out = tmp_path / "mcp-out"
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "0.0.0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "scan_repo", "arguments": {"repo": str(repo)}},
        },
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "rewrite_repo",
                "arguments": {"repo": str(repo), "out": str(out), "langs": ["en-US"]},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "nope", "arguments": {}},
        },
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "scan_repo", "arguments": {}},
        },
        {
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {"name": "validate_repo", "arguments": {"repo": str(out)}},
        },
    ]
    proc = _run_mcp(requests)
    assert proc.returncode == 0, proc.stderr

    # stdout carries JSON-RPC documents only: any leaked log line fails json.loads here.
    responses = []
    for line in proc.stdout.splitlines():
        assert line.strip(), "stdout must not contain blank lines"
        response = json.loads(line)
        assert response["jsonrpc"] == "2.0"
        responses.append(response)
    by_id = {response["id"]: response for response in responses}
    # the initialized notification produced no response
    assert set(by_id) == {1, 2, 3, 4, 5, 6, 7, 8}

    init = by_id[1]["result"]
    assert init["protocolVersion"] == PROTOCOL_VERSION
    assert "tools" in init["capabilities"]
    assert init["serverInfo"]["name"] == "lingrove"
    assert by_id[2]["result"] == {}

    tools_payload = by_id[3]["result"]["tools"]
    assert {tool["name"] for tool in tools_payload} == {"scan_repo", "rewrite_repo", "validate_repo"}
    for tool in tools_payload:
        assert tool["description"]
        assert tool["inputSchema"]["type"] == "object"
        assert "repo" in tool["inputSchema"]["properties"]
        assert "repo" in tool["inputSchema"]["required"]

    scan = _tool_payload(by_id[4])
    assert scan["framework"] == "react"
    assert scan["candidates"] > 0

    rewrite = _tool_payload(by_id[5])
    assert rewrite["passed"] is True
    assert (out / "src/locales/en-US.json").is_file()
    assert not (repo / "src/locales/zh-CN.json").exists()

    assert by_id[6]["error"]["code"] == -32602  # unknown tool
    assert by_id[7]["result"]["isError"] is True  # invalid arguments -> isError result
    assert json.loads(by_id[7]["result"]["content"][0]["text"])["error"] == "INVALID_ARGUMENT"

    validate = _tool_payload(by_id[8])
    assert validate["passed"] is True

    # every diagnostic belongs to stderr, stdout is reserved for protocol frames
    assert "app.mcp_server" in proc.stderr
    assert "listening on stdio" in proc.stderr


def test_mcp_handle_message_and_batch_parse_errors() -> None:
    assert [tool["name"] for tool in TOOLS] == ["scan_repo", "rewrite_repo", "validate_repo"]
    assert handle_message({"jsonrpc": "2.0", "id": 1, "method": "ping"}) == {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {},
    }
    assert handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    unknown = handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/nope"})
    assert unknown is not None and unknown["error"]["code"] == -32601

    stdin = io.StringIO(
        "not-json\n" + json.dumps([{"jsonrpc": "2.0", "id": 3, "method": "ping"}]) + "\n"
    )
    stdout = io.StringIO()
    assert serve(stdin, stdout) == 0
    lines = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert lines[0]["error"]["code"] == -32700
    assert lines[1] == [{"jsonrpc": "2.0", "id": 3, "result": {}}]
