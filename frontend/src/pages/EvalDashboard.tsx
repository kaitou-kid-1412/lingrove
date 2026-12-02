import { useEffect, useMemo, useState } from "react";
import { Button, Empty, Select, Table, Tag, message } from "antd";
import {
  ExperimentOutlined,
  ReloadOutlined,
  RocketOutlined,
  ThunderboltOutlined,
  TrophyOutlined,
} from "@ant-design/icons";
import {
  api,
  type EvalAggregate,
  type EvalRow,
  type EvalRun,
  type EvalStoredResult,
  type EvalSummary,
} from "../api/client";
import { MetricTip, PageHeader, StatCard, fmtNum, fmtTime } from "../components/ui";

const MODE_LABEL: Record<string, string> = {
  agent: "Agent 流水线",
  rule: "Rule-only 基线",
};

const FAILURE_LABEL: Record<string, string> = {
  SCAN_MISS: "漏扫",
  CLASSIFY_FP: "误判",
  REWRITE_SYNTAX: "改写语法",
  PLACEHOLDER_MISMATCH: "占位符",
  LOOP_ABORT: "循环中止",
  PASS: "通过",
};

type ModeView = {
  mode: string;
  model_name: string;
  aggregate: EvalAggregate;
  passAtK: Record<string, { n: number; c: number; value: number }>;
  failure: Record<string, number>;
  rows: EvalRow[];
};

type View = {
  runName: string;
  createdAt: string;
  kTrials: number;
  durationMs: number;
  modes: Record<string, ModeView>;
};

function modeViewFromSummary(summary: EvalModeSummaryLike): ModeView {
  return {
    mode: summary.mode,
    model_name: summary.model_name,
    aggregate: summary.aggregate,
    passAtK: summary.pass_at_k,
    failure: summary.failure_distribution,
    rows: summary.rows,
  };
}

type EvalModeSummaryLike = {
  mode: string;
  model_name: string;
  aggregate: EvalAggregate;
  pass_at_k: Record<string, { n: number; c: number; value: number }>;
  failure_distribution: Record<string, number>;
  rows: EvalRow[];
};

function viewFromSummary(summary: EvalSummary): View {
  const modes: Record<string, ModeView> = {};
  for (const record of summary.runs) {
    const detail = (record as unknown as { summary?: EvalModeSummaryLike }).summary;
    if (detail && detail.rows) {
      modes[record.mode] = modeViewFromSummary(detail);
    }
  }
  // The POST response carries the complete rows/aggregates; prefer those.
  for (const mode of Object.keys(summary.aggregates ?? {})) {
    const rows = summary.rows.filter((row) => row.mode === mode);
    modes[mode] = {
      mode,
      model_name: summary.runs.find((run) => run.mode === mode)?.model_name ?? "",
      aggregate: summary.aggregates[mode],
      passAtK: summary.pass_at_k[mode] ?? {},
      failure: summary.failure_distribution[mode] ?? {},
      rows,
    };
  }
  return {
    runName: summary.run_name,
    createdAt: summary.created_at,
    kTrials: summary.k_trials,
    durationMs: summary.duration_ms,
    modes,
  };
}

function storedToRow(run: EvalRun, row: EvalStoredResult): EvalRow {
  return {
    mode: run.mode,
    case_id: row.case_id,
    framework: row.framework,
    trial_no: row.trial_no,
    precision: row.precision_score,
    recall: row.recall_score,
    f1: row.f1_score,
    false_positive_rate: row.false_positive_rate,
    build_passed: row.build_passed,
    placeholder_ok: row.placeholder_ok,
    glossary_hit_rate: row.glossary_hit_rate,
    judge_score: row.judge_score,
    passed: row.passed,
    failure_category: row.failure_category,
    tokens_used: row.tokens_used,
    cost_usd: row.cost_usd,
    duration_ms: row.duration_ms,
    expected_total: 0,
    expected_hit: 0,
    rejected_total: 0,
    rejected_approved: 0,
    keys: 0,
    changed_files: 0,
    aborted: false,
    error: "",
  };
}

