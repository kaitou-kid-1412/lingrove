import { useMemo } from "react";
import { Empty } from "antd";
import type { Trace } from "../api/client";

const TYPE_COLOR: Record<string, string> = {
  stage: "#6366f1",
  llm: "#8b5cf6",
  tool: "#06b6d4",
  memory: "#f59e0b",
};

const TYPE_LABEL: Record<string, string> = {
  stage: "阶段",
  llm: "模型",
  tool: "工具",
  memory: "记忆",
};

const SPAN_LABEL: Record<string, string> = {
  "stage.clone": "拉取代码",
  "stage.plan": "探测规划",
  "stage.scan": "AST 扫描",
  "stage.classify": "语义判定",
  "stage.rewrite": "确定性改写",
  "stage.translate": "术语感知翻译",
  "stage.locale": "语言包写入",
  "stage.verify": "校验",
  "stage.approval": "人工审批",
  "stage.push": "提交推送",
  "llm.decide": "模型决策",
  "llm.classify": "模型分类",
  "llm.translate": "模型翻译",
  "git.push": "Git 推送",
};

const TOOL_LABEL: Record<string, string> = {
  list_files: "浏览目录",
  read_file: "读取文件",
  search_code: "搜索代码",
  load_skill: "加载框架技能",
  find_references: "查找引用",
  finish_plan: "完成规划",
};

function spanLabel(span: Trace["spans"][number]): string {
  const name = span.name;
  if (SPAN_LABEL[name]) return SPAN_LABEL[name];
  if (name.startsWith("stage.")) return "阶段 · " + name.slice("stage.".length);
  if (name.startsWith("llm.")) return "模型 · " + name.slice("llm.".length);
  if (name.startsWith("tool.")) {
    const tool = name.slice("tool.".length);
    return "工具 · " + (TOOL_LABEL[tool] ?? tool);
  }
  return name;
}

/** 执行耗时瀑布：每个 span 一行，宽度按耗时占比；全部文案为中文。 */
export default function TraceWaterfall({ trace }: { trace: Trace }) {
  const { maxLatency, byType } = useMemo(() => {
    const max = Math.max(1, ...trace.spans.map((s) => s.latency_ms));
    const bt: Record<string, number> = {};
    for (const s of trace.spans) bt[s.type] = (bt[s.type] ?? 0) + s.latency_ms;
    return { maxLatency: max, byType: bt };
  }, [trace]);

  if (!trace.spans.length) return <Empty description="暂无执行耗时数据" image={Empty.PRESENTED_IMAGE_SIMPLE} />;

  const totalTokens = trace.totals.prompt_tokens + trace.totals.completion_tokens;

  return (
    <div className="trace">
      <div className="trace-stats">
        <div className="trace-stat">
          <b>{trace.totals.latency_ms.toLocaleString()} 毫秒</b>
          <span>累计耗时</span>
        </div>
        <div className="trace-stat">
          <b>{trace.spans.length}</b>
          <span>调用次数</span>
        </div>
        <div className="trace-stat">
          <b>{totalTokens.toLocaleString()}</b>
          <span>Token 消耗</span>
        </div>
        <div className="trace-stat">
          <b>$${trace.totals.cost_usd.toFixed(4)}</b>
          <span>预估成本</span>
        </div>
      </div>

      <div className="trace-legend">
        {Object.entries(byType).map(([k, v]) => (
          <span key={k} className="trace-legend-item">
            <i style={{ background: TYPE_COLOR[k] ?? "#94a3b8" }} />
            {TYPE_LABEL[k] ?? k} · {v} 毫秒
          </span>
        ))}
      </div>

      <div className="trace-rows">
        {trace.spans.map((s) => (
          <div key={s.id} className="trace-row" title={`${spanLabel(s)} · 耗时 ${s.latency_ms} 毫秒`}>
            <span className="trace-name">
              <i className="trace-type-dot" style={{ background: TYPE_COLOR[s.type] ?? "#94a3b8" }} />
              {spanLabel(s)}
            </span>
            <div className="trace-bar">
              <div
                className="trace-bar-fill"
                style={{
                  width: `${Math.max(2, (s.latency_ms / maxLatency) * 100)}%`,
                  background:
                    s.status === "error"
                      ? "linear-gradient(90deg, #f87171, #ef4444)"
                      : `linear-gradient(90deg, ${TYPE_COLOR[s.type] ?? "#6366f1"}cc, ${TYPE_COLOR[s.type] ?? "#6366f1"})`,
                }}
              />
            </div>
            <span className="trace-ms mono">{s.latency_ms} 毫秒</span>
          </div>
        ))}
      </div>
    </div>
  );
}
