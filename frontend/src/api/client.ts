import { useCallback, useEffect, useRef, useState } from "react";

const BASE = "/api/v1";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!res.ok) {
    const body = await res.text().catch(() => "");
    throw new Error(`${res.status} ${res.statusText}: ${body.slice(0, 300)}`);
  }
  return res.status === 204 ? (undefined as T) : res.json();
}

// ----------------------------------------------------------------- types
export type Project = {
  id: string;
  name: string;
  repo_url: string;
  repo_provider: string;
  framework: string;
  default_branch: string;
  has_token: boolean;
  detected_config: Record<string, unknown>;
  created_at: string;
};

export type Task = {
  id: string;
  project_id: string;
  trace_id: string;
  source_branch: string;
  target_branch: string;
  target_langs: string[];
  mode: string;
  status: string;
  current_stage: string;
  version: number;
  mr_url: string;
  total_prompt_tokens: number;
  total_completion_tokens: number;
  total_cached_tokens: number;
  estimated_cost_usd: number;
  total_candidates: number;
  total_files: number;
  total_batches: number;
  error_code: string;
  error_msg: string;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
};

export type Checkpoint = {
  id: string;
  task_id: string;
  checkpoint_type: string;
  risk_level: string;
  approval_status: string;
  pending_action: Record<string, unknown>;
  preview_artifact: string;
  translations: Array<Record<string, string>>;
  validation_report: Record<string, unknown>;
  human_feedback: string;
  created_at: string;
};

export type TaskEvent = { id: number; type: string; payload: Record<string, unknown> };

export type TraceSpan = {
  id: number;
  name: string;
  type: string;
  model_name: string;
  parent_id: number | null;
  latency_ms: number;
  prompt_tokens: number;
  completion_tokens: number;
  cost_usd: number;
  status: string;
  metadata: Record<string, unknown>;
};

export type Trace = {
  trace_id: string;
  spans: TraceSpan[];
  totals: { prompt_tokens: number; completion_tokens: number; cached_tokens: number; cost_usd: number; latency_ms: number };
  by_type_ms: Record<string, number>;
};

// ----------------------------------------------------------------- evals (M4)
export type EvalAggregate = {
  trials: number;
  precision: number;
  recall: number;
  f1: number;
  false_positive_rate: number;
  glossary_hit_rate: number;
  build_pass_rate: number;
  placeholder_rate: number;
  pass_rate: number;
  tokens_used: number;
  cost_usd: number;
  duration_ms: number;
};

export type EvalRow = {
  mode: string;
  case_id: string;
  framework: string;
  trial_no: number;
  precision: number;
  recall: number;
  f1: number;
  false_positive_rate: number;
  build_passed: boolean;
  placeholder_ok: boolean;
  glossary_hit_rate: number;
  judge_score: number;
  passed: boolean;
  failure_category: string;
  tokens_used: number;
  cost_usd: number;
  duration_ms: number;
  expected_total: number;
  expected_hit: number;
  rejected_total: number;
  rejected_approved: number;
  keys: number;
  changed_files: number;
  aborted: boolean;
  error: string;
};

export type EvalModeSummary = {
  run_name: string;
  mode: string;
  model_name: string;
  fixtures: string[];
  k_trials: number;
  rows: EvalRow[];
  aggregate: EvalAggregate;
  pass_at_k: Record<string, { n: number; c: number; value: number }>;
  pass_hat_k: Record<string, { n: number; c: number; value: number }>;
  failure_distribution: Record<string, number>;
};

