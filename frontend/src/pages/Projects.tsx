import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Button, Empty, Form, Input, Modal, Popconfirm, Tag, message } from "antd";
import {
  ApartmentOutlined,
  ArrowRightOutlined,
  DeleteOutlined,
  FolderOpenOutlined,
  PlusOutlined,
  ProjectOutlined,
  RocketOutlined,
} from "@ant-design/icons";
import { api, type Project } from "../api/client";
import { PageHeader, StatCard, fmtTime } from "../components/ui";

const FRAME_LOOK: Record<string, { label: string; gradient: string; glyph: string }> = {
  react: { label: "React", gradient: "linear-gradient(135deg, #38bdf8 0%, #2563eb 100%)", glyph: "R" },
  vue: { label: "Vue 3", gradient: "linear-gradient(135deg, #34d399 0%, #0d9488 100%)", glyph: "V" },
  springboot: { label: "Spring Boot", gradient: "linear-gradient(135deg, #a3e635 0%, #15803d 100%)", glyph: "S" },
  auto: { label: "Auto", gradient: "linear-gradient(135deg, #a78bfa 0%, #6d28d9 100%)", glyph: "A" },
};

function frameOf(p: Project) {
  return FRAME_LOOK[p.framework] ?? FRAME_LOOK.auto;
}

