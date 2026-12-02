"""Hybrid workflow: deterministic backbone with ReAct at the non-deterministic phases.

Stages
  CLONE      copy/clone repo into an isolated workspace                       (deterministic)
  PLAN       ReAct: explore repo, load framework skill, emit MigrationPlan   (agent)
  SCAN       tree-sitter AST scan of every source file                        (deterministic)
  CLASSIFY   Map-Reduce: batch candidates, LLM judges need_i18n + key        (agent, parallel)
  REWRITE    back-to-front byte-range rewrite + hook/import injection         (deterministic)
  TRANSLATE  Map-Reduce: LLM translates new keys with glossary               (agent, parallel)
  LOCALE     idempotent merge of language packs                               (deterministic)
  VERIFY     AST re-parse, key/placeholder consistency, residual CJK          (deterministic)
  APPROVAL   create HITL checkpoint and suspend                               (human)
  PUSH       commit + push + MR (only after approval)                         (deterministic)

Only PLAN / CLASSIFY / TRANSLATE call the model. Everything else is code, which is why a
model mistake can never silently corrupt a repository.
"""

from __future__ import annotations

import asyncio
import difflib
import json
import logging
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse, urlunparse

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.llm import ClassificationBatch, LLMClient, LLMError, TranslationBatch, parse_model
from app.core.security import decrypt_secret, redact
from app.db.models import AgentStep, I18nTask, Project, TaskBatch, TaskCheckpoint
from app.infra.artifact_store import LocalArtifactStore
from app.memory.context import ProjectContext, load_project_context
from app.memory.feedback import record_human_feedback
from app.memory.retrieval import recall_episodic
from app.orchestrator.context_manager import ContextManager
from app.orchestrator.events import EventSink
from app.orchestrator.guardrails import Budget, GuardrailError, LoopDetector
from app.orchestrator.planning import (
    build_planning_tools,
    detect_framework,
    detect_i18n_import,
    detect_react_i18n_import,
    detect_vue_i18n_import,
    load_skill_text,
)
from app.orchestrator.react_loop import ReactLoop
from app.orchestrator.state_machine import set_status
from app.orchestrator.tracer import Tracer
from app.tools.locale_writer import (
    LocaleBundle,
    get_locale_writer,
    load_locale_table,
)
from app.tools.rewriters import RewriteDecision, get_rewriter
from app.tools.rewriters.java_rewriter import DEFAULT_I18N_IMPORT
from app.tools.scanners import get_scanner
from app.tools.scanners.base import path_matches
from app.tools.validator import Validator

logger = logging.getLogger(__name__)

CLASSIFY_BATCH = 40
TRANSLATE_BATCH = 60

_PLACEHOLDER_RE = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")


def sanitize_classification(candidate: Any, item: Any) -> tuple[list[str], str]:
    """Keep only placeholders the DETERMINISTIC scanner actually saw in this site.

    The model is allowed to choose a key and refine the template, but it must never invent an
    interpolation that does not exist in the source span: a real run produced
    `t('k', { user.name: user.name })` for the JSX text "欢迎回来，" (the adjacent {user.name}
    expression belongs to the surrounding JSX, not to this text node), which is invalid JS.

    When the model's placeholders/template reference anything outside the scanner's set, we
    fall back to the scanner's original template and expression list. Returns
    (placeholders, entry_text).
    """
    allowed = set(getattr(candidate, "placeholders", None) or [])
    template_text = getattr(item, "template_text", "") or ""
    candidate_text = template_text or getattr(candidate, "template", "") or getattr(candidate, "text", "")
    model_placeholders = set(getattr(item, "placeholders", None) or [])
    # Match anything inside {{ }}: the model may invent dotted expressions like {{user.name}},
    # which are not valid identifiers and are not placeholders the scanner ever produced.
    template_placeholders = {
        match.strip() for match in _PLACEHOLDER_RE.findall(candidate_text) if match.strip()
    }
    original_text = getattr(candidate, "template", "") or getattr(candidate, "text", "")
    if not model_placeholders <= allowed or not template_placeholders <= allowed:
        return list(getattr(candidate, "placeholders", None) or []), original_text
    placeholders = list(getattr(item, "placeholders", None) or allowed)
    return placeholders, candidate_text


@dataclass
class MigrationPlan:
    framework: str = "react"
    i18n_library: str = "react-i18next"
    locale_dir: str = "src/locales"
    key_style: str = "flat.dot"
    source_lang: str = "zh-CN"
    include_paths: list[str] = field(default_factory=list)
    ignore_paths: list[str] = field(default_factory=list)
    notes: str = ""
    i18n_import: str = ""  # Spring: the import line for the project's I18nUtils helper
    # Vue: import line for the i18n instance, needed by plain modules (`i18n.global.t`).
    i18n_instance_import: str = ""

    @classmethod
    def for_framework(cls, framework: str) -> MigrationPlan:
        """Deterministic defaults per framework; the planning agent may override any field."""
        defaults = FRAMEWORK_DEFAULTS.get(framework, {})
        return cls(framework=framework, **defaults)


# Sensible defaults before the planning agent refines them.
FRAMEWORK_DEFAULTS: dict[str, dict[str, Any]] = {
    "react": {"i18n_library": "react-i18next", "locale_dir": "src/locales"},
    "vue": {"i18n_library": "vue-i18n", "locale_dir": "src/locales"},
    "springboot": {
        "i18n_library": "spring-messagesource",
        "locale_dir": "src/main/resources/i18n",
        "i18n_import": DEFAULT_I18N_IMPORT,
    },
}


@dataclass
class WorkflowResult:
    status: str
    stage: str
    checkpoint_id: str = ""
    report: dict[str, Any] = field(default_factory=dict)


GIT_AUTHOR = ("Lingrove", "lingrove@local")


def _is_git_url(url: str) -> bool:
    return url.startswith(("http://", "https://", "git@", "ssh://", "file://")) or url.endswith(".git")


def run_git(repo: Path, *args: str, timeout: int = 120) -> str:
    """Run a git command inside `repo`; raise WorkflowError on a non-zero exit code."""
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise WorkflowError("GIT_FAILED", proc.stderr.strip()[:500] or " ".join(args))
    return proc.stdout.strip()


