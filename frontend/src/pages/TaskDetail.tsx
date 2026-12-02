import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { Button, Empty, Segmented, Spin, Tag, message } from "antd";
import {
  ApartmentOutlined,
  ApiOutlined,
  BranchesOutlined,
  CheckCircleFilled,
  CheckCircleOutlined,
  ClockCircleOutlined,
  CloseCircleOutlined,
  DollarOutlined,
  DownOutlined,
  ExperimentOutlined,
  FileTextOutlined,
  GlobalOutlined,
  InfoCircleOutlined,
  LoadingOutlined,
  RightOutlined,
  ThunderboltOutlined,
} from "@ant-design/icons";
import { api, useTaskStream, type Checkpoint, type Task, type TaskEvent, type Trace } from "../api/client";
import ApprovalPanel from "../components/ApprovalPanel";
import TraceWaterfall from "../components/TraceWaterfall";
import { PageHeader, StatCard, StatusPill, fmtDuration, fmtNum, fmtTime } from "../components/ui";

const STAGES = ["CLONE", "PLAN", "SCAN", "CLASSIFY", "REWRITE", "TRANSLATE", "LOCALE", "VERIFY", "APPROVAL", "PUSH"];
const STAGE_LABEL: Record<string, string> = {
  INIT: "初始化", CLONE: "拉取代码", PLAN: "探测规划", SCAN: "AST 扫描", CLASSIFY: "语义判定",
  REWRITE: "确定性改写", TRANSLATE: "术语感知翻译", LOCALE: "语言包写入", VERIFY: "校验", APPROVAL: "人工审批", PUSH: "提交推送", DONE: "完成",
};

const STAGE_STATUS: Record<string, string> = {
  INIT: "PENDING",
  CLONE: "CLONING",
  PLAN: "PLANNING",
  SCAN: "PROCESSING",
  CLASSIFY: "PROCESSING",
  REWRITE: "PROCESSING",
  TRANSLATE: "PROCESSING",
  LOCALE: "PROCESSING",
  VERIFY: "VERIFYING",
  APPROVAL: "WAITING_APPROVAL",
  PUSH: "PUSHING",
  DONE: "SUCCEEDED",
};

const EVENT_LABEL: Record<string, string> = {
  stage_changed: "阶段切换", plan_ready: "规划完成", scan_completed: "扫描完成",
  classify_completed: "判定完成", rewrite_completed: "改写完成", translate_completed: "翻译完成",
  locale_completed: "语言包写入", validation_report: "校验报告", approval_required: "等待审批",
  human_edits_applied: "应用人工修改", memory_loaded: "记忆加载", memory_learned: "记忆沉淀",
  memory_recalled: "记忆召回", plan_guard: "规划护栏", batch_progress: "批次进度", tool_start: "工具调用",
  tool_end: "工具返回", agent_thought: "Agent 思考", token_usage: "Token 统计",
  task_finished: "任务完成", task_failed: "任务失败",
};

function classifyEvent(type: string): "stage" | "thought" | "tool" | "error" | "info" {
  if (type === "stage_changed") return "stage";
  if (type === "agent_thought") return "thought";
  if (type.startsWith("tool_") || type === "batch_progress") return "tool";
  if (type === "task_failed") return "error";
  return "info";
}

const EVENT_ICON = {
  stage: <CheckCircleFilled />,
  thought: <ExperimentOutlined />,
  tool: <ApiOutlined />,
  error: <CloseCircleOutlined />,
  info: <InfoCircleOutlined />,
};

function fmtCounts(value: unknown): string {
  if (!value || typeof value !== "object") return "无";
  const parts = Object.entries(value as Record<string, unknown>).map(([k, v]) => `${k} ${v}`);
  return parts.length ? parts.join(" · ") : "无";
}

