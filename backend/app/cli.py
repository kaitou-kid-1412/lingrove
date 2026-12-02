"""Typer CLI entry point for Lingrove (command group: lingrove).

Usage:
    python -m app.cli --help
    python -m app.cli scan ../fixtures/demo-react-ts
    python -m app.cli rewrite ../fixtures/demo-react-ts --out /tmp/demo-out --lang en-US,ja-JP
    python -m app.cli validate /tmp/demo-out

The CLI is a thin renderer over app.cli_ops: deterministic, fully offline and database-free.
Exit codes: 0 success, 1 validation failed (CI gate), 2 usage / execution error.
"""

import json
from pathlib import Path
from typing import Any

import typer

from app.cli_ops import (
    CliOpsError,
    RewriteResult,
    ScanResult,
    ValidateResult,
    rewrite_repository,
    scan_repository,
    validate_repository,
)

app = typer.Typer(
    name="lingrove",
    help="Deterministic i18n toolkit: scan / rewrite / validate. Offline, no database.",
    no_args_is_help=True,
    add_completion=False,
)


# --------------------------------------------------------------------------- rendering helpers
def _echo_json(payload: dict[str, Any]) -> None:
    typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))


def _fail(exc: CliOpsError) -> None:
    typer.echo(f"error [{exc.code}]: {exc}", err=True)
    raise typer.Exit(code=2)


def _bar(count: int, total: int, width: int = 40) -> str:
    if total <= 0 or count <= 0:
        return ""
    return "#" * max(1, round(width * count / total))


def _print_by_kind(by_kind: dict[str, int], total: int) -> None:
    if not by_kind:
        return
    typer.echo("by kind:")
    for kind, count in by_kind.items():
        typer.echo(f"  {kind:<26} {count:>4}  {_bar(count, total)}")


def _print_scan(result: ScanResult) -> None:
    typer.echo(f"repository : {result.repo}")
    typer.echo(f"framework  : {result.framework}")
    typer.echo(f"candidates : {result.candidates} in {result.files} files")
    if result.by_kind:
        typer.echo("")
        _print_by_kind(result.by_kind, result.candidates)
    if result.by_file:
        typer.echo("\nfiles:")
        for rel, count in result.by_file.items():
            typer.echo(f"  {count:>4}  {rel}")
    if result.samples:
        typer.echo("\nsample sites:")
        for sample in result.samples[:10]:
            typer.echo(f"  {sample['file']}:{sample['line']}  {sample['kind']:<16} {sample['text']}")


def _print_issues(issues: list[dict[str, Any]], limit: int = 20) -> None:
    if not issues:
        return
    typer.echo("\nissues:")
    for issue in issues[:limit]:
        typer.echo(f"  [{issue['code']}] {issue['file']}  {issue['message']}")
    if len(issues) > limit:
        typer.echo(f"  ... {len(issues) - limit} more")


def _print_rewrite(result: RewriteResult) -> None:
    typer.echo(f"source     : {result.repo}")
    typer.echo(f"output     : {result.out_dir}")
    typer.echo(f"framework  : {result.framework} ({result.i18n_library})")
    languages = ", ".join([result.source_lang, *result.target_langs])
    typer.echo(f"languages  : {languages} (locale dir: {result.locale_dir})")
    typer.echo(f"scan       : {result.scanned} candidates")
    typer.echo(f"classify   : {result.approved} approved, {result.rejected} rejected")
    for reason, count in result.rejected_by_reason.items():
        typer.echo(f"  {count:>4}  {reason}")
    typer.echo(f"rewrite    : {result.sites_replaced} sites in {len(result.files_changed)} files")
    for rel in result.files_changed:
        typer.echo(f"  {rel}")
    if result.skipped:
        typer.echo(f"skipped    : {len(result.skipped)} site(s) left untouched by the deterministic rewriter")
        for item in result.skipped[:10]:
            typer.echo(f"  {item}")
        if len(result.skipped) > 10:
            typer.echo(f"  ... {len(result.skipped) - 10} more")
    typer.echo(f"locale     : {result.keys} keys, {result.translations} translations")
    for rel in result.locale_files:
        typer.echo(f"  {rel}")
    if result.passed:
        typer.echo("\nvalidation : PASSED")
    else:
        typer.echo(f"\nvalidation : FAILED ({len(result.issues)} issue(s))")
        _print_issues(result.issues)


