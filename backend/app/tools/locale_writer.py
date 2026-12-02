"""Locale file writers: idempotent merge of language packs.

Two formats share one interface (`write` / `remove_keys`) so the workflow stays framework-agnostic:

  JsonLocaleWriter         <locale_dir>/<lang>.json                  React (react-i18next), Vue (vue-i18n)
  PropertiesLocaleWriter   <locale_dir>/messages_<lang>.properties   Spring (MessageSource)
                           <locale_dir>/ValidationMessages_<lang>.properties  (Bean Validation `{key}`)

Keys are flat (`pages.login.submit`), matching the classifier's key style. Existing translations
are never overwritten; new keys are inserted in sorted order so repeated runs produce
byte-identical files (idempotence).

Placeholder convention: bundles use `{{name}}` everywhere. Java's MessageFormat is positional,
so the properties writer converts `{{0}}` <-> `{0}` at the file boundary; Java placeholders are
therefore numbered by the scanner (`String.format("共 %d 条", n)` -> `共 {{0}} 条`).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class LocaleWriteResult:
    path: str
    added: int
    unchanged: int
    created: bool


@dataclass
class LocaleBundle:
    """Everything needed to write the language packs for one task."""

    source_lang: str = "zh-CN"
    target_langs: list[str] = field(default_factory=lambda: ["en-US"])
    # key -> source text (template with {{var}})
    entries: dict[str, str] = field(default_factory=dict)
    # key -> {lang -> translated text}
    translations: dict[str, dict[str, str]] = field(default_factory=dict)
    locale_dir: str = "src/locales"
    # If the project already has a nested-key convention, this flips to nested output (JSON only).
    nested: bool = False
    # Keys referenced from Bean Validation annotations (`message = "{key}"`); the properties
    # writer puts them in ValidationMessages*.properties, which Hibernate Validator reads.
    validation_keys: set[str] = field(default_factory=set)

    def values_for(self, key: str, lang: str) -> str:
        if lang == self.source_lang:
            return self.entries.get(key, "")
        return self.translations.get(key, {}).get(lang, "")


# --------------------------------------------------------------------------- shared helpers
def java_locale_stem(lang: str) -> str:
    """`zh-CN` -> `zh_CN` (Java locale naming for properties bundles)."""
    return lang.replace("-", "_")


def _set_nested(doc: dict, dotted_key: str, value: str) -> None:
    parts = dotted_key.split(".")
    cur = doc
    for p in parts[:-1]:
        nxt = cur.get(p)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[p] = nxt
        cur = nxt
    cur[parts[-1]] = value


def _flatten(doc: dict, prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in doc.items():
        key = f"{prefix}.{k}" if prefix else k
        if isinstance(v, dict):
            out.update(_flatten(v, key))
        else:
            out[key] = v
    return out


_POS_PLACEHOLDER = re.compile(r"\{(\d+)\}")


def to_message_format(text: str) -> str:
    """`共 {{0}} 条` -> `共 {0} 条` (Java MessageFormat)."""
    return re.sub(r"\{\{\s*(\d+)\s*\}\}", r"{\1}", text)


def from_message_format(text: str) -> str:
    """`共 {0} 条` -> `共 {{0}} 条` (bundle convention)."""
    return _POS_PLACEHOLDER.sub(r"{{\1}}", text)


def _escape_property_value(value: str) -> str:
    value = value.replace("\\", "\\\\")
    value = value.replace("\n", "\\n").replace("\r", "")
    if value.startswith((" ", "\t")):
        value = "\\" + value
    return value


def _unescape_property_value(value: str) -> str:
    value = value.replace("\\n", "\n").replace("\\\\", "\\")
    return value[1:] if value.startswith("\\ ") else value


def read_properties(path: Path) -> dict[str, str]:
    """Minimal ISO-8859-1 / UTF-8 `.properties` reader (no interpolation, `#`/`!` comments)."""
    if not path.exists():
        return {}
    out: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line[0] in "#!":
            continue
        m = re.match(r"^((?:\\.|[^=:\s])+)\s*(?:[=:]|\s)\s*(.*)$", line)
        if not m:
            continue
        key = m.group(1).replace("\\=", "=").replace("\\:", ":").replace("\\ ", " ")
        out[key] = _unescape_property_value(m.group(2))
    return out


def read_property_comments(path: Path) -> list[str]:
    """Comment lines of a properties file, preserved verbatim through a merge."""
    if not path.exists():
        return []
    return [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()[:1] in {"#", "!"}]


def write_properties(path: Path, table: dict[str, str], comments: list[str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    head = [*(comments or [])]
    if head:
        head.append("")
    lines = head + [f"{k}={_escape_property_value(table[k])}" for k in sorted(table)]
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


# --------------------------------------------------------------------------- JSON writer
class JsonLocaleWriter:
    format = "json"

    def __init__(self, nested: bool | None = None) -> None:
        self.nested = nested

    def path_for(self, repo_root: Path, locale_dir: str, lang: str) -> Path:
        return repo_root / locale_dir / f"{lang}.json"

    def _read(self, path: Path) -> tuple[dict, bool]:
        if not path.exists():
            return {}, False
        try:
            return json.loads(path.read_text(encoding="utf-8") or "{}"), True
        except json.JSONDecodeError:
            # Never destroy a user's file; treat unparseable content as empty and let the
            # validator surface the conflict.
            return {}, False

    def _write(self, path: Path, doc: dict, *, nested: bool) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        if nested:
            out: dict = {}
            for k in sorted(doc):
                _set_nested(out, k, doc[k])
            text = json.dumps(out, ensure_ascii=False, indent=2) + "\n"
        else:
            text = json.dumps({k: doc[k] for k in sorted(doc)}, ensure_ascii=False, indent=2) + "\n"
        path.write_text(text, encoding="utf-8")

    def write(
        self,
        repo_root: Path,
        bundle: LocaleBundle,
        *,
        dry_run: bool = False,
        force_keys: set[str] | None = None,
    ) -> list[LocaleWriteResult]:
        """Merge bundle entries into `<locale_dir>/<lang>.json`. Idempotent and sorted.

        Existing translations are never overwritten unless their key is in `force_keys`
        (used when a human reviewer edits a translation after the model produced it).
        """
        force = force_keys or set()
        nested = self.nested if self.nested is not None else bundle.nested
        results: list[LocaleWriteResult] = []
        for lang in [bundle.source_lang, *bundle.target_langs]:
            path = self.path_for(repo_root, bundle.locale_dir, lang)
            existing, existed = self._read(path)
            flat = _flatten(existing) if existed else {}
            merged = dict(flat)
            added = 0
            for key in bundle.entries:
                value = bundle.values_for(key, lang)
                if not value:
                    continue
                if key not in merged:
                    merged[key] = value
                    added += 1
                elif key in force and value:
                    merged[key] = value
            if not added and existed and not (force & set(merged)):
                results.append(LocaleWriteResult(str(path.relative_to(repo_root)), 0, len(flat), False))
                continue
            rel = str(path.relative_to(repo_root))
            if dry_run:
                results.append(LocaleWriteResult(rel, added, len(flat), not existed))
                continue
            self._write(path, merged, nested=nested)
            results.append(LocaleWriteResult(rel, added, len(merged), not existed))
        return results

    def remove_keys(self, repo_root: Path, locale_dir: str, lang: str, keys: set[str]) -> None:
        """Delete keys a reviewer marked as 'do not internationalise' from one locale file."""
        if not keys:
            return
        path = self.path_for(repo_root, locale_dir, lang)
        existing, existed = self._read(path)
        if not existed:
            return
        flat = _flatten(existing)
        for k in keys:
            flat.pop(k, None)
        self._write(path, flat, nested=False)


# --------------------------------------------------------------------------- Properties writer (Spring)
VALIDATION_BUNDLE = "ValidationMessages"
MESSAGES_BUNDLE = "messages"


class PropertiesLocaleWriter(JsonLocaleWriter):
    """Spring Boot: `messages_<lang>.properties` plus `ValidationMessages_<lang>.properties`.

    Bean Validation resolves `message = "{key}"` from `ValidationMessages*.properties`, not
    from the application MessageSource, so validation keys get their own bundle.
    """

    format = "properties"

    def path_for(self, repo_root: Path, locale_dir: str, lang: str, bundle: str = MESSAGES_BUNDLE) -> Path:
        return repo_root / locale_dir / f"{bundle}_{java_locale_stem(lang)}.properties"

    def _read_table(self, path: Path) -> tuple[dict[str, str], bool]:
        if not path.exists():
            return {}, False
        return {k: from_message_format(v) for k, v in read_properties(path).items()}, True

    def _merge(
        self, path: Path, incoming: dict[str, str], force: set[str], dry_run: bool
    ) -> LocaleWriteResult:
        existing, existed = self._read_table(path)
        merged = dict(existing)
        added = 0
        for key, value in incoming.items():
            if not value:
                continue
            if key not in merged:
                merged[key] = value
                added += 1
            elif key in force:
                merged[key] = value
        rel = str(path)
        if added or not existed or (force & set(merged)):
            if not dry_run:
                formatted = {k: to_message_format(v) for k, v in merged.items()}
                write_properties(path, formatted, comments=read_property_comments(path))
            return LocaleWriteResult(rel, added, len(merged), not existed)
        return LocaleWriteResult(rel, 0, len(existing), False)

    def write(
        self,
        repo_root: Path,
        bundle: LocaleBundle,
        *,
        dry_run: bool = False,
        force_keys: set[str] | None = None,
    ) -> list[LocaleWriteResult]:
        force = force_keys or set()
        results: list[LocaleWriteResult] = []
        for lang in [bundle.source_lang, *bundle.target_langs]:
            messages = {
                k: bundle.values_for(k, lang) for k in bundle.entries if k not in bundle.validation_keys
            }
            validation = {
                k: bundle.values_for(k, lang) for k in bundle.entries if k in bundle.validation_keys
            }
            results.append(
                self._merge(self.path_for(repo_root, bundle.locale_dir, lang), messages, force, dry_run)
            )
            if validation or self.path_for(repo_root, bundle.locale_dir, lang, VALIDATION_BUNDLE).exists():
                results.append(
                    self._merge(
                        self.path_for(repo_root, bundle.locale_dir, lang, VALIDATION_BUNDLE),
                        validation,
                        force,
                        dry_run,
                    )
                )
        for r in results:
            try:
                r.path = str(Path(r.path).relative_to(repo_root))
            except ValueError:
                pass
        return results

    def remove_keys(self, repo_root: Path, locale_dir: str, lang: str, keys: set[str]) -> None:
        if not keys:
            return
        for name in (MESSAGES_BUNDLE, VALIDATION_BUNDLE):
            path = self.path_for(repo_root, locale_dir, lang, name)
            if not path.exists():
                continue
            table = read_properties(path)
            for k in keys:
                table.pop(k, None)
            write_properties(path, table, comments=read_property_comments(path))


# Backwards-compatible name used by the M1 code paths.
LocaleWriter = JsonLocaleWriter


def get_locale_writer(framework: str):
    return PropertiesLocaleWriter() if framework == "springboot" else JsonLocaleWriter()


# --------------------------------------------------------------------------- reading for validation
def load_locale_file(path: Path) -> dict[str, str]:
    """Return a flat key->text view of one locale file (JSON or properties), {} when missing."""
    if not path.exists():
        return {}
    if path.suffix == ".properties":
        return {k: from_message_format(v) for k, v in read_properties(path).items()}
    try:
        return _flatten(json.loads(path.read_text(encoding="utf-8") or "{}"))
    except json.JSONDecodeError:
        return {}


def load_locale_table(
    repo_root: Path, locale_dir: str, lang: str, framework: str = "react"
) -> dict[str, str]:
    """Flat key->text view for one language in the framework's locale layout.

    Spring merges the application bundle and the Bean Validation bundle so the validator sees
    every key the code can reference.
    """
    if framework == "springboot":
        stem = java_locale_stem(lang)
        app = load_locale_file(repo_root / locale_dir / f"{MESSAGES_BUNDLE}_{stem}.properties")
        val = load_locale_file(repo_root / locale_dir / f"{VALIDATION_BUNDLE}_{stem}.properties")
        return {**app, **val}
    return load_locale_file(repo_root / locale_dir / f"{lang}.json")