class WorkflowError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class I18nWorkflow:
    def __init__(
        self, session: AsyncSession, task: I18nTask, llm: LLMClient, project: Project | None = None
    ) -> None:
        self.session = session
        self.task = task
        # Project must be passed in pre-loaded: async SQLAlchemy forbids implicit lazy loads.
        self.project = project if project is not None else task.project
        self.llm = llm
        self.settings = get_settings()
        self._db_lock = asyncio.Lock()  # one lock shared by tracer + events + batch writes
        self.tracer = Tracer(task.trace_id, task.id, session, lock=self._db_lock)
        self.events = EventSink(session, task.id, lock=self._db_lock)
        self.artifacts = LocalArtifactStore()
        self.workspace = Path(task.workspace_path) if task.workspace_path else None
        self.plan = MigrationPlan()
        self.candidates: list = []
        self.decisions: list[RewriteDecision] = []
        self.approved_lines: dict[str, set[int]] = {}
        self.entries: dict[str, str] = {}
        self.translations: dict[str, dict[str, str]] = {}
        self._reject_reasons: dict[str, str] = {}
        self.changed_files: list[str] = []
        self._origin_url: str = ""
        self._step_seq = 0  # agent_steps counter: never touch task.steps (async lazy load)
        self.validation: dict[str, Any] = {}
        # Long-term project memory, loaded in PLAN and applied before any model call.
        self.project_ctx: ProjectContext | None = None

    # ================================================================== entry
    async def run(self) -> WorkflowResult:
        try:
            await self._stage_clone()
            await self._stage_plan()
            await self._stage_scan()
            await self._stage_classify()
            await self._stage_rewrite()
            await self._stage_translate()
            await self._stage_locale()
            report = await self._stage_verify()
            cp = await self._stage_approval(report)
            await self.session.commit()
            return WorkflowResult("WAITING_APPROVAL", "APPROVAL", checkpoint_id=cp, report=report.to_dict())
        except GuardrailError as exc:
            await self._fail(exc.code, str(exc))
            return WorkflowResult("FAILED", self.task.current_stage, report={"code": exc.code})
        except WorkflowError as exc:
            await self._fail(exc.code, str(exc))
            return WorkflowResult("FAILED", self.task.current_stage, report={"code": exc.code})
        except LLMError as exc:
            await self._fail("LLM_ERROR", str(exc))
            return WorkflowResult("FAILED", self.task.current_stage, report={"code": "LLM_ERROR"})

    # After human approval: restore state, apply edits, re-validate, commit & push.
    async def resume_after_approval(self, checkpoint: TaskCheckpoint) -> WorkflowResult:
        """Continue a suspended workflow after a human decision.

        Runs on a FRESH workflow instance (the original lived in the worker), so in-memory
        state is first rebuilt from the checkpoint: plan, decisions, entries, translations and
        changed files. Human edits are then applied, the result re-validated (a reviewer may
        have broken something), and finally pushed.
        """
        self.workspace = Path(self.task.workspace_path) if self.task.workspace_path else self.workspace
        self.project_ctx = await load_project_context(self.session, self.project.id)
        await self._restore_from_checkpoint(checkpoint)
        # Snapshot before human edits mutate entries/decisions (ignore_keys are removed).
        key_files = self._key_files()
        key_sources = dict(self.entries)
        if checkpoint.human_edits and (
            checkpoint.human_edits.get("translations") or checkpoint.human_edits.get("ignore_keys")
        ):
            await self._apply_human_edits(checkpoint.human_edits)
            try:
                await self._stage_verify()
            except WorkflowError as exc:
                # A reviewer's edit broke validation (e.g. dropped a {{placeholder}}):
                # never push it. The task fails with a precise code; retry re-runs from scratch.
                await self._fail("VALIDATION_FAILED_AFTER_EDIT", str(exc))
                return WorkflowResult("FAILED", "VERIFY", report={"code": "VALIDATION_FAILED_AFTER_EDIT"})
        # Human edits are the highest-confidence memory: record them before pushing.
        if checkpoint.human_edits and (
            checkpoint.human_edits.get("translations") or checkpoint.human_edits.get("ignore_keys")
        ):
            learned = await record_human_feedback(
                self.session,
                project_id=self.project.id,
                edits={**checkpoint.human_edits, "feedback": checkpoint.human_feedback},
                entries=key_sources,
                key_files=key_files,
                task_id=self.task.id,
                default_lang=(self.task.target_langs[0] if self.task.target_langs else "en-US"),
            )
            if learned["learned"]:
                await self.events.emit("memory_learned", learned)
        await set_status(self.session, self.task, "PUSHING", stage="PUSH")
        await self.events.emit("stage_changed", {"stage": "PUSH", "files": len(self.changed_files)})
        await self.session.commit()
        push = await self._git_push()
        await set_status(self.session, self.task, "SUCCEEDED", stage="DONE")
        await self.events.emit("task_finished", {**push, **self.validation})
        await self.session.commit()
        return WorkflowResult("SUCCEEDED", "PUSH", report=push)

    async def _restore_from_checkpoint(self, checkpoint: TaskCheckpoint) -> None:
        """Rebuild plan / candidates / decisions / entries / translations / changed_files.

        Runs on a fresh instance, so everything the pre-approval workflow held in memory has
        to be reconstructed from durable state: the checkpoint, the source-language pack, and
        a re-scan of the pristine source repository (candidate ids are stable hashes of
        file + byte offsets + text, so re-scanning reproduces the original ids exactly).
        """
        state = checkpoint.agent_state or {}
        plan = state.get("plan") or {}
        for k in (
            "framework",
            "i18n_library",
            "locale_dir",
            "key_style",
            "source_lang",
            "include_paths",
            "ignore_paths",
            "notes",
            "i18n_import",
            "i18n_instance_import",
        ):
            if k in plan:
                setattr(self.plan, k, plan[k])
        self.decisions = [RewriteDecision(**d) for d in state.get("decisions", [])]
        # Source entries: read back from the source-language pack written before approval.
        src = load_locale_table(
            self.workspace, self.plan.locale_dir, self.plan.source_lang, self.plan.framework
        )
        self.entries = {d.i18n_key: src.get(d.i18n_key, "") for d in self.decisions}
        self.translations = {}
        for t in checkpoint.translations or []:
            key = t.get("key")
            if not key:
                continue
            for lang, text in t.items():
                if lang in {"key", "source"} or not text:
                    continue
                self.translations.setdefault(key, {})[lang] = text
        self.changed_files = list((checkpoint.pending_action or {}).get("files", []))
        self.validation = dict(checkpoint.validation_report or {})
        # Candidates come from the untouched source repo, never from the rewritten workspace.
        scanner = get_scanner(self.plan.framework)
        source_root = Path(self.project.repo_url)
        self.candidates = [
            c
            for c in await asyncio.to_thread(
                scanner.scan_repo, source_root, include=self.plan.include_paths or None
            )
            if not self._ignored(c.file)
        ]

    # ================================================================== stages
    async def _stage_clone(self) -> None:
        await set_status(self.session, self.task, "CLONING", stage="CLONE")
        await self.events.emit("stage_changed", {"stage": "CLONE"})
        await self.session.commit()
        root = self.settings.workspace_root / f"task_{self.task.id}"
        if root.exists():
            shutil.rmtree(root)
        root.parent.mkdir(parents=True, exist_ok=True)
        source = Path(self.project.repo_url)
        if source.is_dir():
            async with self.tracer.span("stage.clone", "stage", metadata={"source": str(source)}):
                await asyncio.to_thread(
                    shutil.copytree,
                    source,
                    root,
                    ignore=shutil.ignore_patterns("node_modules", ".git", "dist"),
                )
                # Baseline commit of the PRISTINE source, so the commit made at push time
                # contains exactly the i18n changes instead of the whole tree.
                await asyncio.to_thread(run_git, root, "init", "-q")
                await asyncio.to_thread(run_git, root, "add", "-A")
                await asyncio.to_thread(
                    run_git,
                    root,
                    "-c",
                    f"user.name={GIT_AUTHOR[0]}",
                    "-c",
                    f"user.email={GIT_AUTHOR[1]}",
                    "commit",
                    "-q",
                    "-m",
                    "chore: baseline snapshot before i18n migration",
                )
                await asyncio.to_thread(self._inherit_remote, root, source)
        elif _is_git_url(self.project.repo_url):
            async with self.tracer.span(
                "stage.clone",
                "stage",
                metadata={"source": redact(self.project.repo_url), "mode": "remote"},
            ):
                await asyncio.to_thread(self._clone_remote, root)
        else:
            raise WorkflowError("CLONE_FAILED", f"repo path not found: {source}")
        self.workspace = root
        self.task.workspace_path = str(root)
        await self.session.commit()

    def _clone_remote(self, dest: Path) -> None:
        """Clone an http(s)/ssh/file git remote into the task workspace."""
        url = self.project.repo_url.strip()
        branch = self.task.source_branch or self.project.default_branch or "main"
        clone_url = self._authenticated_url(url)
        attempts = [
            ["git", "clone", "-q", "--branch", branch, "--single-branch", clone_url, str(dest)],
            ["git", "clone", "-q", clone_url, str(dest)],
        ]
        last_err = ""
        for cmd in attempts:
            shutil.rmtree(dest, ignore_errors=True)
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            if proc.returncode == 0:
                # Never leave credentials in .git/config.
                run_git(dest, "remote", "set-url", "origin", self._sanitize_url(url))
                self._origin_url = url
                return
            last_err = (proc.stderr or proc.stdout or "").strip()[:500]
        raise WorkflowError("CLONE_FAILED", last_err or "git clone failed")

    def _authenticated_url(self, url: str) -> str:
        token = decrypt_secret(self.project.access_token_enc or "")
        if not token or not url.startswith("https://"):
            return url
        parsed = urlparse(url)
        hostname = parsed.hostname or ""
        user = "x-access-token" if "github" in hostname else "oauth2"
        netloc = user + ":" + quote(token, safe="") + "@" + hostname
        if parsed.port:
            netloc += ":" + str(parsed.port)
        return urlunparse((parsed.scheme, netloc, parsed.path, "", "", ""))

    @staticmethod
    def _sanitize_url(url: str) -> str:
        if "://" not in url:
            return url
        parsed = urlparse(url)
        netloc = parsed.hostname or ""
        if parsed.port:
            netloc += ":" + str(parsed.port)
        return urlunparse((parsed.scheme, netloc, parsed.path, "", "", ""))

    async def _stage_plan(self) -> None:
        await set_status(self.session, self.task, "PLANNING", stage="PLAN")
        await self.events.emit("stage_changed", {"stage": "PLAN"})
        await self.session.commit()
        detected = detect_framework(self.workspace)
        skill = load_skill_text(detected)
        plan = MigrationPlan.for_framework(detected)
        plan.notes = f"auto-detected {detected}"
        if skill:
            plan.notes += "; skill loaded"
        if detected == "springboot":
            plan.i18n_import = detect_i18n_import(self.workspace) or plan.i18n_import
        elif detected == "vue":
            plan.i18n_instance_import = detect_vue_i18n_import(self.workspace)

        # --- ReAct planning: only when the model can actually reason (not in mock mode).
        if not self.settings.is_mock_llm:
            tools = build_planning_tools(self.workspace)
            ctx = ContextManager()
            ctx.set_system(self._planning_system_prompt())
            if skill:
                ctx.append_to_prefix("system", f"Framework skill ({detected}):\n{skill}")
            loop = ReactLoop(
                self.llm,
                self.tracer,
                tools=tools,
                budget=Budget.from_settings(),
                detector=LoopDetector(),
                on_step=self._record_step("plan"),
                max_iterations=14,
                nudge_after=6,
            )
            try:
                async with self.tracer.span("stage.plan", "stage", metadata={"detected": detected}):
                    result = await loop.run(
                        ctx, self._planning_task_message(), finish_tool="finish_plan"
                    )
            except GuardrailError as exc:
                # A model that refuses to stop exploring must not fail the whole migration:
                # fall back to the deterministic per-framework plan (same as mock mode).
                await self.events.emit(
                    "plan_fallback",
                    {"reason": str(exc), "detected": detected, "notes": plan.notes},
                )
                result = None
            if result is not None and result.finished and result.finish_args:
                fa = result.finish_args
                plan.framework = fa.get("framework", detected)
                plan.i18n_library = fa.get("i18n_library", plan.i18n_library)
                plan.locale_dir = fa.get("locale_dir", plan.locale_dir)
                plan.key_style = fa.get("key_style", plan.key_style)
                plan.include_paths = fa.get("include_paths", []) or []
                plan.ignore_paths = fa.get("ignore_paths", []) or []
                plan.notes = fa.get("notes", plan.notes)
        else:
            # Mock path: still record one pseudo-step so the trace has a planning span.
            async with self.tracer.span("stage.plan", "stage", metadata={"detected": detected, "mock": True}):
                await self.events.emit(
                    "agent_thought",
                    {
                        "phase": "plan",
                        "thought": f"[mock] detected framework={detected}; using default MigrationPlan",
                    },
                )
        if plan.framework == "springboot":
            plan.i18n_import = detect_i18n_import(self.workspace) or plan.i18n_import
        elif plan.framework == "vue":
            plan.i18n_instance_import = detect_vue_i18n_import(self.workspace) or plan.i18n_instance_import
        elif plan.framework == "react":
            plan.i18n_instance_import = detect_react_i18n_import(self.workspace) or plan.i18n_instance_import
        self.plan = plan
        kept, dropped = self._guard_plan_ignore_paths(plan.ignore_paths)
        if dropped:
            plan.ignore_paths = kept
            await self.events.emit("plan_guard", {"dropped_ignore_paths": dropped})
        self.project_ctx = await load_project_context(self.session, self.project.id)
        if self.project_ctx.ignore_paths:
            plan.ignore_paths = list(
                dict.fromkeys([*plan.ignore_paths, *self.project_ctx.ignore_paths])
            )
        if self.project_ctx.memory_count:
            await self.events.emit("memory_loaded", self.project_ctx.stats())
        self.project.framework = detected
        await self.events.emit("plan_ready", plan.__dict__.copy())
        await self.session.commit()

    async def _stage_scan(self) -> None:
        await set_status(self.session, self.task, "PROCESSING", stage="SCAN")
        await self.events.emit("stage_changed", {"stage": "SCAN"})
        await self.session.commit()
        scanner = get_scanner(self.plan.framework)
        ignored_by_memory = 0
        ignored_by_scope = 0
        async with self.tracer.span("stage.scan", "stage") as sp:
            include = list(self.plan.include_paths or [])
            if include and self.plan.framework in {"react", "vue"}:
                # Vue/React projects keep plenty of user-facing copy in plain .ts/.js modules
                # (utils, stores, toast helpers). A component-only include list would silently
                # miss it, so module extensions are always scanned when a restriction is set.
                include.extend(["**/*.ts", "**/*.js", "**/*.mjs"])
            cands = await asyncio.to_thread(
                scanner.scan_repo, self.workspace, include=include or None
            )
            self.candidates = [c for c in cands if not self._ignored(c.file)]
            if self.project_ctx is not None and self.project_ctx.ignore_sites:
                before = len(self.candidates)
                self.candidates = [
                    c
                    for c in self.candidates
                    if not self.project_ctx.is_ignored_site(c.file, c.text)
                ]
                ignored_by_memory = before - len(self.candidates)
            if self.plan.framework == "react" and not self.plan.i18n_instance_import:
                # Class components / module-level constants cannot use the useTranslation hook.
                # Without an importable i18next instance the only safe action is to skip them.
                before = len(self.candidates)
                self.candidates = [
                    c for c in self.candidates if (getattr(c, "scope", "") or "component") == "component"
                ]
                ignored_by_scope = before - len(self.candidates)
            sp.metadata["candidates"] = len(self.candidates)
            sp.metadata["ignored_by_memory"] = ignored_by_memory
            sp.metadata["ignored_by_scope"] = ignored_by_scope
        self.task.total_candidates = len(self.candidates)
        self.task.total_files = len({c.file for c in self.candidates})
        if not self.candidates:
            raise WorkflowError("NO_CANDIDATES", "no CJK text sites found in repository")
        aid = self.artifacts.save_json(self.task.id, "candidates", [c.to_dict() for c in self.candidates])
        await self.events.emit(
            "scan_completed",
            {
                "candidates": len(self.candidates),
                "files": self.task.total_files,
                "artifact_id": aid,
                "by_kind": self._count_by(self.candidates, lambda c: c.kind),
                "ignored_by_memory": ignored_by_memory,
                "ignored_by_scope": ignored_by_scope,
            },
        )
        await self.session.commit()

    async def _stage_classify(self) -> None:
        await self.events.emit("stage_changed", {"stage": "CLASSIFY"})
        batches = [
            self.candidates[i : i + CLASSIFY_BATCH] for i in range(0, len(self.candidates), CLASSIFY_BATCH)
        ]
        self.task.total_batches = len(batches)
        rows = await self._upsert_batches("classify", batches)
        sem = asyncio.Semaphore(self.settings.llm_max_concurrency)

        # Batch-level resume: a retry re-runs the workflow, but any batch that already
        # produced a result artifact is replayed from disk instead of being sent to the model
        # again (cheaper, and identical output for an unchanged batch).
        done = await self._finished_classify_batches()
        async with self.tracer.span("stage.classify", "stage", metadata={"batches": len(batches)}) as sp:
            pending_idx = [i for i in range(len(batches)) if i not in done]
            resumed = 0
            results: list[list[RewriteDecision]] = []
            for i, b in enumerate(batches):
                if i in done:
                    results.append(done[i])
                    resumed += 1
                else:
                    results.append(None)  # filled below
            fresh = await asyncio.gather(
                *(self._classify_batch(batches[i], rows[i], sem) for i in pending_idx)
            )
            for slot, value in zip(pending_idx, fresh, strict=True):
                results[slot] = value
            sp.metadata.update({"resumed_batches": resumed, "fresh_batches": len(pending_idx)})
        if resumed:
            await self.events.emit(
                "batch_resumed", {"stage": "classify", "resumed": resumed, "total": len(batches)}
            )
        for batch_result in results:
            self.decisions.extend(batch_result)

        approved = {d.candidate_id for d in self.decisions}
        for c in self.candidates:
            if c.id in approved:
                self.approved_lines.setdefault(c.file, set()).add(c.line)
        await self._flush_usage()  # reflect spend while the task is still running
        await self.events.emit(
            "classify_completed",
            {
                "approved": len(self.decisions),
                "rejected": len(self.candidates) - len(self.decisions),
                "by_reason": self._count_by(
                    [c for c in self.candidates if c.id not in approved],
                    lambda c: self._reject_reason(c.id),
                ),
            },
        )
        await self.session.commit()

    async def _classify_batch(
        self, batch: list, row: TaskBatch, sem: asyncio.Semaphore
    ) -> list[RewriteDecision]:
        async with sem:
            payload = {"items": [self._classify_item(c) for c in batch]}
            user_msg = json.dumps(payload, ensure_ascii=False)
            try:
                # Every model call is a span: gives per-batch latency/cost in the waterfall and
                # feeds the task-level token aggregate (a silent call here would hide real spend).
                async with self.tracer.span(
                    "llm.classify",
                    "llm",
                    model_name=self.llm.model_name,
                    metadata={"batch_no": row.batch_no, "items": len(batch), "prompt_chars": len(user_msg)},
                ) as sp:
                    resp = await self.llm.chat(
                        [
                            {"role": "system", "content": self._classify_system_prompt()},
                            {"role": "user", "content": user_msg},
                        ],
                        response_model=ClassificationBatch,
                    )
                    sp.usage = resp.usage
                parsed = parse_model(resp.content, ClassificationBatch)
            except (LLMError, ValueError) as exc:
                # ORM attribute changes must not race another batch's flush on the shared session.
                async with self._db_lock:
                    row.status = "failed"
                    row.error_msg = str(exc)[:1000]
                    row.retry_count += 1
                    await self.session.flush()
                raise WorkflowError("CLASSIFY_FAILED", f"batch {row.batch_no}: {exc}") from exc
            by_id = {it.id: it for it in parsed.items}
            out: list[RewriteDecision] = []
            for c in batch:
                it = by_id.get(c.id)
                if it is None or not it.need_i18n:
                    self._reject_reasons[c.id] = it.reason if it is not None else "missing from response"
                    continue
                key = it.i18n_key or self._fallback_key(c)
                placeholders, entry_text = sanitize_classification(c, it)
                out.append(RewriteDecision(candidate_id=c.id, i18n_key=key, placeholders=placeholders))
                self.entries[key] = entry_text
            async with self._db_lock:
                row.status = "done"
                row.result_artifact = self.artifacts.save_json(
                    self.task.id, f"classify_{row.batch_no}", [d.__dict__ for d in out]
                )
                await self.session.flush()
            await self.events.emit(
                "batch_progress",
                {"stage": "classify", "done": row.batch_no + 1, "total": self.task.total_batches},
            )
            return out

    def _rewriter(self):
        """Framework rewriter with the plan's framework-specific options."""
        if self.plan.framework == "springboot":
            return get_rewriter("springboot", i18n_import=self.plan.i18n_import or DEFAULT_I18N_IMPORT)
        if self.plan.framework == "vue" and self.plan.i18n_instance_import:
            return get_rewriter("vue", i18n_instance_import=self.plan.i18n_instance_import)
        if self.plan.framework == "react" and self.plan.i18n_instance_import:
            return get_rewriter("react", i18n_instance_import=self.plan.i18n_instance_import)
        return get_rewriter(self.plan.framework)

    async def _upsert_batches(self, stage: str, batches: list[list]) -> list[TaskBatch]:
        """Reuse the batch rows of a previous run when their item set is unchanged.

        `task_batches` is unique per (task, stage, batch_no) and a finished batch is a resume
        point, so a retry must update the existing row instead of inserting a duplicate. When
        the item set changed (a different repo state), the row is reset to `pending` and its
        stale artifact is dropped so the batch is genuinely re-run.
        """
        existing = {
            row.batch_no: row
            for row in (
                await self.session.execute(
                    select(TaskBatch).where(TaskBatch.task_id == self.task.id, TaskBatch.stage == stage)
                )
            )
            .scalars()
            .all()
        }
        rows: list[TaskBatch] = []
        for i, batch in enumerate(batches):
            item_ids = [c.id for c in batch]
            row = existing.get(i)
            if row is None:
                row = TaskBatch(
                    task_id=self.task.id, stage=stage, batch_no=i, item_ids=item_ids, item_count=len(batch)
                )
                self.session.add(row)
            elif list(row.item_ids or []) != item_ids:
                # The work unit changed: the old result no longer applies.
                row.item_ids = item_ids
                row.item_count = len(batch)
                row.status = "pending"
                row.result_artifact = ""
                row.error_msg = ""
            rows.append(row)
        # Rows from a previous run that no longer exist in this plan (fewer batches now).
        for batch_no, row in existing.items():
            if batch_no >= len(batches):
                await self.session.delete(row)
        await self.session.flush()
        return rows

    async def _finished_classify_batches(self) -> dict[int, list[RewriteDecision]]:
        """batch_no -> decisions for classify batches that completed in an earlier run."""
        rows = (
            (
                await self.session.execute(
                    select(TaskBatch).where(
                        TaskBatch.task_id == self.task.id,
                        TaskBatch.stage == "classify",
                        TaskBatch.status == "done",
                        TaskBatch.result_artifact != "",
                    )
                )
            )
            .scalars()
            .all()
        )
        out: dict[int, list[RewriteDecision]] = {}
        for row in rows:
            try:
                payload = self.artifacts.load_json(row.result_artifact, task_id=self.task.id)
            except (FileNotFoundError, ValueError):
                continue  # artifact pruned: fall back to re-running that batch
            decisions = [RewriteDecision(**d) for d in payload]
            out[row.batch_no] = decisions
            # Same side effects the live classify path produces, so the rest of the pipeline
            # (translate / locale / verify) sees a complete state after a resume.
            for d in decisions:
                if d.i18n_key not in self.entries:
                    cand = self._candidate_by_id(d.candidate_id)
                    if cand is not None:
                        self.entries[d.i18n_key] = cand.template or cand.text
        return out

    def _candidate_by_id(self, candidate_id: str):
        if not hasattr(self, "_cand_index"):
            self._cand_index = {c.id: c for c in self.candidates}
        return self._cand_index.get(candidate_id)

    async def _stage_rewrite(self) -> None:
        await self.events.emit("stage_changed", {"stage": "REWRITE"})
        rewriter = self._rewriter()
        by_file: dict[str, list] = {}
        for c in self.candidates:
            if c.id in {d.candidate_id for d in self.decisions}:
                by_file.setdefault(c.file, []).append(c)
        async with self.tracer.span("stage.rewrite", "stage") as sp:
            rewritten = 0
            for rel, cands in by_file.items():
                res = rewriter.rewrite_file(self.workspace / rel, cands, self.decisions)
                if res.changed:
                    rewriter.apply(self.workspace / rel, res)
                    rewritten += res.replaced
                    self.changed_files.append(rel)
            sp.metadata["files"] = len(self.changed_files)
            sp.metadata["sites"] = rewritten
        await self.events.emit("rewrite_completed", {"files": len(self.changed_files), "sites": rewritten})
        await self.session.commit()

    async def _stage_translate(self) -> None:
        await self.events.emit("stage_changed", {"stage": "TRANSLATE"})
        if not self.entries:
            return
        targets = [t for t in self.task.target_langs if t != self.plan.source_lang]
        keys = sorted(self.entries)
        sem = asyncio.Semaphore(self.settings.llm_max_concurrency)
        glossary_hits = 0
        async with self.tracer.span("stage.translate", "stage", metadata={"keys": len(keys)}):
            for lang in targets:
                results = await asyncio.gather(
                    *(
                        self._translate_batch(keys[i : i + TRANSLATE_BATCH], lang, sem)
                        for i in range(0, len(keys), TRANSLATE_BATCH)
                    )
                )
                for r in results:
                    for it in r.items:
                        self.translations.setdefault(it.i18n_key, {})[lang] = it.translated_text
                glossary_hits += self._apply_glossary(lang)
        await self._flush_usage()
        await self.events.emit(
            "translate_completed",
            {"keys": len(keys), "langs": targets, "glossary_hits": glossary_hits},
        )
        await self.session.commit()

    async def _translate_batch(self, keys: list[str], lang: str, sem: asyncio.Semaphore) -> TranslationBatch:
        async with sem:
            payload = {
                "target_lang": lang,
                "items": [{"i18n_key": k, "source_text": self.entries[k]} for k in keys],
            }
            try:
                async with self.tracer.span(
                    "llm.translate",
                    "llm",
                    model_name=self.llm.model_name,
                    metadata={"lang": lang, "keys": len(keys)},
                ) as sp:
                    resp = await self.llm.chat(
                        [
                            {"role": "system", "content": self._translate_system_prompt()},
                            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                        ],
                        response_model=TranslationBatch,
                    )
                    sp.usage = resp.usage
                return parse_model(resp.content, TranslationBatch)
            except (LLMError, ValueError) as exc:
                raise WorkflowError("TRANSLATE_FAILED", str(exc)) from exc

    def _apply_glossary(self, lang: str) -> int:
        """Reviewer-verified glossary beats the model: overwrite its translation."""
        if self.project_ctx is None or not self.project_ctx.glossary:
            return 0
        applied = 0
        for key, source in self.entries.items():
            override = self.project_ctx.glossary_lookup(source).get(lang)
            if override:
                self.translations.setdefault(key, {})[lang] = override
                applied += 1
        return applied

    def _key_files(self) -> dict[str, str]:
        by_id = {c.id: c for c in self.candidates}
        out: dict[str, str] = {}
        for d in self.decisions:
            cand = by_id.get(d.candidate_id)
            if cand is not None:
                out[d.i18n_key] = cand.file
        return out

    def _validation_keys(self) -> set[str]:
        """Keys referenced from Bean Validation annotations (written to ValidationMessages*.properties)."""
        by_id = {d.candidate_id: d for d in self.decisions}
        return {
            by_id[c.id].i18n_key
            for c in self.candidates
            if c.id in by_id and c.kind == "java_validation_message"
        }

    def _locale_bundle(self) -> LocaleBundle:
        return LocaleBundle(
            source_lang=self.plan.source_lang,
            target_langs=self.task.target_langs,
            entries=self.entries,
            translations=self.translations,
            locale_dir=self.plan.locale_dir,
            validation_keys=self._validation_keys(),
        )

    def _locale_tables(self) -> dict[str, dict[str, str]]:
        """lang -> {key: text} for every language, read with the framework's locale layout."""
        langs = [self.plan.source_lang, *self.task.target_langs]
        return {
            lang: load_locale_table(self.workspace, self.plan.locale_dir, lang, self.plan.framework)
            for lang in langs
        }

    async def _stage_locale(self) -> None:
        await self.events.emit("stage_changed", {"stage": "LOCALE"})
        results = get_locale_writer(self.plan.framework).write(self.workspace, self._locale_bundle())
        for r in results:
            if r.path not in self.changed_files and r.added:
                self.changed_files.append(r.path)
        await self.events.emit(
            "locale_completed",
            {"files": [r.path for r in results], "added": sum(r.added for r in results)},
        )
        await self.session.commit()

    async def _stage_verify(self) -> Any:
        await set_status(self.session, self.task, "VERIFYING", stage="VERIFY")
        await self.events.emit("stage_changed", {"stage": "VERIFY"})
        await self.session.commit()
        langs = [self.plan.source_lang, *self.task.target_langs]
        async with self.tracer.span("stage.verify", "stage") as sp:
            report = await asyncio.to_thread(
                Validator().validate,
                self.workspace,
                self.changed_files,
                self.plan.locale_dir,
                langs,
                new_keys=set(self.entries),
                replaced_texts=self._replaced_texts(),
                framework=self.plan.framework,
                locale_tables=self._locale_tables(),
            )
            sp.status = "ok" if report.passed else "error"
            sp.metadata["issues"] = (
                len(report.syntax_errors)
                + len(report.missing_keys)
                + len(report.placeholder_mismatches)
                + len(report.residual_cjk)
            )
        self.validation = report.to_dict()
        await self.events.emit("validation_report", self.validation)
        await self.session.commit()
        if not report.passed:
            await self._recall_episodic_for_failure(report.summary())
            raise WorkflowError("VALIDATION_FAILED", report.summary())
        return report

    async def _recall_episodic_for_failure(self, summary: str) -> None:
        """Surface verified historical fixes for this failure signature."""
        recalled = await recall_episodic(
            self.session, framework=self.plan.framework, error_text=summary, limit=3
        )
        if recalled:
            await self.events.emit(
                "memory_recalled",
                {
                    "count": len(recalled),
                    "signatures": [r.error_signature for r in recalled],
                    "fix_strategies": [r.fix_strategy for r in recalled],
                },
            )
            await self.session.commit()

    async def _stage_approval(self, report: Any) -> str:
        await set_status(self.session, self.task, "WAITING_APPROVAL", stage="APPROVAL")
        diff = self._build_diff()
        preview_id = self.artifacts.save(self.task.id, "preview_diff", diff)
        translations_preview = [
            {"key": k, "source": self.entries[k], **self.translations.get(k, {})}
            for k in sorted(self.entries)
        ]
        cp = TaskCheckpoint(
            task_id=self.task.id,
            checkpoint_type="pre_push",
            risk_level="REMOTE_MUTATION",
            pending_action={
                "op": "git_push",
                "branch": self.task.target_branch,
                "files": self.changed_files,
            },
            preview_artifact=preview_id,
            translations=translations_preview,
            validation_report=report.to_dict(),
            agent_state={
                "plan": self.plan.__dict__,
                "decisions": [d.__dict__ for d in self.decisions],
            },
        )
        self.session.add(cp)
        await self.session.flush()
        # The task now rests until a human acts: persist the spend so the UI shows it.
        await self._flush_usage()
        await self.events.emit(
            "approval_required",
            {
                "checkpoint_id": cp.id,
                "risk_level": cp.risk_level,
                "files": self.changed_files,
                "translations": len(translations_preview),
                "validation": report.summary(),
                "preview_artifact": preview_id,
            },
        )
        return cp.id

    # ================================================================== approval resume
    async def _apply_human_edits(self, edits: dict[str, Any]) -> None:
        """Apply translation overrides and ignored keys from the HITL UI, then rewrite locale files."""
        changed_keys: set[str] = set()
        for key, text in (edits.get("translations") or {}).items():
            lang = edits.get("lang") or (self.task.target_langs[0] if self.task.target_langs else "en-US")
            self.translations.setdefault(key, {})[lang] = text
            changed_keys.add(key)
        ignored: list[str] = edits.get("ignore_keys") or []
        for key in ignored:
            self.entries.pop(key, None)
            self.translations.pop(key, None)
        if ignored:
            # Also remove the t() calls for ignored keys so the source text is restored.
            await self._revert_ignored(ignored)
            # Ignored sites are no longer "approved", otherwise the residual check would flag
            # the very text we just restored on purpose.
            dropped = set(ignored)
            self.decisions = [d for d in self.decisions if d.i18n_key not in dropped]
        # force_keys: the reviewer's edits are authoritative and replace model output.
        writer = get_locale_writer(self.plan.framework)
        writer.write(self.workspace, self._locale_bundle(), force_keys=changed_keys | set(ignored))
        # Dropped keys must also disappear from the locale files.
        for lang in [self.plan.source_lang, *self.task.target_langs]:
            writer.remove_keys(self.workspace, self.plan.locale_dir, lang, set(ignored))
        await self.events.emit(
            "human_edits_applied", {"translations": len(changed_keys), "ignored": len(ignored)}
        )

    async def _revert_ignored(self, keys: list[str]) -> None:
        """Restore original source text for keys the reviewer marked as 'do not internationalise'.

        Deterministic: re-run the rewrite from the ORIGINAL candidate list minus ignored keys,
        on a fresh copy of each affected file. The original bytes are kept as an artifact.
        """
        ignored_ids = {d.candidate_id for d in self.decisions if d.i18n_key in keys}
        if not ignored_ids:
            return
        for rel in self.changed_files:
            cands = [c for c in self.candidates if c.file == rel]
            if not any(c.id in ignored_ids for c in cands):
                continue
            original = self._original_bytes(rel)
            if original is None:
                continue
            (self.workspace / rel).write_bytes(original)
            rewriter = self._rewriter()
            res = rewriter.rewrite_file(
                self.workspace / rel,
                cands,
                [d for d in self.decisions if d.candidate_id not in ignored_ids],
            )
            if res.changed:
                rewriter.apply(self.workspace / rel, res)

    def _original_bytes(self, rel: str) -> bytes | None:
        """Fetch the pristine file content from the source project (never from the workspace)."""
        source_root = Path(self.project.repo_url)
        p = source_root / rel
        return p.read_bytes() if p.is_file() else None

    # ================================================================== git
    async def _git_push(self) -> dict[str, Any]:
        """Commit the workspace changes on the target branch; push when a remote exists.

        The workspace carries a baseline commit of the pristine source (see _stage_clone),
        so the commit produced here is exactly the i18n change set. Without a remote (local
        demo mode) the commit simply stays in the workspace.
        """
        repo = self.workspace
        branch = self.task.target_branch

        def git(*args: str) -> str:
            return run_git(repo, *args)

        async with self.tracer.span("git.push", "tool", metadata={"branch": branch}) as sp:
            await asyncio.to_thread(git, "checkout", "-q", "-B", branch)
            status = await asyncio.to_thread(git, "status", "--porcelain", "--untracked-files=all")
            if not status:
                sp.metadata["files"] = 0
                return {"mr_url": "", "commit_sha": "", "branch": branch, "files": []}
            # Porcelain v1 is `XY<space>PATH`: two status chars, then a space. `ln[3:]` silently
            # eats the first path character when the status is `M ` (both letters + space + the
            # separator). Split instead, and keep renames (`R  old -> new`) on the new path.
            files = []
            for ln in status.splitlines():
                path = ln.split(maxsplit=1)[-1]
                if " -> " in path:
                    path = path.split(" -> ", 1)[1]
                files.append(path)
            await asyncio.to_thread(git, "add", "-A")
            await asyncio.to_thread(
                git,
                "-c",
                f"user.name={GIT_AUTHOR[0]}",
                "-c",
                f"user.email={GIT_AUTHOR[1]}",
                "commit",
                "-q",
                "-m",
                f"feat(i18n): internationalise {len(files)} files [task {self.task.id[:8]}]",
            )
            sha = await asyncio.to_thread(git, "rev-parse", "--short", "HEAD")
            sp.metadata.update({"commit": sha, "files": len(files)})
            remote = await asyncio.to_thread(git, "remote")
            if not remote:
                # Local-only mode (no origin): the commit stays in the workspace.
                sp.metadata["pushed"] = False
                return {"mr_url": "", "commit_sha": sha, "branch": branch, "files": files, "pushed": False}
            push_url = self._push_url()
            if push_url:
                # One-off authenticated URL: the token never reaches .git/config or the log.
                await asyncio.to_thread(git, "push", push_url, f"HEAD:refs/heads/{branch}")
            else:
                await asyncio.to_thread(git, "push", "-u", "origin", branch)
            sp.metadata["pushed"] = True
            created = await self._create_merge_request(branch, files)
            mr_url = created or self._merge_request_url(branch)
            sp.metadata["mr_created"] = bool(created)
            self.task.mr_url = mr_url
            return {
                "mr_url": mr_url,
                "mr_created": bool(created),
                "commit_sha": sha,
                "branch": branch,
                "files": files,
                "pushed": True,
            }

    # ================================================================== git remotes
    def _inherit_remote(self, workspace: Path, source: Path) -> None:
        """Copy the source repository's `origin` onto the workspace so the push has a target.

        Only the URL is copied; `--no-verify` is not used and no hooks are transferred. The
        token (when present) is injected per-push through a credential URL instead of being
        written into `.git/config`, so it never lands on disk.

        `source` must itself be the repository root. Running git inside a plain subdirectory
        would otherwise resolve the PARENT checkout's origin: fixtures/ inside this very repo
        picked up the Lingrove GitHub remote in CI and tried to push demo data there. That is
        why we explicitly require `source/.git` before inheriting anything.
        """
        if not (source / ".git").exists():
            return  # plain directory inside another checkout: local-only demo mode
        try:
            url = run_git(source, "remote", "get-url", "origin")
        except WorkflowError:
            return  # the source is not a git repo / has no origin: local-only demo mode
        if not url:
            return
        run_git(workspace, "remote", "add", "origin", redact(url))
        self._origin_url = url

    def _push_url(self) -> str:
        """`https://host/ns/repo.git` + access token -> a one-off authenticated URL."""
        url = getattr(self, "_origin_url", "")
        token = decrypt_secret(self.project.access_token_enc or "")
        if not token or not url.startswith("https://"):
            return ""
        parsed = urlparse(url)
        hostname = parsed.hostname or ""
        user = "x-access-token" if "github" in hostname else "oauth2"
        netloc = user + ":" + quote(token, safe="") + "@" + hostname
        if parsed.port:
            netloc += ":" + str(parsed.port)
        return urlunparse((parsed.scheme, netloc, parsed.path, "", "", ""))

    def _merge_request_url(self, branch: str) -> str:
        """Best-effort MR/PR link for common hosts; empty when the host is unknown."""
        url = getattr(self, "_origin_url", "")
        if not url or not branch:
            return ""
        base = url.removesuffix(".git")
        if "gitlab" in base:
            return f"{base}/-/merge_requests/new?merge_request[source_branch]={branch}"
        if "github" in base:
            return f"{base}/compare/{self.task.source_branch}...{branch}?expand=1"
        return ""

    async def _create_merge_request(
        self, branch: str, files: list[str], *, client: httpx.AsyncClient | None = None
    ) -> str:
        """Create the MR/PR through the provider API; "" when unavailable."""
        token = decrypt_secret(self.project.access_token_enc or "")
        url = getattr(self, "_origin_url", "")
        if not token or not url.startswith(("http://", "https://")):
            return ""
        try:
            if "gitlab" in url:
                return await self._create_gitlab_mr(url, branch, token, files, client)
            if "github" in url:
                return await self._create_github_pr(url, branch, token, files, client)
        except Exception as exc:  # MR creation must never fail the migration
            logger.warning("merge request creation failed: %s", exc)
        return ""

    async def _create_gitlab_mr(
        self, url: str, branch: str, token: str, files: list[str], client=None
    ) -> str:
        parsed = urlparse(url)
        path = parsed.path.strip("/").removesuffix(".git")
        api = parsed.scheme + "://" + (parsed.hostname or "")
        if parsed.port:
            api += ":" + str(parsed.port)
        endpoint = api + "/api/v4/projects/" + quote(path, safe="") + "/merge_requests"
        payload = {
            "source_branch": branch,
            "target_branch": self.task.source_branch or self.project.default_branch or "main",
            "title": f"feat(i18n): internationalise {len(files)} files",
            "description": "Automated i18n migration by Lingrove.",
            "remove_source_branch": True,
        }

        async def call(http: httpx.AsyncClient) -> str:
            resp = await http.post(endpoint, json=payload, headers={"PRIVATE-TOKEN": token})
            if resp.status_code >= 400:
                return ""
            return str((resp.json() or {}).get("web_url") or "")

        if client is not None:
            return await call(client)
        async with httpx.AsyncClient(timeout=20) as http:
            return await call(http)

    async def _create_github_pr(
        self, url: str, branch: str, token: str, files: list[str], client=None
    ) -> str:
        parsed = urlparse(url)
        path = parsed.path.strip("/").removesuffix(".git")
        owner, _, repo = path.partition("/")
        if not owner or not repo:
            return ""
        host = parsed.hostname or ""
        api = "https://api.github.com" if host == "github.com" else parsed.scheme + "://" + host + "/api/v3"
        endpoint = api + "/repos/" + owner + "/" + repo + "/pulls"
        payload = {
            "title": f"feat(i18n): internationalise {len(files)} files",
            "head": branch,
            "base": self.task.source_branch or self.project.default_branch or "main",
            "body": "Automated i18n migration by Lingrove.",
        }
        headers = {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json"}

        async def call(http: httpx.AsyncClient) -> str:
            resp = await http.post(endpoint, json=payload, headers=headers)
            if resp.status_code >= 400:
                return ""
            return str((resp.json() or {}).get("html_url") or "")

        if client is not None:
            return await call(client)
        async with httpx.AsyncClient(timeout=20) as http:
            return await call(http)

    # ================================================================== helpers
    def _planning_system_prompt(self) -> str:
        return (
            "You are the planning agent of an i18n migration platform. Explore the repository with the "
            "read-only tools, determine the framework, i18n library, locale directory and key style, then "
            "call finish_plan exactly once with a MigrationPlan. Never guess contents you have "
            "not read. "
            "Be efficient: package.json/config files plus a representative component are enough; do NOT read "
            "every source file. You have a hard budget of roughly six tool calls, after which you MUST call "
            "finish_plan with the best plan supported by what you have seen."
        )

    def _planning_task_message(self) -> str:
        return (
            f"Plan the internationalisation of this repository. Source language is zh-CN, target languages: "
            f"{', '.join(self.task.target_langs)}. Inspect package.json / config files first, "
            "then call finish_plan."
        )

    def _memory_brief(self) -> str:
        if self.project_ctx is None or not self.project_ctx.memory_count:
            return ""
        brief = self.project_ctx.prompt_brief()
        return "\n\n" + brief if brief else ""

    def _classify_system_prompt(self) -> str:
        return (
            "You classify source-code text sites for internationalisation. For each item decide need_i18n "
            "(true only for user-facing copy), produce a snake/dot i18n_key consistent with the file path, "
            "and turn interpolated expressions into {{var}} placeholders. Logs, comments, tests, SQL, regex, "
            "enum values, component names and internal identifiers must have need_i18n=false. Items whose "
            "scope is 'module' (Vue) or class/module (React) are rewritten through the project i18n "
            "instance, so they are still classified by semantics; never invent placeholders. "
            "Reply with JSON matching the ClassificationBatch schema: "
            '{"items": [...]}.'
        ) + self._memory_brief()

    def _translate_system_prompt(self) -> str:
        return (
            "You translate UI copy. Preserve every {{placeholder}} exactly, keep the same tone, and reply "
            'with JSON matching TranslationBatch: {"items": [{"i18n_key", "source_text", '
            '"translated_text"}]}.'
        ) + self._memory_brief()

    def _classify_item(self, c: Any) -> dict[str, Any]:
        return {
            "id": c.id,
            "text": c.text,
            "kind": c.kind,
            "node_type": c.node_type,
            "file": c.file,
            "line": c.line,
            "attr": c.attr_name,
            "template": c.template,
            "placeholders": c.placeholders,
            "enclosing": c.enclosing,
            "line_code": c.line_code,
            "scope": c.scope,
            "context": c.context,
        }

    def _fallback_key(self, c: Any) -> str:
        import hashlib

        stem = c.file.rsplit(".", 1)[0].replace("/", ".").strip(".")
        return f"{stem}.{hashlib.sha1(c.text.encode()).hexdigest()[:8]}"

    def _replaced_texts(self) -> dict[str, list[str]]:
        """file -> source texts that were approved (used for content-based residual checks)."""
        approved_ids = {d.candidate_id for d in self.decisions}
        out: dict[str, list[str]] = {}
        for c in self.candidates:
            if c.id in approved_ids:
                out.setdefault(c.file, []).append(c.text)
        return out

    # Ignore patterns a planner may legitimately use: build output, VCS, dependencies,
    # tests, locale packs, entry/bootstrap files. A model must never be allowed to skip a
    # source directory wholesale (a real DeepSeek plan ignored src/utils/** and silently
    # dropped every user-facing toast in that module).
    _SAFE_IGNORE_HINTS = (
        "node_modules",
        "dist",
        "build",
        "out",
        "coverage",
        ".git",
        "target",
        ".venv",
        "__pycache__",
        "test",
        "spec",
        "locale",
        "i18n.ts",
        "i18n.js",
        "i18n/",
        "main.ts",
        "main.js",
        "package.json",
        "pom.xml",
        "build.gradle",
        "config",
        "storybook",
        "mock",
    )

    @classmethod
    def _guard_plan_ignore_paths(cls, patterns: list[str]) -> tuple[list[str], list[str]]:
        kept: list[str] = []
        dropped: list[str] = []
        for pattern in patterns or []:
            lowered = str(pattern).lower()
            if any(hint in lowered for hint in cls._SAFE_IGNORE_HINTS):
                kept.append(pattern)
            else:
                dropped.append(pattern)
        return kept, dropped

    def _ignored(self, rel: str) -> bool:
        # Plan/memory ignore rules may be directory prefixes, globs or exact files.
        return any(path_matches(rel, pattern) for pattern in self.plan.ignore_paths)

    def _record_step(self, phase: str):
        async def _cb(info: dict[str, Any]) -> None:
            self._step_seq += 1
            step_no = self._step_seq
            row = AgentStep(
                task_id=self.task.id,
                step_no=step_no,
                phase=phase,
                thought=info.get("thought", ""),
                tool_name=info.get("tool", ""),
                tool_args=info.get("args", {}),
                args_hash=info.get("args_hash", ""),
                tool_result_summary=info.get("observation", "")[:2000],
                status="done",
            )
            async with self._db_lock:
                self.session.add(row)
                await self.session.flush()
            await self.events.emit(
                "tool_end",
                {
                    "step": step_no,
                    "phase": phase,
                    **{k: v for k, v in info.items() if k != "thought"},
                },
            )
            if info.get("thought"):
                await self.events.emit("agent_thought", {"phase": phase, "thought": info["thought"]})

        return _cb

    def _build_diff(self) -> str:
        source_root = Path(self.project.repo_url)
        parts: list[str] = []
        for rel in self.changed_files:
            before = (
                (source_root / rel).read_text(encoding="utf-8", errors="replace")
                if (source_root / rel).is_file()
                else ""
            )
            after = (self.workspace / rel).read_text(encoding="utf-8", errors="replace")
            parts.extend(
                difflib.unified_diff(
                    before.splitlines(keepends=True),
                    after.splitlines(keepends=True),
                    fromfile=f"a/{rel}",
                    tofile=f"b/{rel}",
                )
            )
        return "".join(parts)

    def _count_by(self, items: list, key) -> dict[str, int]:
        out: dict[str, int] = {}
        for it in items:
            k = key(it)
            out[k] = out.get(k, 0) + 1
        return dict(sorted(out.items()))

    def _reject_reason(self, cid: str) -> str:
        return self._reject_reasons.get(cid, "rejected")

    async def _fail(self, code: str, message: str) -> None:
        logger.error("task %s failed at %s: %s %s", self.task.id, self.task.current_stage, code, message)
        try:
            await set_status(self.session, self.task, "FAILED", error_code=code, error_msg=message)
            await self.events.emit("task_failed", {"code": code, "message": message[:500]})
            await self._flush_usage()
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            logger.exception("failed to mark task %s as FAILED", self.task.id)

    async def _flush_usage(self) -> None:
        u = self.tracer.total
        self.task.total_prompt_tokens = u.prompt_tokens
        self.task.total_completion_tokens = u.completion_tokens
        self.task.total_cached_tokens = u.cached_tokens
        self.task.estimated_cost_usd = round(u.cost_usd, 6)
        await self.events.emit(
            "token_usage",
            {
                "prompt": u.prompt_tokens,
                "completion": u.completion_tokens,
                "cached": u.cached_tokens,
                "cost_usd": round(u.cost_usd, 6),
            },
        )