async function viewFromRuns(runs: EvalRun[]): Promise<View> {
  const modes: Record<string, ModeView> = {};
  let createdAt = "";
  for (const run of runs) {
    const summary = run.summary as unknown as EvalModeSummaryLike;
    const detail = await api.getEvalRun(run.id);
    const rows = detail.results.map((row) => storedToRow(run, row));
    modes[run.mode] = {
      mode: run.mode,
      model_name: run.model_name,
      aggregate: summary.aggregate,
      passAtK: summary.pass_at_k,
      failure: summary.failure_distribution,
      rows,
    };
    if (run.created_at > createdAt) createdAt = run.created_at;
  }
  const first = runs[0];
  return {
    runName: first?.run_name ?? "",
    createdAt,
    kTrials: first?.k_trials ?? 1,
    durationMs: Object.values(modes).reduce((sum, mode) => sum + (mode.aggregate.duration_ms ?? 0), 0),
    modes,
  };
}

const METRIC_DESC: Record<string, string> = {
  agent_f1:
    "Agent 流水线在全部测试集上的 F1 均值。F1 由精确率与召回率调和平均得到，越高说明「该翻的都翻了、不该翻的没误翻」。",
  rule_f1:
    "Rule-only 对照基线（扫描到中文就全部改写 + 机械 key + 词典翻译）的 F1 均值，用于量化 Agent 相比纯规则的收益。",
  build_pass_rate:
    "改写后的代码通过 AST/编译级语法校验的比例。失败通常来自改写了注释/日志等非文案位置，或破坏了语法结构。",
  pass_at_k:
    "能力上限：k 轮尝试中至少 1 轮完全通过的概率（k 即页面右上角选择的轮数）。当前按测试集平均。",
  cost_usd: "本轮评测的模型调用成本（按官方单价估算），仅 Agent 模式产生费用，Rule-only 为 0。",
  f1: "F1 = 2 × 精确率 × 召回率 / (精确率 + 召回率)，综合衡量识别与改写质量，越高越好。",
  precision:
    "精确率 = 被判定并改写的站点中，真正属于用户可见文案的比例。误改日志/注释/内部标识会拉低精确率。",
  recall:
    "召回率 = ground truth 中应国际化的站点，被成功识别并改写的比例。漏扫会拉低召回率。",
  false_positive_rate:
    "误改率 = 本不该国际化的站点（日志/注释/测试/SQL 等）被错误改写的比例，越低越好。",
  placeholder_rate:
    "占位符一致率 = 翻译前后 {{placeholder}} 保持完全一致的站点比例，防止翻译吞掉变量导致运行时错误。",
  glossary_hit_rate:
    "术语命中率 = 人工确认的术语表在译文中被正确使用的比例，衡量术语一致性。",
  pass_rate:
    "严格通过率 = 同时满足「构建通过 + 占位符一致 + 召回 100% + 零误改」的 trial 比例，是综合质量门槛。",
  tokens_used: "本轮评测消耗的模型输入 + 输出 Token 总量；Rule-only 基线为 0。",
  pass_at: "pass@k：k 轮尝试中至少一轮完全通过的概率，衡量模型能力上限。",
  pass_hat: "pass^k：k 轮尝试全部通过的概率，衡量输出稳定性。",
};

const METRIC_DEFS: Array<{ label: string; desc: string }> = [
  { label: "精确率 Precision", desc: METRIC_DESC.precision },
  { label: "召回率 Recall", desc: METRIC_DESC.recall },
  { label: "F1", desc: METRIC_DESC.f1 },
  { label: "误改率 FPR", desc: METRIC_DESC.false_positive_rate },
  { label: "构建通过率", desc: METRIC_DESC.build_pass_rate },
  { label: "占位符一致率", desc: METRIC_DESC.placeholder_rate },
  { label: "术语命中率", desc: METRIC_DESC.glossary_hit_rate },
  { label: "严格通过率", desc: METRIC_DESC.pass_rate },
  { label: "pass@k", desc: METRIC_DESC.pass_at },
  { label: "pass^k", desc: METRIC_DESC.pass_hat },
  { label: "Token 消耗", desc: METRIC_DESC.tokens_used },
  { label: "预估成本", desc: METRIC_DESC.cost_usd },
];

function pct(value: number, digits = 1): string {
  return (value * 100).toFixed(digits) + "%";
}

