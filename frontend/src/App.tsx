import { useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";
import { Link, Route, Routes, useLocation } from "react-router-dom";
import {
  DatabaseOutlined,
  ExperimentOutlined,
  GlobalOutlined,
  ProjectOutlined,
  RightOutlined,
  ThunderboltOutlined,
} from "@ant-design/icons";
import EvalDashboard from "./pages/EvalDashboard";
import Memory from "./pages/Memory";
import Projects from "./pages/Projects";
import Tasks from "./pages/Tasks";
import TaskDetail from "./pages/TaskDetail";

type NavItem = {
  key: string;
  path: string;
  label: string;
  desc: string;
  icon: ReactNode;
  disabled?: boolean;
};

const NAV: NavItem[] = [
  { key: "projects", path: "/projects", label: "项目", desc: "仓库与框架", icon: <ProjectOutlined /> },
  { key: "tasks", path: "/tasks", label: "改造任务", desc: "执行与审批", icon: <ThunderboltOutlined /> },
  { key: "memory", path: "/memories", label: "记忆中心", desc: "术语 · 忽略 · 经验", icon: <DatabaseOutlined /> },
  { key: "evals", path: "/evals", label: "评测看板", desc: "指标与基线对比", icon: <ExperimentOutlined /> },
];

type Health = { ok: boolean; llm?: string };

function useHealth(): Health {
  const [health, setHealth] = useState<Health>({ ok: false });
  useEffect(() => {
    let alive = true;
    const check = () => {
      fetch("/health")
        .then((r) => r.json())
        .then((d: { status?: string; llm?: string }) => {
          if (alive) setHealth({ ok: d.status === "ok", llm: d.llm });
        })
        .catch(() => {
          if (alive) setHealth({ ok: false });
        });
    };
    check();
    const t = window.setInterval(check, 15000);
    return () => {
      alive = false;
      window.clearInterval(t);
    };
  }, []);
  return health;
}

export default function App() {
  const loc = useLocation();
  const health = useHealth();

  const section = loc.pathname.startsWith("/tasks")
    ? "tasks"
    : loc.pathname.startsWith("/memories")
      ? "memory"
      : loc.pathname.startsWith("/evals")
        ? "evals"
        : "projects";
  const crumbs = useMemo(() => {
    const base = ["工作台"];
    if (loc.pathname.startsWith("/projects")) return [...base, "项目"];
    if (loc.pathname.startsWith("/tasks/")) return [...base, "改造任务", "任务详情"];
    if (loc.pathname.startsWith("/tasks")) return [...base, "改造任务"];
    if (loc.pathname.startsWith("/memories")) return [...base, "记忆中心"];
    if (loc.pathname.startsWith("/evals")) return [...base, "评测看板"];
    return base;
  }, [loc.pathname]);

  useEffect(() => {
    const title = document.querySelector("title");
    if (title) document.title = `${crumbs[crumbs.length - 1]} · Lingrove`;
  }, [crumbs]);

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark">
            <GlobalOutlined />
          </div>
          <div className="brand-text">
            <b>Lingrove</b>
            <span>Agentic i18n</span>
          </div>
        </div>

        <div className="nav-section-label">工作台</div>
        <nav className="nav">
          {NAV.map((item) =>
            item.disabled ? (
              <div key={item.key} className="nav-item disabled" title="M4 里程碑规划中">
                <span className="nav-icon">{item.icon}</span>
                <span className="nav-text">
                  <b>{item.label}</b>
                  <small>{item.desc}</small>
                </span>
                <span className="nav-badge">soon</span>
              </div>
            ) : (
              <Link key={item.key} to={item.path} className={`nav-item ${section === item.key ? "active" : ""}`}>
                <span className="nav-icon">{item.icon}</span>
                <span className="nav-text">
                  <b>{item.label}</b>
                  <small>{item.desc}</small>
                </span>
              </Link>
            ),
          )}
        </nav>

        <div className="sidebar-spacer" />

        <div className="sidebar-status">
          <div className="sidebar-status-title">
            <span className={`pulse-dot ${health.ok ? "on" : "off"}`} />
            运行环境
          </div>
          <div className="sidebar-status-row">
            <span>API</span>
            <b>{health.ok ? "在线" : "离线"}</b>
          </div>
          <div className="sidebar-status-row">
            <span>LLM</span>
            <b className="mono">{health.llm ?? "—"}</b>
          </div>
          <div className="sidebar-status-row">
            <span>存储</span>
            <b>MySQL</b>
          </div>
        </div>
        <div className="sidebar-foot">M2 · 三框架确定性改造</div>
      </aside>

      <div className="main">
        <header className="topbar">
          <div className="crumbs">
            {crumbs.map((c, i) => (
              <span key={c} className="crumb-item">
                {i > 0 && <RightOutlined className="crumb-sep" />}
                <span className={i === crumbs.length - 1 ? "crumb current" : "crumb"}>{c}</span>
              </span>
            ))}
          </div>
          <div className="topbar-right">
            <span className="top-chip">
              <span className={`pulse-dot ${health.ok ? "on" : "off"}`} />
              {health.ok ? "服务正常" : "服务离线"}
            </span>
            <span className="top-chip mono">LOCAL</span>
          </div>
        </header>
        <main className="content">
          <Routes>
            <Route path="/" element={<Projects />} />
            <Route path="/projects" element={<Projects />} />
            <Route path="/tasks" element={<Tasks />} />
            <Route path="/tasks/:id" element={<TaskDetail />} />
            <Route path="/memories" element={<Memory />} />
            <Route path="/evals" element={<EvalDashboard />} />
          </Routes>
        </main>
      </div>
    </div>
  );
}