function summarize(e: TaskEvent): string {
  const p = e.payload;
  switch (e.type) {
    case "stage_changed":
      return `进入阶段：${STAGE_LABEL[String(p.stage)] ?? p.stage}`;
    case "plan_ready": {
      const includes = (p.include_paths as string[] | undefined) ?? [];
      const ignores = (p.ignore_paths as string[] | undefined) ?? [];
      return `计划完成：框架 ${p.framework ?? "未知"} · i18n ${p.i18n_library ?? "—"} · 扫描规则 ${includes.length} 条 · 忽略规则 ${ignores.length} 条`;
    }
    case "scan_completed":
      return `发现 ${p.candidates} 个候选（${p.files} 个文件）\n类型分布：${fmtCounts(p.by_kind)}`;
    case "classify_completed":
      return `批准 ${p.approved} 条 / 拒绝 ${p.rejected} 条\n拒绝原因：${fmtCounts(p.by_reason)}`;
    case "rewrite_completed":
      return `改写 ${p.files} 个文件，共 ${p.sites} 处`;
    case "translate_completed":
      return `翻译 ${p.keys} 个 key → ${(p.langs as string[]).join(", ")}`;
    case "locale_completed":
      return `写入语言包：${(p.files as string[]).join(", ")}（新增 ${p.added} 条）`;
    case "validation_report":
      return p.passed ? "校验通过：语法 / key 对齐 / 占位符一致 / 无残留" : `校验失败：${JSON.stringify(p)}`;
    case "approval_required":
      return `等待人工审批（${p.translations as number} 条翻译，${(p.files as string[]).length} 个文件变更）`;
    case "batch_progress":
      return `批次进度 ${p.done}/${p.total}`;
    case "tool_end":
      return `工具 ${p.tool} → ${String(p.observation ?? "").slice(0, 160)}`;
    case "agent_thought":
      return String(p.thought ?? "");
    case "task_failed":
      return `${p.code}: ${p.message}`;
    case "token_usage":
      return `输入 ${p.prompt} / 输出 ${p.completion} tokens · $${p.cost_usd}`;
    case "task_finished": {
      const files = (p.files as string[]) ?? [];
      const pushed = p.pushed ? " · 已推送远端" : "";
      return `任务完成：${files.length} 个文件变更${pushed}`;
    }
    default:
      return JSON.stringify(p).slice(0, 200);
  }
}

type EventGroup = { stage: string; startId: number; events: TaskEvent[] };