export type EvalSummary = {
  run_name: string;
  fixtures: string[];
  modes: string[];
  k_trials: number;
  run_ids: string[];
  runs: Array<{
    id: string;
    run_name: string;
    mode: string;
    model_name: string;
    k_trials: number;
    aggregate: EvalAggregate;
    pass_at_k: Record<string, { n: number; c: number; value: number }>;
    pass_hat_k: Record<string, { n: number; c: number; value: number }>;
    failure_distribution: Record<string, number>;
  }>;
  rows: EvalRow[];
  aggregates: Record<string, EvalAggregate>;
  pass_at_k: Record<string, Record<string, { n: number; c: number; value: number }>>;
  pass_hat_k: Record<string, Record<string, { n: number; c: number; value: number }>>;
  failure_distribution: Record<string, Record<string, number>>;
  duration_ms: number;
  created_at: string;
};

export type EvalRun = {
  id: string;
  run_name: string;
  mode: string;
  model_name: string;
  prompt_version: string;
  ablation_flags: Record<string, unknown>;
  k_trials: number;
  summary: Record<string, unknown>;
  created_at: string;
};

export type EvalRunCreated = { run_ids: string[]; runs: EvalRun[]; summary: EvalSummary };

export type EvalStoredResult = {
  id: string;
  run_id: string;
  case_id: string;
  framework: string;
  trial_no: number;
  precision_score: number;
  recall_score: number;
  f1_score: number;
  false_positive_rate: number;
  build_passed: boolean;
  placeholder_ok: boolean;
  glossary_hit_rate: number;
  judge_score: number;
  passed: boolean;
  failure_category: string;
  tokens_used: number;
  cost_usd: number;
  duration_ms: number;
  trace_id: string;
};

// ----------------------------------------------------------------- memory (M3)
export type ProjectMemory = {
  id: string;
  project_id: string;
  memory_type: "convention" | "glossary" | "ignore_rule";
  mem_key: string;
  mem_value: Record<string, unknown>;
  source: string;
  version: number;
  is_active: boolean;
  updated_at: string | null;
};

export type EpisodicMemory = {
  id: string;
  framework: string;
  error_signature: string;
  code_pattern: string;
  root_cause: string;
  fix_strategy: string;
  hit_count: number;
  success_count: number;
  fail_count: number;
  is_active: boolean;
  updated_at: string | null;
};