def _print_validation(result: ValidateResult) -> None:
    typer.echo(f"repository : {result.repo}")
    typer.echo(f"framework  : {result.framework}")
    typer.echo(f"languages  : {', '.join(result.langs)} (source: {result.source_lang})")
    typer.echo(f"locale dir : {result.locale_dir}")
    typer.echo(f"files      : {result.files_checked} checked")
    typer.echo(f"keys       : {result.keys_checked} referenced")
    sizes = ", ".join(f"{lang}={count}" for lang, count in result.locale_keys.items())
    typer.echo(f"locale keys: {sizes}")
    if result.undefined_keys:
        typer.echo(f"undefined  : {len(result.undefined_keys)} code key(s) absent from every locale pack")
    for note in result.notes:
        typer.echo(f"note       : {note}")
    if result.passed:
        typer.echo("\nvalidation : PASSED")
    else:
        typer.echo(f"\nvalidation : FAILED ({len(result.issues)} issue(s))")
        _print_issues(result.issues)


# --------------------------------------------------------------------------- commands
@app.command("scan")
def scan(
    repo: Path = typer.Argument(
        ...,
        help="Repository directory to scan (read-only, never modified).",
        exists=True,
        file_okay=False,
        dir_okay=True,
    ),
    framework: str = typer.Option(
        "auto", "--framework", "-f", help="Framework: auto | react | vue | springboot."
    ),
    as_json: bool = typer.Option(False, "--json", help="Print a machine-readable JSON report."),
) -> None:
    """AST-scan REPO and report i18n candidates (read-only)."""
    try:
        result = scan_repository(repo, framework=framework)
    except CliOpsError as exc:
        _fail(exc)
        return
    if as_json:
        _echo_json(result.to_dict())
        return
    _print_scan(result)


@app.command("rewrite")
def rewrite(
    repo: Path = typer.Argument(
        ...,
        help="Source repository to rewrite (never modified).",
        exists=True,
        file_okay=False,
        dir_okay=True,
    ),
    out: Path = typer.Option(
        ...,
        "--out",
        "-o",
        help="Isolated output directory (must be empty or absent, and outside REPO).",
    ),
    framework: str = typer.Option("auto", "--framework", "-f", help="auto | react | vue | springboot."),
    lang: str = typer.Option(
        "en-US", "--lang", "--langs", help="Target language(s), comma separated, e.g. en-US,ja-JP."
    ),
    source_lang: str = typer.Option("zh-CN", "--source-lang", help="Source language code."),
    locale_dir: str | None = typer.Option(
        None, "--locale-dir", help="Override the framework default locale directory."
    ),
    as_json: bool = typer.Option(False, "--json", help="Print a machine-readable JSON report."),
) -> None:
    """Scan -> classify -> rewrite -> mock translate -> locale merge -> validate (offline)."""
    try:
        result = rewrite_repository(
            repo,
            out,
            framework=framework,
            langs=lang,
            source_lang=source_lang,
            locale_dir=locale_dir,
        )
    except CliOpsError as exc:
        _fail(exc)
        return
    if as_json:
        _echo_json(result.to_dict())
    else:
        _print_rewrite(result)
    if not result.passed:
        raise typer.Exit(code=1)


@app.command("validate")
def validate(
    repo: Path = typer.Argument(
        ...,
        help="Already rewritten repository to validate (read-only).",
        exists=True,
        file_okay=False,
        dir_okay=True,
    ),
    framework: str = typer.Option("auto", "--framework", "-f", help="auto | react | vue | springboot."),
    locale_dir: str | None = typer.Option(
        None, "--locale-dir", help="Override the framework default locale directory."
    ),
    langs: str | None = typer.Option(
        None, "--langs", help="Comma separated language codes, source language first (default: detect)."
    ),
    as_json: bool = typer.Option(False, "--json", help="Print a machine-readable JSON report."),
) -> None:
    """AST re-parse + key / placeholder / residual gate over a rewritten repository."""
    try:
        result = validate_repository(repo, framework=framework, locale_dir=locale_dir, langs=langs)
    except CliOpsError as exc:
        _fail(exc)
        return
    if as_json:
        _echo_json(result.to_dict())
    else:
        _print_validation(result)
    if not result.passed:
        raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
