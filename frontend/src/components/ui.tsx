import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { Tooltip } from "antd";
import { ArrowLeftOutlined, InfoCircleOutlined } from "@ant-design/icons";

/* ------------------------------------------------------------------ page head */

export function PageHeader({
  eyebrow,
  title,
  subtitle,
  extra,
  backTo,
  backLabel = "返回",
}: {
  eyebrow?: string;
  title: ReactNode;
  subtitle?: ReactNode;
  extra?: ReactNode;
  backTo?: string;
  backLabel?: string;
}) {
  return (
    <header className="page-head">
      <div className="page-head-main">
        {backTo && (
          <Link to={backTo} className="back-link">
            <ArrowLeftOutlined /> {backLabel}
          </Link>
        )}
        {eyebrow && <div className="eyebrow">{eyebrow}</div>}
        <h1 className="page-title">{title}</h1>
        {subtitle && <p className="page-sub">{subtitle}</p>}
      </div>
      {extra && <div className="page-head-actions">{extra}</div>}
    </header>
  );
}

/* ------------------------------------------------------------------ stat card */

const TONE_ICON: Record<string, string> = {
  violet: "tone-violet",
  cyan: "tone-cyan",
  amber: "tone-amber",
  green: "tone-green",
  rose: "tone-rose",
  slate: "tone-slate",
};

export function StatCard({
  icon,
  label,
  value,
  hint,
  tone = "violet",
}: {
  icon: ReactNode;
  label: ReactNode;
  value: ReactNode;
  hint?: ReactNode;
  tone?: keyof typeof TONE_ICON;
}) {
  return (
    <div className="stat-card">
      <div className={`stat-icon ${TONE_ICON[tone] ?? TONE_ICON.violet}`}>{icon}</div>
      <div className="stat-body">
        <span className="stat-label">{label}</span>
        <b className="stat-value">{value}</b>
        {hint && <span className="stat-hint">{hint}</span>}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ status */

export const STATUS_META: Record<string, { label: string; tone: string }> = {
  PENDING: { label: "待开始", tone: "slate" },
  CLONING: { label: "拉取代码", tone: "violet" },
  PLANNING: { label: "探测规划", tone: "violet" },
  PROCESSING: { label: "执行中", tone: "violet" },
  VERIFYING: { label: "校验中", tone: "cyan" },
  WAITING_APPROVAL: { label: "待审批", tone: "amber" },
  PUSHING: { label: "推送中", tone: "cyan" },
  SUCCEEDED: { label: "已完成", tone: "green" },
  FAILED: { label: "失败", tone: "rose" },
  CANCELLED: { label: "已取消", tone: "slate" },
};

export function StatusPill({ status, dot = true }: { status: string; dot?: boolean }) {
  const meta = STATUS_META[status] ?? { label: status, tone: "slate" };
  return (
    <span className={`status-pill tone-${meta.tone}`}>
      {dot && <i className="status-dot" />}
      {meta.label}
    </span>
  );
}

/* ------------------------------------------------------------------ helpers */

export function fmtNum(n: number | null | undefined): string {
  return (n ?? 0).toLocaleString("en-US");
}

export function fmtTime(v: string | null | undefined): string {
  if (!v) return "—";
  const d = new Date(v);
  if (Number.isNaN(d.getTime())) return v;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function fmtDuration(start: string | null, end: string | null): string {
  if (!start) return "—";
  const s = new Date(start).getTime();
  const e = end ? new Date(end).getTime() : Date.now();
  if (Number.isNaN(s) || Number.isNaN(e)) return "—";
  const sec = Math.max(0, Math.round((e - s) / 1000));
  if (sec < 60) return `${sec}s`;
  const m = Math.floor(sec / 60);
  const r = sec % 60;
  return `${m}m ${r}s`;
}

/* ------------------------------------------------------------------ metric tip */

export function MetricTip({ label, desc }: { label: ReactNode; desc: string }) {
  return (
    <span className="metric-tip">
      {label}
      <Tooltip title={<span className="metric-tip-text">{desc}</span>} placement="top">
        <InfoCircleOutlined className="metric-tip-icon" />
      </Tooltip>
    </span>
  );
}