export default function EvalDashboard() {
  const [view, setView] = useState<View | null>(null);
  const [runs, setRuns] = useState<EvalRun[]>([]);
  const [trials, setTrials] = useState(1);
  const [running, setRunning] = useState(false);
  const [loading, setLoading] = useState(true);

  const refreshRuns = async () => setRuns(await api.listEvalRuns({ limit: 40 }));

  const loadLatest = async () => {
    setLoading(true);
    try {
      const list = await api.listEvalRuns({ limit: 40 });
      setRuns(list);
      if (!list.length) {
        setView(null);
        return;
      }
      const latestName = list[0].run_name;
      const group = list.filter((run) => run.run_name === latestName);
      setView(await viewFromRuns(group));
    } catch (e) {
      message.error(String(e));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadLatest();
  }, []);

  const runEvaluation = async () => {
    setRunning(true);
    try {
      const res = await api.runEvaluation({
        k_trials: trials,
        run_name: "ui-" + new Date().toISOString().slice(5, 19).replace(/[:T]/g, ""),
      });
      setView(viewFromSummary(res.summary));
      await refreshRuns();
      message.success("评测完成");
    } catch (e) {
      message.error(String(e));
    } finally {
      setRunning(false);
    }
  };

  const loadHistory = async (runName: string) => {
    const group = runs.filter((run) => run.run_name === runName);
    setLoading(true);
    try {
      setView(await viewFromRuns(group));
    } finally {
      setLoading(false);
    }
  };

  const agent = view?.modes.agent;
  const rule = view?.modes.rule;
  const agentPassAtK = useMemo(() => {
    if (!agent) return 0;
    const values = Object.values(agent.passAtK).map((item) => item.value);
    return values.length ? values.reduce((a, b) => a + b, 0) / values.length : 0;
  }, [agent]);

  const shareRows = (mode?: ModeView) => {
    if (!mode) return [];
    const out: EvalRow[] = [];
    for (const row of mode.rows) out.push(row);
    return out;
  };

  return (
    <div className="page">
      <PageHeader
        eyebrow="评测"
        title="评测看板"
        subtitle="Rule-only 基线 vs Agent 流水线：L1 分类 P/R/F1 · L2 构建/占位符/术语 · L3 pass@k；全部离线可复现"
        extra={
          <div className="head-actions">
            <Select
              size="large"
              value={trials}
              onChange={setTrials}
              style={{ width: 150 }}
              options={[
                { value: 1, label: "k = 1 轮" },
                { value: 2, label: "k = 2 轮" },
                { value: 3, label: "k = 3 轮" },
              ]}
            />
            <Button size="large" icon={<ReloadOutlined />} onClick={() => void loadLatest()} loading={loading}>
              刷新
            </Button>
            <Button type="primary" size="large" icon={<RocketOutlined />} loading={running} onClick={runEvaluation}>
              运行评测
            </Button>
          </div>
        }
      />

      {!view ? (
        <div className="empty-card">
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={
              <div>
                <b>还没有评测数据</b>
                <p className="muted">
                  点击「运行评测」，对三套 fixture 依次跑 Agent 与 Rule-only 两种模式（mock LLM，约 1–2 秒）。
                </p>
              </div>
            }
          >
            <Button type="primary" size="large" icon={<RocketOutlined />} loading={running} onClick={runEvaluation}>
              运行评测
            </Button>
          </Empty>
        </div>
      ) : (
        <>
          <div className="stat-grid five">
            <StatCard
              icon={<ThunderboltOutlined />}
              label={<MetricTip label="Agent F1" desc={METRIC_DESC.agent_f1} />}
              value={agent ? pct(agent.aggregate.f1) : "—"}
              hint={agent ? "P " + pct(agent.aggregate.precision) + " · R " + pct(agent.aggregate.recall) : ""}
              tone="violet"
            />
            <StatCard
              icon={<ExperimentOutlined />}
              label={<MetricTip label="Rule-only F1" desc={METRIC_DESC.rule_f1} />}
              value={rule ? pct(rule.aggregate.f1) : "—"}
              hint={rule ? "误改率 " + pct(rule.aggregate.false_positive_rate) : ""}
              tone="cyan"
            />
            <StatCard
              icon={<TrophyOutlined />}
              label={<MetricTip label="Agent 构建通过率" desc={METRIC_DESC.build_pass_rate} />}
              value={agent ? pct(agent.aggregate.build_pass_rate) : "—"}
              hint={agent ? "占位符 " + pct(agent.aggregate.placeholder_rate) : ""}
              tone="green"
            />
            <StatCard
              icon={<ThunderboltOutlined />}
              label={<MetricTip label="Agent pass@k" desc={METRIC_DESC.pass_at_k} />}
              value={pct(agentPassAtK)}
              hint={"k = " + view.kTrials + " · 按 fixture 平均"}
              tone="amber"
            />
            <StatCard
              icon={<ExperimentOutlined />}
              label={<MetricTip label="Agent 成本" desc={METRIC_DESC.cost_usd} />}
              value={"$" + (agent ? agent.aggregate.cost_usd.toFixed(4) : "0.0000")}
              hint={agent ? "Token 消耗 " + fmtNum(agent.aggregate.tokens_used) : ""}
              tone="slate"
            />
          </div>

          <div className="eval-meta-line">
            <span>
              最近一次：<b>{view.runName}</b>
            </span>
            <span>k = {view.kTrials}</span>
            <span>{fmtTime(view.createdAt)}</span>
            <span>总耗时 {view.durationMs} ms</span>
            <span>测试集 {Object.keys(agent?.passAtK ?? {}).length}</span>
          </div>

          <div className="eval-columns">
            {["agent", "rule"].map((modeKey) => {
              const mode = view.modes[modeKey];
              if (!mode) return null;
              return (
                <section key={modeKey} className="panel eval-card">
                  <div className="eval-card-head">
                    <div>
                      <b>{MODE_LABEL[mode.mode] ?? mode.mode}</b>
                      <span className="muted mono"> {mode.model_name}</span>
                    </div>
                    <Tag color={modeKey === "agent" ? "purple" : "default"}>
                      F1 {pct(mode.aggregate.f1)}
                    </Tag>
                  </div>
                  <Table<EvalRow>
                    className="eval-table"
                    size="small"
                    rowKey={(row) => row.case_id + "-" + row.trial_no}
                    dataSource={shareRows(mode)}
                    pagination={false}
                    columns={[
                      { title: "用例", dataIndex: "case_id", width: 150 },
                      {
                        title: <MetricTip label="F1" desc={METRIC_DESC.f1} />,
                        dataIndex: "f1",
                        width: 70,
                        align: "right",
                        render: (v: number) => pct(v),
                      },
                      {
                        title: <MetricTip label="精确率" desc={METRIC_DESC.precision} />,
                        dataIndex: "precision",
                        width: 82,
                        align: "right",
                        render: (v: number) => pct(v, 0),
                      },
                      {
                        title: <MetricTip label="召回率" desc={METRIC_DESC.recall} />,
                        dataIndex: "recall",
                        width: 82,
                        align: "right",
                        render: (v: number) => pct(v, 0),
                      },
                      {
                        title: <MetricTip label="构建" desc={METRIC_DESC.build_pass_rate} />,
                        dataIndex: "build_passed",
                        width: 62,
                        align: "center",
                        render: (v: boolean) => (v ? <Tag color="green">通过</Tag> : <Tag color="red">失败</Tag>),
                      },
                      {
                        title: <MetricTip label="归因" desc="失败归因：漏扫 / 误判 / 改写语法 / 占位符不一致 / 循环中止；PASS 表示完全通过。" />,
                        dataIndex: "failure_category",
                        width: 90,
                        render: (v: string) =>
                          !v ? <Tag color="green">PASS</Tag> : <Tag color="orange">{FAILURE_LABEL[v] ?? v}</Tag>,
                      },
                      {
                        title: <MetricTip label="Token" desc={METRIC_DESC.tokens_used} />,
                        dataIndex: "tokens_used",
                        width: 80,
                        align: "right",
                        render: (v: number) => fmtNum(v),
                      },
                    ]}
                  />
                </section>
              );
            })}
          </div>

          <section className="panel eval-bars">
            <div className="eval-card-head">
              <b>关键指标对比</b>
              <span className="muted">Agent vs Rule-only（越高越好；误改率越低越好）</span>
            </div>
            {(
              [
                ["F1", "f1", "higher", "f1"],
                ["精确率", "precision", "higher", "precision"],
                ["召回率", "recall", "higher", "recall"],
                ["构建通过率", "build_pass_rate", "higher", "build_pass_rate"],
                ["占位符一致率", "placeholder_rate", "higher", "placeholder_rate"],
                ["误改率", "false_positive_rate", "lower", "false_positive_rate"],
              ] as Array<[string, keyof EvalAggregate, "higher" | "lower", string]>
            ).map(([label, key, direction, descKey]) => {
              const agentValue = agent ? Number(agent.aggregate[key] ?? 0) : 0;
              const ruleValue = rule ? Number(rule.aggregate[key] ?? 0) : 0;
              return (
                <div key={label} className="bar-row">
                  <span className="bar-label"><MetricTip label={label} desc={METRIC_DESC[descKey]} /></span>
                  <div className="bar-track">
                    <i className={"bar-fill agent" + (direction === "lower" ? " reverse" : "")} style={{ width: pct(agentValue, 1) }} />
                  </div>
                  <span className="bar-value">{pct(agentValue)}</span>
                  <div className="bar-track">
                    <i className="bar-fill rule" style={{ width: pct(ruleValue, 1) }} />
                  </div>
                  <span className="bar-value">{pct(ruleValue)}</span>
                </div>
              );
            })}
            <div className="bar-legend">
              <span><i className="legend-dot agent" /> Agent</span>
              <span><i className="legend-dot rule" /> Rule-only</span>
            </div>
          </section>

          <section className="panel eval-card">
            <div className="eval-card-head">
              <b><MetricTip label="pass@k / pass^k 可靠性" desc={METRIC_DESC.pass_at} /></b>
              <span className="muted">k = {view.kTrials}；pass@k 衡量能力上限，pass^k 衡量连续稳定性</span>
            </div>
            <Table
              size="small"
              rowKey="case"
              pagination={false}
              dataSource={Object.keys({ ...(agent?.passAtK ?? {}), ...(rule?.passAtK ?? {}) }).map((caseId) => ({
                case: caseId,
                agent: agent?.passAtK[caseId],
                rule: rule?.passAtK[caseId],
              }))}
              columns={[
                { title: "测试集", dataIndex: "case", width: 220 },
                {
                  title: <MetricTip label="Agent 结果" desc={METRIC_DESC.pass_at} />,
                  dataIndex: "agent",
                  render: (v?: { n: number; c: number; value: number }) =>
                    v ? (
                      <span>
                        <Tag color={v.value >= 1 ? "green" : v.value > 0 ? "orange" : "red"}>{pct(v.value)}</Tag>
                        <span className="muted mono">n={v.n} c={v.c}</span>
                      </span>
                    ) : (
                      "—"
                    ),
                },
                {
                  title: <MetricTip label="Rule-only 结果" desc={METRIC_DESC.pass_at} />,
                  dataIndex: "rule",
                  render: (v?: { n: number; c: number; value: number }) =>
                    v ? (
                      <span>
                        <Tag color={v.value >= 1 ? "green" : v.value > 0 ? "orange" : "red"}>{pct(v.value)}</Tag>
                        <span className="muted mono">n={v.n} c={v.c}</span>
                      </span>
                    ) : (
                      "—"
                    ),
                },
              ]}
            />
          </section>

          <section className="panel eval-card">
            <div className="eval-card-head">
              <b>评测历史</b>
              <span className="muted">点击任意一次查看当时的完整结果</span>
            </div>
            <Table<EvalRun>
              size="small"
              rowKey="id"
              dataSource={runs}
              pagination={{ pageSize: 8, size: "small" }}
              onRow={(row) => ({ onClick: () => void loadHistory(row.run_name), style: { cursor: "pointer" } })}
              columns={[
                { title: "时间", dataIndex: "created_at", width: 130, render: (v: string) => fmtTime(v) },
                { title: "运行批次", dataIndex: "run_name", width: 200, render: (v: string) => <span className="mono">{v}</span> },
                {
                  title: "模式",
                  dataIndex: "mode",
                  width: 120,
                  render: (v: string) => <Tag color={v === "agent" ? "purple" : "default"}>{MODE_LABEL[v] ?? v}</Tag>,
                },
                { title: "模型", dataIndex: "model_name", width: 120, render: (v: string) => <span className="mono">{v || "—"}</span> },
                { title: "轮次", dataIndex: "k_trials", width: 50, align: "right" },
                {
                  title: <MetricTip label="F1" desc={METRIC_DESC.f1} />,
                  width: 80,
                  align: "right",
                  render: (_: unknown, row: EvalRun) => {
                    const summary = row.summary as unknown as { aggregate?: { f1?: number } };
                    const f1 = summary.aggregate?.f1;
                    return typeof f1 === "number" ? pct(f1) : "—";
                  },
                },
                {
                  title: "",
                  width: 90,
                  render: (_, row: EvalRun) => (row.run_name === view.runName ? <Tag color="blue">当前</Tag> : <span className="enter-link">查看</span>),
                },
              ]}
            />
          </section>

          <section className="panel eval-card metric-defs">
            <div className="eval-card-head">
              <b>指标口径说明</b>
              <span className="muted">悬停上方任意指标名可查看定义；所有指标均来自可复现的三套基准测试集</span>
            </div>
            <div className="metric-defs-body">
              {METRIC_DEFS.map((item) => (
                <div key={item.label} className="metric-def">
                  <dt>{item.label}</dt>
                  <dd>{item.desc}</dd>
                </div>
              ))}
            </div>
          </section>
        </>
      )}
    </div>
  );
}