export default function Projects() {
  const [rows, setRows] = useState<Project[]>([]);
  const [loading, setLoading] = useState(false);
  const [open, setOpen] = useState(false);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [form] = Form.useForm();
  const nav = useNavigate();

  const load = async () => {
    setLoading(true);
    try {
      setRows(await api.listProjects());
    } catch (e) {
      message.error(String(e));
    } finally {
      setLoading(false);
    }
  };
  useEffect(() => {
    void load();
  }, []);

  const submit = async () => {
    const v = await form.validateFields();
    try {
      const p = await api.createProject({ ...v, repo_provider: "local" });
      message.success("项目已创建");
      setOpen(false);
      form.resetFields();
      await load();
      nav("/tasks", { state: { projectId: p.id } });
    } catch (e) {
      message.error(String(e));
    }
  };

  const stats = useMemo(() => {
    const frameworks = new Set(rows.map((r) => r.framework).filter((f) => f && f !== "auto"));
    const local = rows.filter((r) => r.repo_provider === "local").length;
    const latest = rows
      .map((r) => r.created_at)
      .filter(Boolean)
      .sort()
      .pop();
    return { total: rows.length, frameworks: frameworks.size, local, latest };
  }, [rows]);

  return (
    <div className="page">
      <PageHeader
        eyebrow="工作空间"
        title="项目"
        subtitle="纳管需要国际化改造的仓库：三框架自动探测 · 本地路径优先 · 后续接入 GitLab / GitHub"
        extra={
          <Button type="primary" size="large" icon={<PlusOutlined />} onClick={() => setOpen(true)}>
            新建项目
          </Button>
        }
      />

      <div className="stat-grid">
        <StatCard icon={<ProjectOutlined />} label="已接入项目" value={stats.total} hint="本地纳管的仓库" tone="violet" />
        <StatCard icon={<ApartmentOutlined />} label="覆盖框架" value={stats.frameworks} hint="React · Vue · Spring" tone="cyan" />
        <StatCard icon={<RocketOutlined />} label="本地仓库" value={stats.local} hint="provider = local" tone="amber" />
        <StatCard icon={<FolderOpenOutlined />} label="最近接入" value={stats.latest ? fmtTime(stats.latest) : "—"} hint="按创建时间" tone="green" />
      </div>

      {loading && rows.length === 0 ? (
        <div className="project-grid">
          {[0, 1, 2].map((i) => (
            <div key={i} className="project-card skeleton-card">
              <div className="skeleton skeleton-tile" />
              <div className="skeleton skeleton-line w60" />
              <div className="skeleton skeleton-line w90" />
              <div className="skeleton skeleton-line w40" />
            </div>
          ))}
        </div>
      ) : rows.length === 0 ? (
        <div className="empty-card">
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={
              <div>
                <b>还没有接入任何项目</b>
                <p className="muted">点击「新建项目」，把本地仓库路径（如 fixtures/demo-react-ts）纳管进来。</p>
              </div>
            }
          >
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setOpen(true)}>
              新建项目
            </Button>
          </Empty>
        </div>
      ) : (
        <div className="project-grid">
          {rows.map((p) => {
            const frame = frameOf(p);
            return (
              <article
                key={p.id}
                className="project-card"
                role="button"
                tabIndex={0}
                onClick={() => nav("/tasks", { state: { projectId: p.id } })}
                onKeyDown={(e) => e.key === "Enter" && nav("/tasks", { state: { projectId: p.id } })}
              >
                <div className="project-card-top">
                  <div className="frame-tile" style={{ background: frame.gradient }}>
                    <span>{frame.glyph}</span>
                  </div>
                  <div className="project-name-wrap">
                    <h3 title={p.name}>{p.name}</h3>
                    <span className="project-id mono">{p.id.slice(0, 8)}</span>
                  </div>
                  <Popconfirm
                    title="删除该项目？"
                    description="会同时删除该项目下的任务、记忆与运行记录（不会改动仓库文件）。"
                    okText="删除"
                    cancelText="取消"
                    onConfirm={async (e) => {
                      e?.stopPropagation();
                      setDeletingId(p.id);
                      try {
                        await api.deleteProject(p.id);
                        message.success("项目已删除");
                        await load();
                      } catch (err) {
                        message.error(String(err));
                      } finally {
                        setDeletingId(null);
                      }
                    }}
                    onCancel={(e) => e?.stopPropagation()}
                  >
                    <Button
                      type="text"
                      danger
                      className="card-delete"
                      icon={<DeleteOutlined />}
                      loading={deletingId === p.id}
                      onClick={(e) => e.stopPropagation()}
                    />
                  </Popconfirm>
                </div>

                <div className="project-path mono" title={p.repo_url}>
                  <FolderOpenOutlined />
                  <span>{p.repo_url}</span>
                </div>

                <div className="tag-row">
                  <Tag className="tag-frame">{frame.label}</Tag>
                  <Tag>{p.repo_provider}</Tag>
                  <Tag>{p.default_branch}</Tag>
                </div>

                <div className="project-card-foot">
                  <span className="muted">创建于 {fmtTime(p.created_at)}</span>
                  <span className="enter-link">
                    进入任务 <ArrowRightOutlined />
                  </span>
                </div>
              </article>
            );
          })}
        </div>
      )}

      <Modal
        title="新建项目"
        open={open}
        onOk={submit}
        onCancel={() => setOpen(false)}
        okText="创建"
        cancelText="取消"
        width={560}
        destroyOnHidden
      >
        <Form form={form} layout="vertical" initialValues={{ framework: "auto" }} preserve={false}>
          <Form.Item name="name" label="项目名称" rules={[{ required: true, message: "请输入名称" }]}>
            <Input size="large" placeholder="demo-react-ts" />
          </Form.Item>
          <Form.Item
            name="repo_url"
            label="仓库本地路径"
            rules={[{ required: true, message: "请输入路径" }]}
            extra="填写本地绝对路径；远端 GitLab / GitHub 克隆在后续里程碑接入。"
          >
            <Input size="large" placeholder="/absolute/path/to/repo" />
          </Form.Item>
          <Form.Item name="framework" label="框架（auto 表示自动探测）">
            <Input size="large" />
          </Form.Item>
        </Form>
        <div className="form-hint">
          演示仓库：<code>fixtures/demo-react-ts</code> · <code>fixtures/demo-vue3</code> ·{" "}
          <code>fixtures/demo-springboot</code>
        </div>
      </Modal>
    </div>
  );
}