// ----------------------------------------------------------------- projects
export const api = {
  listProjects: () => request<Project[]>("/projects"),
  createProject: (body: { name: string; repo_url: string; repo_provider?: string; framework?: string }) =>
    request<Project>("/projects", { method: "POST", body: JSON.stringify(body) }),
  deleteProject: (id: string) => request<void>(`/projects/${id}`, { method: "DELETE" }),

  listTasks: (projectId?: string) => request<Task[]>(`/tasks${projectId ? `?project_id=${projectId}` : ""}`),
  getTask: (id: string) => request<Task>(`/tasks/${id}`),
  createTask: (body: { project_id: string; target_langs: string[]; mode?: string }) =>
    request<Task>("/tasks", { method: "POST", body: JSON.stringify(body) }),
  retryTask: (id: string) => request<Task>(`/tasks/${id}/retry`, { method: "POST" }),

  getCheckpoint: (taskId: string) => request<Checkpoint | null>(`/tasks/${taskId}/checkpoints/latest`),
  getDiff: (checkpointId: string) => request<{ diff: string }>(`/checkpoints/${checkpointId}/diff`),
  resolveCheckpoint: (
    checkpointId: string,
    body: { decision: "approve" | "edit_and_approve" | "reject"; translations?: Record<string, string>; lang?: string; ignore_keys?: string[]; feedback?: string },
  ) => request<Task>(`/checkpoints/${checkpointId}/resolve`, { method: "POST", body: JSON.stringify(body) }),

  getTrace: (taskId: string) => request<Trace>(`/tasks/${taskId}/trace`),

  // memory
  listProjectMemories: (projectId: string, memoryType?: string) =>
    request<ProjectMemory[]>(`/projects/${projectId}/memories${memoryType ? `?memory_type=${memoryType}` : ""}`),
  createProjectMemory: (projectId: string, body: { memory_type: string; mem_key: string; mem_value: Record<string, unknown>; source?: string }) =>
    request<ProjectMemory>(`/projects/${projectId}/memories`, { method: "POST", body: JSON.stringify(body) }),
  updateMemory: (memoryId: string, body: { mem_value?: Record<string, unknown>; is_active?: boolean }) =>
    request<ProjectMemory>(`/memories/${memoryId}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteMemory: (memoryId: string) => request<void>(`/memories/${memoryId}`, { method: "DELETE" }),
  listEpisodicMemories: (params?: { framework?: string; q?: string; limit?: number }) => {
    const qs = new URLSearchParams();
    if (params?.framework) qs.set("framework", params.framework);
    if (params?.q) qs.set("q", params.q);
    if (params?.limit) qs.set("limit", String(params.limit));
    const suffix = qs.toString() ? "?" + qs.toString() : "";
    return request<EpisodicMemory[]>("/episodic-memories" + suffix);
  },
  createEpisodicMemory: (body: { framework: string; error_signature: string; code_pattern?: string; root_cause?: string; fix_strategy?: string }) =>
    request<EpisodicMemory>("/episodic-memories", { method: "POST", body: JSON.stringify(body) }),

  // evaluations (M4)
  runEvaluation: (body: { fixtures?: string[]; modes?: string[]; k_trials?: number; run_name?: string }) =>
    request<EvalRunCreated>("/evals/runs", { method: "POST", body: JSON.stringify(body) }),
  listEvalRuns: (params?: { limit?: number; mode?: string }) => {
    const qs = new URLSearchParams();
    if (params?.limit) qs.set("limit", String(params.limit));
    if (params?.mode) qs.set("mode", params.mode);
    const suffix = qs.toString() ? "?" + qs.toString() : "";
    return request<EvalRun[]>("/evals/runs" + suffix);
  },
  getEvalRun: (runId: string) =>
    request<{ run: EvalRun; results: EvalStoredResult[] }>("/evals/runs/" + runId),
};

// ----------------------------------------------------------------- SSE with Last-Event-ID
/**
 * Subscribes to a task's event stream. Uses the native EventSource, which re-sends
 * `Last-Event-ID` automatically on reconnect so the server can replay missed events.
 * Events are de-duplicated by id client-side as a second guard.
 */
export function useTaskStream(taskId: string | undefined, onEvent: (e: TaskEvent) => void) {
  const [connected, setConnected] = useState(false);
  const [lastId, setLastId] = useState(0);
  const seen = useRef<Set<number>>(new Set());
  const cb = useRef(onEvent);
  cb.current = onEvent;

  useEffect(() => {
    if (!taskId) return;
    seen.current = new Set();
    setLastId(0);
    const es = new EventSource(`${BASE}/tasks/${taskId}/stream`);
    es.onopen = () => setConnected(true);
    es.onerror = () => setConnected(false);
    const handler = (ev: MessageEvent) => {
      const id = Number((ev as MessageEvent & { lastEventId?: string }).lastEventId || 0);
      if (id && seen.current.has(id)) return;
      if (id) seen.current.add(id);
      setLastId(id || lastId);
      let payload: Record<string, unknown> = {};
      try {
        payload = JSON.parse(ev.data);
      } catch {
        payload = { raw: ev.data };
      }
      cb.current({ id, type: ev.type, payload });
    };
    // The server names each event; listen to the common ones explicitly.
    const types = [
      "stage_changed", "agent_thought", "tool_start", "tool_end", "batch_progress",
      "scan_completed", "classify_completed", "rewrite_completed", "translate_completed",
      "locale_completed", "validation_report", "approval_required", "human_edits_applied",
      "memory_loaded", "memory_learned", "memory_recalled", "plan_guard",
      "token_usage", "plan_ready", "task_finished", "task_failed",
    ];
    for (const t of types) es.addEventListener(t, handler as EventListener);
    return () => {
      es.close();
      setConnected(false);
    };
  }, [taskId]);

  return { connected, lastId };
}