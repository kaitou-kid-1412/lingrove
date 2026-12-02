"""ORM models for Lingrove (MySQL 8.0+ first, SQLite-compatible for tests)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BIGINT,
    CHAR,
    DATETIME,
    JSON,
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


def _uuid() -> str:
    return uuid.uuid4().hex


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DATETIME(), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DATETIME(), server_default=func.now(), onupdate=func.now())


# --------------------------------------------------------------------------------------
# Projects & long-term memory
# --------------------------------------------------------------------------------------
class Project(Base, TimestampMixin):
    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(CHAR(32), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    repo_url: Mapped[str] = mapped_column(String(512), nullable=False)
    repo_provider: Mapped[str] = mapped_column(String(16), default="local", nullable=False)
    framework: Mapped[str] = mapped_column(String(32), default="auto", nullable=False)
    default_branch: Mapped[str] = mapped_column(String(128), default="main")
    access_token_enc: Mapped[str] = mapped_column(Text, default="", nullable=False)
    detected_config: Mapped[dict] = mapped_column(JSON, default=dict)

    memories: Mapped[list[ProjectMemory]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    tasks: Mapped[list[I18nTask]] = relationship(back_populates="project")


class ProjectMemory(Base):
    """Long-term memory scoped to a project: conventions, glossary entries and ignore rules."""

    __tablename__ = "project_memories"
    __table_args__ = (
        UniqueConstraint("project_id", "memory_type", "mem_key", name="uq_project_mem_type_key"),
        Index("ix_project_memories_project_type", "project_id", "memory_type", "is_active"),
    )

    id: Mapped[str] = mapped_column(CHAR(32), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(CHAR(32), ForeignKey("projects.id"), nullable=False)
    memory_type: Mapped[str] = mapped_column(String(16), nullable=False)
    mem_key: Mapped[str] = mapped_column(String(255), nullable=False)
    mem_value: Mapped[dict] = mapped_column(JSON, default=dict)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="auto_inferred")
    embedding: Mapped[list | None] = mapped_column(JSON, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    updated_at: Mapped[datetime] = mapped_column(DATETIME(), server_default=func.now(), onupdate=func.now())

    project: Mapped[Project] = relationship(back_populates="memories")


# --------------------------------------------------------------------------------------
# Tasks, steps, events, batches
# --------------------------------------------------------------------------------------
class I18nTask(Base, TimestampMixin):
    __tablename__ = "i18n_tasks"
    __table_args__ = (
        Index("ix_tasks_status_created", "status", "created_at"),
        Index("ix_tasks_project_created", "project_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(CHAR(32), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(CHAR(32), ForeignKey("projects.id"), nullable=False)
    trace_id: Mapped[str] = mapped_column(CHAR(32), nullable=False, default=_uuid)
    source_branch: Mapped[str] = mapped_column(String(128), default="main")
    target_branch: Mapped[str] = mapped_column(String(160), nullable=False)
    target_langs: Mapped[list] = mapped_column(JSON, default=lambda: ["en-US"])
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="agent")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING")
    current_stage: Mapped[str] = mapped_column(String(24), nullable=False, default="INIT")
    # Optimistic-lock version for CAS transitions (worker claim & stage changes)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    workspace_path: Mapped[str] = mapped_column(String(512), default="")
    mr_url: Mapped[str] = mapped_column(String(512), default="")
    # Token / cost aggregation
    total_prompt_tokens: Mapped[int] = mapped_column(BIGINT, default=0)
    total_completion_tokens: Mapped[int] = mapped_column(BIGINT, default=0)
    total_cached_tokens: Mapped[int] = mapped_column(BIGINT, default=0)
    estimated_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    # Progress counters
    total_candidates: Mapped[int] = mapped_column(Integer, default=0)
    total_files: Mapped[int] = mapped_column(Integer, default=0)
    total_batches: Mapped[int] = mapped_column(Integer, default=0)
    error_code: Mapped[str] = mapped_column(String(32), default="")
    error_msg: Mapped[str] = mapped_column(Text, default="")
    started_at: Mapped[datetime | None] = mapped_column(DATETIME(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DATETIME(), nullable=True)

    project: Mapped[Project] = relationship(back_populates="tasks")
    steps: Mapped[list[AgentStep]] = relationship(back_populates="task", cascade="all, delete-orphan")
    events: Mapped[list[TaskEvent]] = relationship(back_populates="task", cascade="all, delete-orphan")
    batches: Mapped[list[TaskBatch]] = relationship(back_populates="task", cascade="all, delete-orphan")


class AgentStep(Base):
    """One ReAct iteration: a model thought + the tool it decided to call."""

    __tablename__ = "agent_steps"
    __table_args__ = (Index("ix_agent_steps_task_step", "task_id", "step_no"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(CHAR(32), ForeignKey("i18n_tasks.id"), nullable=False)
    step_no: Mapped[int] = mapped_column(Integer, nullable=False)
    phase: Mapped[str] = mapped_column(String(24), nullable=False, default="plan")
    thought: Mapped[str] = mapped_column(Text, default="")
    tool_name: Mapped[str] = mapped_column(String(64), default="")
    tool_args: Mapped[dict] = mapped_column(JSON, default=dict)
    args_hash: Mapped[str] = mapped_column(String(64), default="")
    tool_result_summary: Mapped[str] = mapped_column(Text, default="")
    artifact_id: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="running")
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cached_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DATETIME(), server_default=func.now())

    task: Mapped[I18nTask] = relationship(back_populates="steps")


class TaskEvent(Base):
    """Durable event log backing the SSE stream; `id` doubles as the SSE event id."""

    __tablename__ = "task_events"
    __table_args__ = (Index("ix_task_events_task_id", "task_id", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(CHAR(32), ForeignKey("i18n_tasks.id"), nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DATETIME(), server_default=func.now())

    task: Mapped[I18nTask] = relationship(back_populates="events")


class TaskBatch(Base):
    """Unit of resumable work for the Map-Reduce stages (classify / translate)."""

    __tablename__ = "task_batches"
    __table_args__ = (
        UniqueConstraint("task_id", "stage", "batch_no", name="uq_task_stage_batch"),
        Index("ix_task_batches_task_status", "task_id", "status"),
    )

    id: Mapped[str] = mapped_column(CHAR(32), primary_key=True, default=_uuid)
    task_id: Mapped[str] = mapped_column(CHAR(32), ForeignKey("i18n_tasks.id"), nullable=False)
    stage: Mapped[str] = mapped_column(String(16), nullable=False)
    batch_no: Mapped[int] = mapped_column(Integer, nullable=False)
    item_ids: Mapped[list] = mapped_column(JSON, default=list)
    item_count: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    result_artifact: Mapped[str] = mapped_column(String(256), default="")
    error_msg: Mapped[str] = mapped_column(Text, default="")
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DATETIME(), server_default=func.now(), onupdate=func.now())

    task: Mapped[I18nTask] = relationship(back_populates="batches")


# --------------------------------------------------------------------------------------
# Observability & HITL
# --------------------------------------------------------------------------------------
class TraceSpan(Base):
    """Parent/child span tree for latency + token observability."""

    __tablename__ = "trace_spans"
    __table_args__ = (Index("ix_trace_spans_trace_started", "trace_id", "started_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trace_id: Mapped[str] = mapped_column(CHAR(32), nullable=False)
    task_id: Mapped[str] = mapped_column(CHAR(32), ForeignKey("i18n_tasks.id"), nullable=False)
    parent_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("trace_spans.id"), nullable=True)
    span_name: Mapped[str] = mapped_column(String(128), nullable=False)
    span_type: Mapped[str] = mapped_column(String(16), nullable=False)
    model_name: Mapped[str] = mapped_column(String(64), default="")
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cached_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="ok")
    metadata_: Mapped[dict] = mapped_column("metadata", JSON, default=dict)
    started_at: Mapped[datetime] = mapped_column(DATETIME(), server_default=func.now())


class TaskCheckpoint(Base):
    """HITL suspension point. Stores everything needed to resume the workflow exactly."""

    __tablename__ = "task_checkpoints"

    id: Mapped[str] = mapped_column(CHAR(32), primary_key=True, default=_uuid)
    task_id: Mapped[str] = mapped_column(CHAR(32), ForeignKey("i18n_tasks.id"), nullable=False)
    checkpoint_type: Mapped[str] = mapped_column(String(16), nullable=False, default="pre_push")
    risk_level: Mapped[str] = mapped_column(String(16), nullable=False, default="REMOTE_MUTATION")
    pending_action: Mapped[dict] = mapped_column(JSON, default=dict)
    preview_artifact: Mapped[str] = mapped_column(String(256), default="")
    translations: Mapped[list] = mapped_column(JSON, default=list)
    validation_report: Mapped[dict] = mapped_column(JSON, default=dict)
    approval_status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    human_edits: Mapped[dict] = mapped_column(JSON, default=dict)
    human_feedback: Mapped[str] = mapped_column(Text, default="")
    agent_state: Mapped[dict] = mapped_column(JSON, default=dict)
    resolved_at: Mapped[datetime | None] = mapped_column(DATETIME(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DATETIME(), server_default=func.now())


# --------------------------------------------------------------------------------------
# Episodic memory & evaluation
# --------------------------------------------------------------------------------------
class EpisodicMemory(Base):
    """Cross-project 'failure -> verified fix' experience.

    Written only after a fix passes validation.
    """

    __tablename__ = "episodic_memories"
    __table_args__ = (Index("ix_episodic_framework", "framework", "is_active"),)

    id: Mapped[str] = mapped_column(CHAR(32), primary_key=True, default=_uuid)
    framework: Mapped[str] = mapped_column(String(32), nullable=False)
    error_signature: Mapped[str] = mapped_column(String(255), nullable=False)
    code_pattern: Mapped[str] = mapped_column(Text, default="")
    root_cause: Mapped[str] = mapped_column(Text, default="")
    fix_strategy: Mapped[str] = mapped_column(Text, default="")
    embedding: Mapped[list | None] = mapped_column(JSON, nullable=True)
    hit_count: Mapped[int] = mapped_column(Integer, default=0)
    success_count: Mapped[int] = mapped_column(Integer, default=0)
    fail_count: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DATETIME(), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DATETIME(), server_default=func.now(), onupdate=func.now())


class EvalRun(Base):
    __tablename__ = "eval_runs"

    id: Mapped[str] = mapped_column(CHAR(32), primary_key=True, default=_uuid)
    run_name: Mapped[str] = mapped_column(String(128), nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="agent")
    model_name: Mapped[str] = mapped_column(String(64), default="")
    prompt_version: Mapped[str] = mapped_column(String(32), default="v1")
    ablation_flags: Mapped[dict] = mapped_column(JSON, default=dict)
    k_trials: Mapped[int] = mapped_column(Integer, default=1)
    summary: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DATETIME(), server_default=func.now())


class EvalResult(Base):
    __tablename__ = "eval_results"
    __table_args__ = (Index("ix_eval_results_run_case", "run_id", "case_id"),)

    id: Mapped[str] = mapped_column(CHAR(32), primary_key=True, default=_uuid)
    run_id: Mapped[str] = mapped_column(CHAR(32), ForeignKey("eval_runs.id"), nullable=False)
    case_id: Mapped[str] = mapped_column(String(64), nullable=False)
    framework: Mapped[str] = mapped_column(String(32), default="")
    trial_no: Mapped[int] = mapped_column(Integer, default=1)
    precision_score: Mapped[float] = mapped_column(Float, default=0.0)
    recall_score: Mapped[float] = mapped_column(Float, default=0.0)
    f1_score: Mapped[float] = mapped_column(Float, default=0.0)
    false_positive_rate: Mapped[float] = mapped_column(Float, default=0.0)
    build_passed: Mapped[bool] = mapped_column(Boolean, default=False)
    placeholder_ok: Mapped[bool] = mapped_column(Boolean, default=False)
    glossary_hit_rate: Mapped[float] = mapped_column(Float, default=0.0)
    judge_score: Mapped[float] = mapped_column(Float, default=0.0)
    passed: Mapped[bool] = mapped_column(Boolean, default=False)
    failure_category: Mapped[str] = mapped_column(String(32), default="")
    tokens_used: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    trace_id: Mapped[str] = mapped_column(CHAR(32), default="")
