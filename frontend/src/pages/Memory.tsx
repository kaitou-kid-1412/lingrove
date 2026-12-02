import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import {
  Button,
  Empty,
  Form,
  Input,
  Modal,
  Popconfirm,
  Segmented,
  Select,
  Switch,
  Table,
  Tag,
  message,
} from "antd";
import {
  DatabaseOutlined,
  DeleteOutlined,
  ExperimentOutlined,
  PlusOutlined,
  SearchOutlined,
} from "@ant-design/icons";
import { api, type EpisodicMemory, type Project, type ProjectMemory } from "../api/client";
import { PageHeader, StatCard, fmtTime } from "../components/ui";

const TYPE_META: Record<string, { label: string; color: string }> = {
  convention: { label: "约定", color: "blue" },
  glossary: { label: "术语", color: "purple" },
  ignore_rule: { label: "忽略规则", color: "orange" },
};

function memTitle(row: ProjectMemory): string {
  const value = row.mem_value as Record<string, unknown>;
  if (row.memory_type === "convention") return String(value.text ?? row.mem_key);
  if (row.memory_type === "glossary") return String(value.term ?? row.mem_key);
  return String(value.text ?? value.pattern ?? row.mem_key);
}

function memDetail(row: ProjectMemory): string {
  const value = row.mem_value as Record<string, unknown>;
  if (row.memory_type === "glossary") {
    const translations = (value.translations ?? {}) as Record<string, string>;
    return Object.entries(translations)
      .map(([lang, text]) => lang + " → " + text)
      .join(" · ");
  }
  if (row.memory_type === "ignore_rule") {
    const file = String(value.file ?? value.pattern ?? "");
    return file ? "文件：" + file : "全局忽略";
  }
  return String(value.text ?? "");
}

