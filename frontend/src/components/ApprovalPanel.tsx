import { useEffect, useMemo, useState } from "react";
import { Alert, Button, Input, Space, Table, Tabs, Tag, Tooltip, message } from "antd";
import { CheckOutlined, CloseOutlined, DiffOutlined, EditOutlined, SafetyCertificateOutlined } from "@ant-design/icons";
import { api, type Checkpoint } from "../api/client";
import MRDiff from "./MRDiff";

type Row = { key: string; source: string } & Record<string, string>;

const RISK_LABEL: Record<string, string> = {
  REMOTE_MUTATION: "远端写入",
  REMOTE: "远端变更",
  LOCAL: "本地变更",
  LOW: "低风险",
  MEDIUM: "中风险",
  HIGH: "高风险",
  READONLY: "只读",
};

/**
 * Human-in-the-loop approval panel. Shown when the task reaches WAITING_APPROVAL.
 * Reviewer can: edit translations inline, mark keys as "do not internationalise"
 * (restores the original source text), approve, or reject with feedback.
 */
export default function ApprovalPanel({ checkpoint, taskId, onResolved }: { checkpoint: Checkpoint; taskId: string; onResolved: () => void }) {
  const [diff, setDiff] = useState("");
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [ignored, setIgnored] = useState<Set<string>>(new Set());
  const [feedback, setFeedback] = useState("");
  const [busy, setBusy] = useState(false);
  const langs = useMemo(() => {
    const s = new Set<string>();
    for (const t of checkpoint.translations) for (const k of Object.keys(t)) if (k !== "key" && k !== "source") s.add(k);
    return [...s];
  }, [checkpoint.translations]);

  useEffect(() => {
    api.getDiff(checkpoint.id).then((r) => setDiff(r.diff)).catch((e) => message.error(String(e)));
  }, [checkpoint.id]);

  const rows: Row[] = useMemo(
    () =>
      checkpoint.translations.map((t) => ({
        ...t,
        key: String(t.key),
        source: String(t.source ?? ""),
      })),
    [checkpoint.translations],
  );

  const resolve = async (decision: "approve" | "edit_and_approve" | "reject") => {
    setBusy(true);
    try {
      const isEdit = decision === "edit_and_approve" || Object.keys(edits).length > 0 || ignored.size > 0;
      await api.resolveCheckpoint(checkpoint.id, {
        decision: decision === "reject" ? "reject" : isEdit ? "edit_and_approve" : "approve",
        translations: edits,
        lang: langs[0] ?? "",
        ignore_keys: [...ignored],
        feedback,
      });
      message.success(decision === "reject" ? "已拒绝" : "已批准，正在推送");
      onResolved();
    } catch (e) {
      message.error(String(e));
    } finally {
      setBusy(false);
    }
  };

  const report = checkpoint.validation_report as { passed?: boolean; files_checked?: number; keys_checked?: number };
  const files = (checkpoint.pending_action?.files as string[]) ?? [];

  return (
    <section className="approval-panel">
      <div className="approval-head">
        <div className="approval-head-main">
          <span className="approval-icon">
            <SafetyCertificateOutlined />
          </span>
          <div>
            <div className="approval-title">
              等待人工审批
              <Tag className="tag-waiting">推送前检查点</Tag>
            </div>
            <div className="approval-sub">检查 Diff 与译文后批准；标记忽略会还原源码文案，不写入语言包。</div>
          </div>
        </div>
        <Space size={10}>
          <Tooltip title="拒绝并附带反馈，任务将标记为失败">
            <Button danger size="large" icon={<CloseOutlined />} loading={busy} onClick={() => resolve("reject")}>
              拒绝
            </Button>
          </Tooltip>
          <Button type="primary" size="large" icon={<CheckOutlined />} loading={busy} onClick={() => resolve("approve")}>
            批准并推送
          </Button>
        </Space>
      </div>

      <div className="approval-chips">
        <span className={`check-badge ${report?.passed ? "ok" : "bad"}`}>
          {report?.passed ? "校验通过" : "校验未通过"}
        </span>
        <span className="chip">{files.length} 个文件变更</span>
        <span className="chip">{rows.length} 条翻译</span>
        <span className="chip">{RISK_LABEL[checkpoint.risk_level] ?? checkpoint.risk_level}</span>
        <span className="chip ghost">人工确认后才会推送远端</span>
      </div>

      <Tabs
        className="approval-tabs"
        items={[
          {
            key: "diff",
            label: (
              <span>
                <DiffOutlined /> 代码变更
              </span>
            ),
            children: diff ? <MRDiff diff={diff} /> : <Alert type="info" showIcon message="正在加载代码 Diff…" />,
          },
          {
            key: "translations",
            label: (
              <span>
                <EditOutlined /> 翻译对照（{rows.length}）
              </span>
            ),
            children: (
              <Table<Row>
                className="approval-table"
                size="small"
                rowKey="key"
                dataSource={rows}
                pagination={{ pageSize: 10, size: "small", showSizeChanger: false }}
                scroll={{ y: 380 }}
                columns={[
                  { title: "键名", dataIndex: "key", width: 230, ellipsis: true, render: (v: string) => <span className="mono">{v}</span> },
                  { title: "源文案", dataIndex: "source", width: 190 },
                  ...langs.map((lang) => ({
                    title: lang,
                    dataIndex: lang,
                    render: (v: string, r: Row) => (
                      <Input
                        size="small"
                        defaultValue={edits[r.key] ?? v}
                        onBlur={(e) => {
                          const nv = e.target.value;
                          if (nv !== v) setEdits((p) => ({ ...p, [r.key]: nv }));
                        }}
                      />
                    ),
                  })),
                  {
                    title: "忽略",
                    width: 64,
                    align: "center" as const,
                    render: (_: unknown, r: Row) => (
                      <input
                        className="ignore-check"
                        type="checkbox"
                        checked={ignored.has(r.key)}
                        onChange={(e) =>
                          setIgnored((p) => {
                            const n = new Set(p);
                            if (e.target.checked) n.add(r.key);
                            else n.delete(r.key);
                            return n;
                          })
                        }
                      />
                    ),
                  },
                ]}
              />
            ),
          },
        ]}
      />

      <div className="approval-foot">
        <Input.TextArea
          rows={2}
          placeholder="审批意见（可选）——反馈会记录到检查点并沉淀为记忆"
          value={feedback}
          onChange={(e) => setFeedback(e.target.value)}
          style={{ flex: 1 }}
        />
        <Button size="large" loading={busy} onClick={() => resolve("edit_and_approve")} disabled={!Object.keys(edits).length && !ignored.size}>
          应用修改并批准
        </Button>
      </div>
    </section>
  );
}
