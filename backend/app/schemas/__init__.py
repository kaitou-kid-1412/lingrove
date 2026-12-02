"""Pydantic request/response schemas for the v1 API."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


# ----------------------------------------------------------------- projects
class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    repo_url: str = Field(min_length=1, max_length=512)
    repo_provider: str = "local"
    framework: str = "auto"
    default_branch: str = "main"
    access_token: str = ""


class ProjectUpdate(BaseModel):
    name: str | None = None
    framework: str | None = None
    default_branch: str | None = None
    access_token: str | None = None


class ProjectOut(BaseModel):
    id: str
    name: str
    repo_url: str
    repo_provider: str
    framework: str
    default_branch: str
    has_token: bool
    detected_config: dict[str, Any]
    created_at: datetime

    model_config = {"from_attributes": True}


# ----------------------------------------------------------------- tasks
class TaskCreate(BaseModel):
    project_id: str
    source_branch: str = "main"
    target_branch: str = ""
    target_langs: list[str] = Field(default_factory=lambda: ["en-US"])
    mode: str = "agent"


class TaskOut(BaseModel):
    id: str
    project_id: str
    trace_id: str
    source_branch: str
    target_branch: str
    target_langs: list[str]
    mode: str
    status: str
    current_stage: str
    version: int
    mr_url: str
    total_prompt_tokens: int
    total_completion_tokens: int
    total_cached_tokens: int
    estimated_cost_usd: float
    total_candidates: int
    total_files: int
    total_batches: int
    error_code: str
    error_msg: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None

    model_config = {"from_attributes": True}


# ----------------------------------------------------------------- checkpoints
class ApprovalDecision(BaseModel):
    decision: str = Field(pattern="^(approve|edit_and_approve|reject)$")
    translations: dict[str, str] = Field(default_factory=dict)
    lang: str = ""
    ignore_keys: list[str] = Field(default_factory=list)
    feedback: str = ""


class CheckpointOut(BaseModel):
    id: str
    task_id: str
    checkpoint_type: str
    risk_level: str
    approval_status: str
    pending_action: dict[str, Any]
    preview_artifact: str
    translations: list[dict[str, Any]]
    validation_report: dict[str, Any]
    human_feedback: str
    created_at: datetime

    model_config = {"from_attributes": True}


class TraceOut(BaseModel):
    trace_id: str
    spans: list[dict[str, Any]]
    totals: dict[str, Any]


class EventOut(BaseModel):
    id: int
    type: str
    payload: dict[str, Any]