export default function Memory() {
  const [projects, setProjects] = useState<Project[]>([]);
  const [params, setParams] = useSearchParams();
  const [projectId, setProjectId] = useState<string | undefined>(params.get("project") ?? undefined);
  const [rows, setRows] = useState<ProjectMemory[]>([]);
  const [episodic, setEpisodic] = useState<EpisodicMemory[]>([]);
  const [tab, setTab] = useState<"long" | "episodic">("long");
  const [loading, setLoading] = useState(false);
  const [open, setOpen] = useState(false);
  const [episodicOpen, setEpisodicOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [form] = Form.useForm();
  const [episodicForm] = Form.useForm();
  const memType = Form.useWatch("memory_type", form) as string | undefined;

  useEffect(() => {
    void api
      .listProjects()
      .then((list) => {
        setProjects(list);
        if (list.length) setProjectId((prev) => prev ?? list[0].id);
      })
      .catch((e) => message.error(String(e)));
  }, []);

  const loadMemories = async (id: string) => {
    setLoading(true);
    try {
      setRows(await api.listProjectMemories(id));
    } catch (e) {
      message.error(String(e));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (!projectId) return;
    void loadMemories(projectId);
    if (params.get("project") !== projectId) {
      const next = new URLSearchParams(params);
      next.set("project", projectId);
      setParams(next, { replace: true });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  useEffect(() => {
    if (tab !== "episodic") return;
    void api
      .listEpisodicMemories({ q: query || undefined, limit: 100 })
      .then(setEpisodic)
      .catch((e) => message.error(String(e)));
  }, [tab, query]);

  const stats = useMemo(() => {
    const byType = { convention: 0, glossary: 0, ignore_rule: 0 } as Record<string, number>;
    for (const row of rows) byType[row.memory_type] = (byType[row.memory_type] ?? 0) + 1;
    return { total: rows.length, byType, episodic: episodic.length };
  }, [rows, episodic]);

  const submitMemory = async () => {
    const values = await form.validateFields();
    if (!projectId) return;
    const type = values.memory_type as string;
    let memKey = String(values.mem_key ?? "").trim();
    let memValue: Record<string, unknown> = {};
    if (type === "convention") {
      memValue = { text: values.text };
      if (!memKey) memKey = "convention:" + Math.random().toString(36).slice(2, 8);
    } else if (type === "glossary") {
      memValue = { term: values.term, translations: { [values.lang || "en-US"]: values.target } };
      if (!memKey) memKey = "glossary:" + values.term;
    } else {
      memValue = { file: values.file || "", text: values.text, reason: values.reason || "" };
      if (!memKey) memKey = "ignore:" + (values.file || "any") + ":" + values.text;
    }
    try {
      await api.createProjectMemory(projectId, { memory_type: type, mem_key: memKey, mem_value: memValue });
      message.success("记忆已保存");
      setOpen(false);
      form.resetFields();
      await loadMemories(projectId);
    } catch (e) {
      message.error(String(e));
    }
  };

  const submitEpisodic = async () => {
    const values = await episodicForm.validateFields();
    try {
      await api.createEpisodicMemory(values);
      message.success("经验已记录");
      setEpisodicOpen(false);
      episodicForm.resetFields();
      setEpisodic(await api.listEpisodicMemories({ limit: 100 }));
    } catch (e) {
      message.error(String(e));
    }
  };

  const columns = [
    {
      title: "类型",
      dataIndex: "memory_type",
      width: 100,
      render: (v: string) => {
        const meta = TYPE_META[v] ?? { label: v, color: "default" };
        return <Tag color={meta.color}>{meta.label}</Tag>;
      },
    },
    {
      title: "内容",
      width: 320,
      render: (_: unknown, row: ProjectMemory) => (
        <div className="memory-content">
          <b>{memTitle(row)}</b>
          <span className="muted">{memDetail(row)}</span>
        </div>
      ),
    },
    { title: "Key", dataIndex: "mem_key", width: 220, ellipsis: true, render: (v: string) => <span className="mono">{v}</span> },
    {
      title: "来源",
      dataIndex: "source",
      width: 120,
      render: (v: string) => (
        <Tag color={v === "human_verified" ? "green" : "default"}>
          {v === "human_verified" ? "人工确认" : "自动推断"}
        </Tag>
      ),
    },
    { title: "版本", dataIndex: "version", width: 70, align: "right" as const },
    {
      title: "启用",
      dataIndex: "is_active",
      width: 80,
      render: (v: boolean, row: ProjectMemory) => (
        <Switch
          size="small"
          checked={v}
          onChange={(checked) =>
            void api
              .updateMemory(row.id, { is_active: checked })
              .then(() => {
                if (projectId) void loadMemories(projectId);
              })
              .catch((e) => message.error(String(e)))
          }
        />
      ),
    },
    {
      title: "更新时间",
      dataIndex: "updated_at",
      width: 130,
      render: (v: string) => <span className="muted">{fmtTime(v)}</span>,
    },
    {
      title: "",
      width: 60,
      render: (_: unknown, row: ProjectMemory) => (
        <Popconfirm
          title="删除这条记忆？"
          onConfirm={() =>
            void api
              .deleteMemory(row.id)
              .then(() => {
                if (projectId) void loadMemories(projectId);
              })
              .catch((e) => message.error(String(e)))
          }
        >
          <Button type="text" danger icon={<DeleteOutlined />} />
        </Popconfirm>
      ),
    },
  ];

  return (
    <div className="page">
      <PageHeader
        eyebrow="记忆"
        title="记忆中心"
        subtitle="长期记忆（约定 / 术语 / 忽略规则）由人工审批反哺；情景记忆沉淀「错误签名 → 修复策略」"
        extra={
          <div className="head-actions">
            <Select
              style={{ minWidth: 240 }}
              size="large"
              value={projectId}
              placeholder="选择项目"
              onChange={setProjectId}
              options={projects.map((p) => ({ value: p.id, label: p.name }))}
            />
            <Button
              type="primary"
              size="large"
              icon={<PlusOutlined />}
              onClick={() => {
                form.setFieldsValue({ memory_type: "glossary", lang: "en-US" });
                setOpen(true);
              }}
            >
              新增记忆
            </Button>
          </div>
        }
      />

      <div className="stat-grid">
        <StatCard icon={<DatabaseOutlined />} label="长期记忆" value={stats.total} hint="当前项目" tone="violet" />
        <StatCard icon={<ExperimentOutlined />} label="术语表" value={stats.byType.glossary ?? 0} hint="人工确认优先" tone="cyan" />
        <StatCard icon={<DatabaseOutlined />} label="忽略规则" value={stats.byType.ignore_rule ?? 0} hint="命中即跳过模型" tone="amber" />
        <StatCard icon={<ExperimentOutlined />} label="情景记忆" value={stats.episodic} hint="已验证的失败修复经验" tone="green" />
      </div>

      <div className="list-toolbar">
        <Segmented
          value={tab}
          onChange={(v) => setTab(v as typeof tab)}
          options={[
            { label: "长期记忆", value: "long" },
            { label: "情景记忆", value: "episodic" },
          ]}
        />
        {tab === "episodic" ? (
          <div className="toolbar-search">
            <Input
              allowClear
              prefix={<SearchOutlined />}
              placeholder="搜索错误签名 / 修复策略"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            <Button icon={<PlusOutlined />} onClick={() => setEpisodicOpen(true)}>
              记录经验
            </Button>
          </div>
        ) : (
          <span className="toolbar-note">审批台里「改译文 / 标记忽略」会自动写入这里，下一次任务生效</span>
        )}
      </div>

      {tab === "long" ? (
        <div className="panel table-panel">
          {rows.length === 0 && !loading ? (
            <div className="empty-card inline">
              <Empty description={<span className="muted">当前项目还没有记忆</span>}>
                <Button type="primary" icon={<PlusOutlined />} onClick={() => setOpen(true)}>
                  新增记忆
                </Button>
              </Empty>
            </div>
          ) : (
            <Table<ProjectMemory>
              rowKey="id"
              loading={loading}
              dataSource={rows}
              pagination={false}
              scroll={{ x: 1180 }}
              columns={columns}
            />
          )}
        </div>
      ) : (
        <div className="panel table-panel">
          {episodic.length === 0 ? (
            <div className="empty-card inline">
              <Empty description={<span className="muted">还没有情景记忆：校验失败时召回，修复验证通过后沉淀</span>} />
            </div>
          ) : (
            <Table<EpisodicMemory>
              rowKey="id"
              dataSource={episodic}
              pagination={{ pageSize: 12 }}
              columns={[
                { title: "框架", dataIndex: "framework", width: 110, render: (v: string) => <Tag color="blue">{v}</Tag> },
                {
                  title: "错误签名",
                  dataIndex: "error_signature",
                  width: 260,
                  render: (v: string) => <span className="mono">{v}</span>,
                },
                { title: "根因", dataIndex: "root_cause", ellipsis: true },
                { title: "修复策略", dataIndex: "fix_strategy", ellipsis: true },
                { title: "命中", dataIndex: "hit_count", width: 70, align: "right" as const },
                { title: "成功", dataIndex: "success_count", width: 70, align: "right" as const },
                {
                  title: "更新时间",
                  dataIndex: "updated_at",
                  width: 130,
                  render: (v: string) => <span className="muted">{fmtTime(v)}</span>,
                },
              ]}
            />
          )}
        </div>
      )}

      <Modal
        title="新增项目记忆"
        open={open}
        onOk={submitMemory}
        onCancel={() => setOpen(false)}
        okText="保存"
        cancelText="取消"
        width={600}
      >
        <Form form={form} layout="vertical" preserve={false}>
          <Form.Item name="memory_type" label="记忆类型" rules={[{ required: true }]}>
            <Select
              options={[
                { value: "convention", label: "约定（命名 / 风格 / 框架规范）" },
                { value: "glossary", label: "术语（人工确认的翻译）" },
                { value: "ignore_rule", label: "忽略规则（不需要国际化）" },
              ]}
            />
          </Form.Item>
          {memType === "convention" && (
            <Form.Item name="text" label="约定内容" rules={[{ required: true }]}>
              <Input.TextArea rows={2} placeholder="例如：i18n key 使用 dot.case，按 module.page.action 命名" />
            </Form.Item>
          )}
          {memType === "glossary" && (
            <>
              <Form.Item name="term" label="源术语" rules={[{ required: true }]}>
                <Input placeholder="例如：工单" />
              </Form.Item>
              <div className="form-row">
                <Form.Item name="lang" label="目标语言" initialValue="en-US" style={{ width: 160 }}>
                  <Select options={[{ value: "en-US" }, { value: "ja-JP" }, { value: "ko-KR" }, { value: "de-DE" }]} />
                </Form.Item>
                <Form.Item name="target" label="人工确认译文" rules={[{ required: true }]} style={{ flex: 1 }}>
                  <Input placeholder="例如：Work Order" />
                </Form.Item>
              </div>
            </>
          )}
          {memType === "ignore_rule" && (
            <>
              <Form.Item name="file" label="文件（可空，支持 glob，如 src/mocks/**）">
                <Input placeholder="src/components/LoginForm.tsx" />
              </Form.Item>
              <Form.Item name="text" label="不需要国际化的文案" rules={[{ required: true }]}>
                <Input placeholder="例如：忘记密码？" />
              </Form.Item>
              <Form.Item name="reason" label="原因（可选）">
                <Input placeholder="reviewer marked it as not user-facing" />
              </Form.Item>
            </>
          )}
          <Form.Item name="mem_key" label="记忆 Key（可空，自动生成）">
            <Input placeholder="留空自动生成" />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title="记录一条已验证的修复经验"
        open={episodicOpen}
        onOk={submitEpisodic}
        onCancel={() => setEpisodicOpen(false)}
        okText="记录"
        cancelText="取消"
        width={600}
      >
        <Form form={episodicForm} layout="vertical" preserve={false} initialValues={{ framework: "react" }}>
          <Form.Item name="framework" label="框架" rules={[{ required: true }]}>
            <Select options={[{ value: "react" }, { value: "vue" }, { value: "springboot" }]} />
          </Form.Item>
          <Form.Item name="error_signature" label="错误签名" rules={[{ required: true }]}>
            <Input placeholder="TS2304: Cannot find name 't'" />
          </Form.Item>
          <Form.Item name="root_cause" label="根因">
            <Input.TextArea rows={2} />
          </Form.Item>
          <Form.Item name="fix_strategy" label="修复策略" rules={[{ required: true }]}>
            <Input.TextArea rows={2} />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  );
}