export default function TaskDetail() {
  const { id } = useParams<{ id: string }>();
  const nav = useNavigate();
  const [task, setTask] = useState<Task | null>(null);
  const [checkpoint, setCheckpoint] = useState<Checkpoint | null>(null);
  const [trace, setTrace] = useState<Trace | null>(null);
  const [events, setEvents] = useState<TaskEvent[]>([]);
  const [tab, setTab] = useState<"stream" | "trace">("stream");
  const [liveStage, setLiveStage] = useState("");
  const [collapsed, setCollapsed] = useState<Set<number>>(new Set());
  const streamRef = useRef<HTMLDivElement>(null);

  const refresh = useCallback(async () => {
    if (!id) return;
    const [t, cp] = await Promise.all([api.getTask(id), api.getCheckpoint(id)]);
    setTask(t);
    setCheckpoint(cp);
    if (["SUCCEEDED", "FAILED", "WAITING_APPROVAL"].includes(t.status)) {
      setTrace(await api.getTrace(id));
    }
  }, [id]);

  // Reset all per-task state when the route parameter changes (React Router reuses this
  // component when navigating from one task detail to another).
  useEffect(() => {
    setTask(null);
    setCheckpoint(null);
    setTrace(null);
    setEvents([]);
    setLiveStage("");
    setCollapsed(new Set());
    setTab("stream");
    void refresh().catch((e) => message.error(String(e)));
  }, [id, refresh]);

  const onEvent = useCallback(
    (e: TaskEvent) => {
      setEvents((prev) => [...prev.slice(-300), e]);
      if (e.type === "stage_changed" && typeof e.payload.stage === "string") {
        // Keep the stage timeline in lock-step with the live event stream; the persisted
        // task.current_stage is only refreshed at coarse boundaries.
        setLiveStage(e.payload.stage);
      } else if (e.type === "scan_completed" && task === null) {
        // no-op: the task is loaded by refresh on mount
      } else if (e.type === "scan_completed") {
        const candidates = Number(e.payload.candidates ?? 0);
        const files = Number(e.payload.files ?? 0);
        setTask((prev) => (prev ? { ...prev, total_candidates: candidates, total_files: files } : prev));
      } else if (e.type === "token_usage") {
        // token_usage carries cumulative totals; update locally instead of refetching (a refetch
        // per token event caused visible re-render jitter).
        const prompt = Number(e.payload.prompt ?? 0);
        const completion = Number(e.payload.completion ?? 0);
        const cached = Number(e.payload.cached ?? 0);
        const cost = Number(e.payload.cost_usd ?? 0);
        setTask((prev) =>
          prev
            ? {
                ...prev,
                total_prompt_tokens: prompt,
                total_completion_tokens: completion,
                total_cached_tokens: cached,
                estimated_cost_usd: cost,
              }
            : prev,
        );
      } else if (["task_finished", "task_failed", "approval_required"].includes(e.type)) {
        void refresh();
      }
    },
    [refresh, task],
  );
  const { connected } = useTaskStream(id, onEvent);

  useEffect(() => {
    const el = streamRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [events.length]);

  const pendingCheckpoint = checkpoint?.approval_status === "pending" ? checkpoint : null;

  const liveActiveStage = liveStage || task?.current_stage || "INIT";
  // APPROVAL is a status-level stage: the workflow may not emit a stage_changed for it, so force
  // it from the authoritative task status to keep the timeline and the approval panel in sync.
  const activeStage =
    task?.status === "WAITING_APPROVAL"
      ? "APPROVAL"
      : task?.status === "SUCCEEDED"
        ? "DONE"
        : liveActiveStage;

  const currentIdx = useMemo(() => {
    if (!task) return -1;
    if (task.status === "SUCCEEDED") return STAGES.length;
    const idx = STAGES.indexOf(activeStage);
    return idx >= 0 ? idx : 0;
  }, [task, activeStage]);

  const groups = useMemo<EventGroup[]>(() => {
    const result: EventGroup[] = [];
    let currentGroup: EventGroup | null = null;
    for (const event of events) {
      if (event.type === "stage_changed") {
        const stage = String(event.payload.stage ?? "INIT");
        currentGroup = { stage, startId: event.id, events: [] };
        result.push(currentGroup);
      } else {
        if (!currentGroup) {
          currentGroup = { stage: "INIT", startId: event.id, events: [] };
          result.push(currentGroup);
        }
        currentGroup.events.push(event);
      }
    }
    return result;
  }, [events]);

  if (!task) {
    return (
      <div className="page">
        <div className="loading-panel">
          <Spin size="large" />
          <span className="muted">加载任务…</span>
        </div>
      </div>
    );
  }

  const tokens = task.total_prompt_tokens + task.total_completion_tokens;
  const duration = fmtDuration(task.started_at, task.finished_at);
  const stageLabel = STAGE_LABEL[activeStage] ?? activeStage;
  // The persisted task.status only refreshes at coarse boundaries; derive the badge from the
  // live stage so "当前阶段" and the status pill can never disagree.
  const displayStatus =
    task.status === "SUCCEEDED" || task.status === "FAILED"
      ? task.status
      : STAGE_STATUS[activeStage] ?? task.status;

  const toggleGroup = (startId: number) => {
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(startId)) next.delete(startId);
      else next.add(startId);
      return next;
    });
  };

  return (
    <div className="page">
      <PageHeader
        backTo="/tasks"
        backLabel="改造任务"
        eyebrow="任务执行"
        title={
          <span className="task-title">
            任务
            <code className="id-chip mono">{task.id.slice(0, 12)}</code>
            <StatusPill status={displayStatus} />
          </span>
        }
        subtitle={
          <span className="meta-row">
            <span className="meta-chip">
              <BranchesOutlined /> {task.target_branch}
            </span>
            <span className="meta-chip">
              <GlobalOutlined /> {task.target_langs.join(" / ")}
            </span>
            <span className="meta-chip">
              <span className={`pulse-dot ${connected ? "on" : "off"}`} />
              {connected ? "实时连接已建立" : "实时连接重连中"}
            </span>
            <span className="meta-chip mono">链路 ID：{task.trace_id.slice(0, 10)}</span>
          </span>
        }
        extra={
          <Button size="large" onClick={() => nav("/tasks")}>
            返回列表
          </Button>
        }
      />

      <div className="stat-grid five">
        <StatCard icon={<FileTextOutlined />} label="扫描候选" value={fmtNum(task.total_candidates)} hint={`${task.total_files} 个文件变更`} tone="violet" />
        <StatCard icon={<ApartmentOutlined />} label="处理批次" value={fmtNum(task.total_batches)} hint={`当前阶段：${stageLabel}`} tone="cyan" />
        <StatCard icon={<ThunderboltOutlined />} label="Token 消耗" value={fmtNum(tokens)} hint={`输入 ${fmtNum(task.total_prompt_tokens)} · 输出 ${fmtNum(task.total_completion_tokens)}`} tone="amber" />
        <StatCard icon={<DollarOutlined />} label="预估成本" value={`$${task.estimated_cost_usd.toFixed(4)}`} hint={`缓存命中 ${fmtNum(task.total_cached_tokens)}`} tone="green" />
        <StatCard icon={<CheckCircleOutlined />} label="执行耗时" value={duration} hint={`开始于 ${fmtTime(task.started_at)}`} tone="slate" />
      </div>

      {task.status === "WAITING_APPROVAL" && pendingCheckpoint && (
        <div className="approval-wrap">
          <ApprovalPanel checkpoint={pendingCheckpoint} taskId={task.id} onResolved={refresh} />
        </div>
      )}

      {task.status === "FAILED" && (
        <div className="error-banner">
          <CloseCircleOutlined className="error-icon" />
          <div className="error-main">
            <b>{task.error_code} 任务失败</b>
            <p>{task.error_msg}</p>
          </div>
          <Button onClick={() => void api.retryTask(task.id).then((t) => nav(`/tasks/${t.id}`))}>重试任务</Button>
        </div>
      )}

      <div className="workbench">
        <section className="pane">
          <div className="pane-head">
            <span className="pane-title">
              <ApartmentOutlined /> 执行阶段
            </span>
            <span className="pane-meta mono">{Math.min(currentIdx, STAGES.length)}/{STAGES.length}</span>
          </div>
          <div className="pane-body">
            <div className="stage-list">
              {STAGES.map((s, i) => (
                <div key={s} className={`stage-item ${i < currentIdx ? "done" : i === currentIdx ? "active" : ""}`}>
                  <span className="stage-dot">
                    {i < currentIdx ? <CheckCircleFilled /> : i === currentIdx ? <LoadingOutlined /> : i + 1}
                  </span>
                  <span className="stage-name">{STAGE_LABEL[s]}</span>
                  {i === currentIdx && <span className="stage-now">当前</span>}
                </div>
              ))}
            </div>
          </div>
        </section>

        <section className="pane">
          <div className="pane-head">
            <span className="pane-title">
              <ThunderboltOutlined /> 实时执行
            </span>
            <Segmented
              size="small"
              value={tab}
              onChange={(v) => setTab(v as typeof tab)}
              options={[
                { label: "事件流", value: "stream" },
                { label: "执行耗时瀑布", value: "trace" },
              ]}
            />
          </div>
          <div className="pane-body stream-body" ref={streamRef}>
            {tab === "stream" ? (
              events.length === 0 ? (
                <Empty description="等待执行事件…" image={Empty.PRESENTED_IMAGE_SIMPLE} />
              ) : (
                <div className="event-groups">
                  {groups.map((group) => {
                    const groupIdx = STAGES.indexOf(group.stage);
                    const done = task.status === "SUCCEEDED" || (groupIdx >= 0 && groupIdx < currentIdx);
                    const active = groupIdx === currentIdx && task.status !== "SUCCEEDED";
                    const isCollapsed = collapsed.has(group.startId);
                    return (
                      <div key={group.startId} className={`event-group ${active ? "current" : ""} ${done ? "done" : ""}`}>
                        <button type="button" className="event-group-head" onClick={() => toggleGroup(group.startId)}>
                          <span className="event-group-icon">
                            {done ? <CheckCircleFilled /> : active ? <LoadingOutlined /> : <ClockCircleOutlined />}
                          </span>
                          <span className="event-group-title">{STAGE_LABEL[group.stage] ?? group.stage}</span>
                          {active && <Tag className="event-group-now">进行中</Tag>}
                          {done && <Tag className="event-group-done">已完成</Tag>}
                          <span className="event-group-count">{group.events.length} 条子事件</span>
                          <span className="event-group-caret">{isCollapsed ? <RightOutlined /> : <DownOutlined />}</span>
                        </button>
                        {!isCollapsed && (
                          <div className="event-group-body">
                            {group.events.length === 0 ? (
                              <div className="event-group-empty">该阶段暂无子事件</div>
                            ) : (
                              group.events.map((event) => {
                                const kind = classifyEvent(event.type);
                                return (
                                  <div key={event.id} className={`event-card ${kind} child`}>
                                    <span className="event-icon">{EVENT_ICON[kind]}</span>
                                    <div className="event-main">
                                      <div className="event-top">
                                        <span className="event-type">{EVENT_LABEL[event.type] ?? event.type}</span>
                                        <span className="event-id mono">#{event.id}</span>
                                      </div>
                                      <div className="event-body">{summarize(event)}</div>
                                    </div>
                                  </div>
                                );
                              })
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )
            ) : trace ? (
              <TraceWaterfall trace={trace} />
            ) : (
              <Empty description="任务结束后可查看执行耗时瀑布" image={Empty.PRESENTED_IMAGE_SIMPLE} />
            )}
          </div>
        </section>

        <section className="pane">
          <div className="pane-head">
            <span className="pane-title">
              <DollarOutlined /> Token 与成本
            </span>
            <Tag className="tag-live">{task.status === "SUCCEEDED" ? "已结算" : "实时累计"}</Tag>
          </div>
          <div className="pane-body">
            <div className="token-hero">
              <div className="token-main">
                <b>{fmtNum(tokens)}</b>
                <span>Token 消耗</span>
              </div>
              <div className="cost-main">
                <b>$${task.estimated_cost_usd.toFixed(4)}</b>
                <span>预估成本</span>
              </div>
            </div>
            <div className="token-split">
              <div className="token-split-bar">
                <span style={{ width: `${tokens ? (task.total_prompt_tokens / tokens) * 100 : 0}%` }} />
              </div>
              <div className="token-split-legend">
                <span><i className="legend-dot prompt" /> 输入 {fmtNum(task.total_prompt_tokens)}</span>
                <span><i className="legend-dot completion" /> 输出 {fmtNum(task.total_completion_tokens)}</span>
              </div>
            </div>
            <div className="kv-list">
              <div className="kv-row"><span>链路 ID</span><b className="mono">{task.trace_id.slice(0, 16)}</b></div>
              <div className="kv-row"><span>处理批次</span><b>{task.total_batches}</b></div>
              <div className="kv-row"><span>缓存命中</span><b>{fmtNum(task.total_cached_tokens)}</b></div>
              <div className="kv-row"><span>开始时间</span><b>{fmtTime(task.started_at)}</b></div>
              <div className="kv-row"><span>结束时间</span><b>{fmtTime(task.finished_at)}</b></div>
              <div className="kv-row"><span>执行耗时</span><b>{duration}</b></div>
            </div>
            {task.mr_url && (
              <a className="mr-link" href={task.mr_url} target="_blank" rel="noreferrer">
                查看合并请求 →
              </a>
            )}
          </div>
        </section>
      </div>
    </div>
  );
}
