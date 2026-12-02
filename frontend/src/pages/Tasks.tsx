import { useEffect, useMemo, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { Button, Empty, Form, Modal, Segmented, Select, Table, Tag, message } from "antd";
import {
  ArrowRightOutlined,
  BranchesOutlined,
  CheckCircleOutlined,
  ClockCircleOutlined,
  DeploymentUnitOutlined,
  PlayCircleOutlined,
  ReloadOutlined,
  ThunderboltOutlined,
  WarningOutlined,
} from "@ant-design/icons";
import { api, type Project, type Task } from "../api/client";
import { PageHeader, StatCard, StatusPill, fmtNum, fmtTime } from "../components/ui";

const ACTIVE = new Set(["PENDING", "CLONING", "PLANNING", "PROCESSING", "VERIFYING", "PUSHING"]);
type Filter = "all" | "active" | "waiting" | "success" | "failed";

export default function Tasks() {
  const [rows, setRows] = useState<Task[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);
  const [loading, setLoading] = useState(false);
  const [open, setOpen] = useState(false);
  const [filter, setFilter] = useState<Filter>("all");
  const [form] = Form.useForm();
  const nav = useNavigate();
  const loc = useLocation();
  const presetProject = (loc.state as { projectId?: string } | null)?.projectId;

  const load = async () => {
    setLoading(true);
    try {
      const [t, p] = await Promise.all([api.listTasks(), api.listProjects()]);
      setRows(t);
      setProjects(p);
    } catch (e) {
      message.error(String(e));
    } finally {
      setLoading(false);
    }
  };
  useEffect(() => {
    void load();
  }, []);

  useEffect(() => {
    if (presetProject) {
      form.setFieldsValue({ project_id: presetProject });
      setOpen(true);
    }
  }, [presetProject, form]);

  const submit = async () => {
    const v = await form.validateFields();
    try {
      const t = await api.createTask({ ...v, mode: "agent" });
      message.success("任务已创建，开始执行");
      setOpen(false);
      form.resetFields();
      nav(`/tasks/${t.id}`);
    } catch (e) {
      message.error(String(e));
    }
  };

  const projectName = useMemo(() => {
    const map = new Map<string, string>();
    for (const p of projects) map.set(p.id, p.name);
    return (id: string) => map.get(id) ?? id.slice(0, 8);
  }, [projects]);

  const counts = useMemo(() => {
    const total = rows.length;
    const active = rows.filter((r) => ACTIVE.has(r.status)).length;
    const waiting = rows.filter((r) => r.status === "WAITING_APPROVAL").length;
    const success = rows.filter((r) => r.status === "SUCCEEDED").length;
    const failed = rows.filter((r) => r.status === "FAILED").length;
    const tokens = rows.reduce((s, r) => s + r.total_prompt_tokens + r.total_completion_tokens, 0);
    return { total, active, waiting, success, failed, tokens };
  }, [rows]);

  const filtered = useMemo(() => {
    if (filter === "active") return rows.filter((r) => ACTIVE.has(r.status));
    if (filter === "waiting") return rows.filter((r) => r.status === "WAITING_APPROVAL");
    if (filter === "success") return rows.filter((r) => r.status === "SUCCEEDED");
    if (filter === "failed") return rows.filter((r) => r.status === "FAILED");
    return rows;
  }, [rows, filter]);

  return (
    <div className="page">
      <PageHeader
        eyebrow="执行流水线"
        title="改造任务"
        subtitle="扫描 → 语义判定 → 确定性改写 → 翻译 → 校验 → 人工审批 → 提交推送"
        extra={
          <div className="head-actions">
            <Button size="large" icon={<ReloadOutlined />} onClick={load} loading={loading}>
              刷新
            </Button>
            <Button type="primary" size="large" icon={<PlayCircleOutlined />} onClick={() => setOpen(true)}>
              新建任务
            </Button>
          </div>
        }
      />

      <div className="stat-grid">
        <StatCard icon={<DeploymentUnitOutlined />} label="任务总数" value={counts.total} hint={`累计 ${fmtNum(counts.tokens)} tokens`} tone="violet" />
        <StatCard icon={<ThunderboltOutlined />} label="执行中" value={counts.active} hint="Worker 正在处理" tone="cyan" />
        <StatCard icon={<ClockCircleOutlined />} label="待审批" value={counts.waiting} hint="等待人工确认后推送" tone="amber" />
        <StatCard
          icon={<CheckCircleOutlined />}
          label="已完成"
          value={counts.success}
          hint={counts.total ? `成功率 ${Math.round((counts.success / counts.total) * 100)}%` : "暂无数据"}
          tone="green"
        />
      </div>

      <div className="list-toolbar">
        <Segmented<Filter>
          value={filter}
          onChange={setFilter}
          options={[
            { label: `全部 ${counts.total}`, value: "all" },
            { label: `执行中 ${counts.active}`, value: "active" },
            { label: `待审批 ${counts.waiting}`, value: "waiting" },
            { label: `已完成 ${counts.success}`, value: "success" },
            { label: `失败 ${counts.failed}`, value: "failed" },
          ]}
        />
        <span className="toolbar-note">
          <WarningOutlined /> 失败任务可从列表重试，已完成的批次会复用
        </span>
      </div>

      <div className="panel table-panel">
        {filtered.length === 0 && !loading ? (
          <div className="empty-card inline">
            <Empty
              image={Empty.PRESENTED_IMAGE_SIMPLE}
              description={<span className="muted">当前筛选下没有任务</span>}
            >
              <Button type="primary" icon={<PlayCircleOutlined />} onClick={() => setOpen(true)}>
                新建任务
              </Button>
            </Empty>
          </div>
        ) : (
          <Table<Task>
            rowKey="id"
            loading={loading}
            dataSource={filtered}
            pagination={false}
            scroll={{ x: 1180 }}
            rowClassName="task-row"
            onRow={(r) => ({
              onClick: () => nav(`/tasks/${r.id}`),
              style: { cursor: "pointer" },
            })}
            columns={[
              {
                title: "任务",
                dataIndex: "id",
                width: 148,
                render: (v: string) => (
                  <div className="task-id-cell">
                    <span className="task-id mono">{v.slice(0, 10)}</span>
                    <span className="task-mode">agent</span>
                  </div>
                ),
              },
              {
                title: "所属项目",
                dataIndex: "project_id",
                width: 160,
                render: (v: string) => <span className="project-cell">{projectName(v)}</span>,
              },
              {
                title: "状态",
                dataIndex: "status",
                width: 150,
                render: (v: string, r) => (
                  <div className="status-cell">
                    <StatusPill status={v} />
                    {r.current_stage && r.current_stage !== "INIT" && (
                      <span className="stage-hint mono">{r.current_stage}</span>
                    )}
                  </div>
                ),
              },
              {
                title: "目标语言",
                dataIndex: "target_langs",
                width: 130,
                render: (v: string[]) => (
                  <div className="tag-row tight">
                    {(v ?? []).map((l) => (
                      <Tag key={l} className="tag-lang">
                        {l}
                      </Tag>
                    ))}
                  </div>
                ),
              },
              {
                title: "分支",
                dataIndex: "target_branch",
                width: 170,
                render: (v: string) => (
                  <span className="branch-cell mono" title={v}>
                    <BranchesOutlined /> {v}
                  </span>
                ),
              },
              {
                title: "候选",
                dataIndex: "total_candidates",
                width: 80,
                align: "right",
                render: (v: number) => <span className="num-cell">{fmtNum(v)}</span>,
              },
              {
                title: "Token 消耗",
                width: 112,
                align: "right",
                render: (_: unknown, r) => (
                  <span className="num-cell">{fmtNum(r.total_prompt_tokens + r.total_completion_tokens)}</span>
                ),
              },
              {
                title: "创建时间",
                dataIndex: "created_at",
                width: 130,
                render: (v: string) => <span className="muted">{fmtTime(v)}</span>,
              },
              {
                title: "",
                width: 96,
                align: "right",
                render: (_: unknown, r) =>
                  r.status === "FAILED" ? (
                    <Button
                      size="small"
                      icon={<ReloadOutlined />}
                      onClick={(e) => {
                        e.stopPropagation();
                        void api.retryTask(r.id).then(load);
                      }}
                    >
                      重试
                    </Button>
                  ) : (
                    <span className="enter-link">
                      详情 <ArrowRightOutlined />
                    </span>
                  ),
              },
            ]}
          />
        )}
      </div>

      <Modal
        title="新建改造任务"
        open={open}
        onOk={submit}
        onCancel={() => setOpen(false)}
        okText="创建并执行"
        cancelText="取消"
        width={560}
      >
        <Form form={form} layout="vertical" initialValues={{ target_langs: ["en-US"] }} preserve={false}>
          <Form.Item name="project_id" label="项目" rules={[{ required: true, message: "请选择项目" }]}>
            <Select
              size="large"
              placeholder="选择要改造的仓库"
              options={projects.map((p) => ({ value: p.id, label: `${p.name}  (${p.repo_url})` }))}
            />
          </Form.Item>
          <Form.Item name="target_langs" label="目标语言" rules={[{ required: true }]}>
            <Select
              size="large"
              mode="multiple"
              options={[{ value: "en-US" }, { value: "ja-JP" }, { value: "ko-KR" }, { value: "de-DE" }]}
            />
          </Form.Item>
        </Form>
        <div className="form-hint">
          创建后由后台 Worker 自动认领执行（CAS 抢占），执行到「推送前」会暂停等待人工审批。
        </div>
      </Modal>
    </div>
  );
}
