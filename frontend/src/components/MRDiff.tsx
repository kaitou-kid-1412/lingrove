import { useMemo, useState } from "react";
import { Alert, Tag } from "antd";
import { FileTextOutlined, FolderOpenOutlined } from "@ant-design/icons";

type DiffLineKind = "add" | "del" | "ctx" | "hunk";

export type DiffLine = {
  kind: DiffLineKind;
  oldNo: number | null;
  newNo: number | null;
  text: string;
};

export type FileDiff = {
  path: string;
  oldPath: string;
  additions: number;
  deletions: number;
  lines: DiffLine[];
};

/** Parse a multi-file unified diff (the format returned by GET /checkpoints/{id}/diff). */
export function parseUnifiedDiff(diff: string): FileDiff[] {
  const files: FileDiff[] = [];
  let current: FileDiff | null = null;
  let oldNo = 0;
  let newNo = 0;
  let inHunk = false;
  const allLines = diff.split("\n");
  for (let lineIndex = 0; lineIndex < allLines.length; lineIndex += 1) {
    const raw = allLines[lineIndex];
    // Our backend emits headerless multi-file diffs: a "--- a/x" line immediately followed by
    // "+++ b/x" starts a new file (the GET /diff endpoint strips the "diff --git" preamble).
    if (raw.startsWith("--- ") && allLines[lineIndex + 1]?.startsWith("+++ ")) {
      const next = allLines[lineIndex + 1];
      const oldPath = raw.slice(4).replace(/^a\//, "");
      const newPath = next.slice(4).replace(/^b\//, "");
      current = {
        path: newPath !== "/dev/null" ? newPath : oldPath,
        oldPath,
        additions: 0,
        deletions: 0,
        lines: [],
      };
      files.push(current);
      inHunk = false;
      lineIndex += 1;
      continue;
    }
    if (raw.startsWith("diff --git ")) {
      const match = raw.match(/^diff --git a\/(.*?) b\/(.*)$/);
      current = {
        path: match?.[2] ?? raw.slice("diff --git ".length),
        oldPath: match?.[1] ?? "",
        additions: 0,
        deletions: 0,
        lines: [],
      };
      files.push(current);
      inHunk = false;
      continue;
    }
    if (!current) continue;
    if (raw.startsWith("+++ ")) {
      const path = raw.slice(4).replace(/^b\//, "");
      if (path !== "/dev/null") current.path = path;
      continue;
    }
    if (raw.startsWith("--- ")) {
      const path = raw.slice(4).replace(/^a\//, "");
      if (path !== "/dev/null") current.oldPath = path;
      continue;
    }
    if (raw.startsWith("@@")) {
      const match = raw.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
      oldNo = match ? Number(match[1]) : 0;
      newNo = match ? Number(match[2]) : 0;
      inHunk = true;
      current.lines.push({ kind: "hunk", oldNo: null, newNo: null, text: raw });
      continue;
    }
    if (!inHunk) continue; // index / mode metadata before the first hunk
    if (raw.startsWith("+")) {
      current.lines.push({ kind: "add", oldNo: null, newNo: newNo++, text: raw.slice(1) });
      current.additions += 1;
    } else if (raw.startsWith("-")) {
      current.lines.push({ kind: "del", oldNo: oldNo++, newNo: null, text: raw.slice(1) });
      current.deletions += 1;
    } else if (raw.startsWith(" ")) {
      current.lines.push({ kind: "ctx", oldNo: oldNo++, newNo: newNo++, text: raw.slice(1) });
    }
  }
  return files;
}

/**
 * GitLab-MR-style diff viewer: file tree on the left, unified diff of the selected file on the
 * right, with old/new line numbers and GitHub/GitLab-like add/delete colours.
 */
export default function MRDiff({ diff }: { diff: string }) {
  const files = useMemo(() => parseUnifiedDiff(diff), [diff]);
  const [active, setActive] = useState(0);
  if (!files.length) {
    return <Alert type="info" showIcon message="本次没有可展示的代码变更" />;
  }
  const index = Math.min(active, files.length - 1);
  const file = files[index];
  return (
    <div className="mr-diff">
      <aside className="mr-diff-files">
        <div className="mr-diff-files-head">
          <FolderOpenOutlined /> 变更文件 <b>{files.length}</b>
        </div>
        {files.map((item, i) => (
          <button
            key={item.path + ":" + i}
            type="button"
            className={"mr-diff-file" + (i === index ? " active" : "")}
            onClick={() => setActive(i)}
            title={item.path}
          >
            <FileTextOutlined className="mr-diff-file-icon" />
            <span className="mr-diff-path">{item.path}</span>
            <span className="mr-diff-counts">
              <i className="plus">+{item.additions}</i>
              <i className="minus">-{item.deletions}</i>
            </span>
          </button>
        ))}
      </aside>
      <section className="mr-diff-main">
        <header className="mr-diff-filehead">
          <span className="mono">{file.path}</span>
          <span className="mr-diff-filehead-tags">
            <Tag color="green">+{file.additions}</Tag>
            <Tag color="red">-{file.deletions}</Tag>
          </span>
        </header>
        <div className="mr-diff-body">
          {file.lines.map((line, lineIndex) => (
            <div key={lineIndex} className={"mr-diff-line " + line.kind}>
              <span className="mr-ln old">{line.oldNo ?? ""}</span>
              <span className="mr-ln new">{line.newNo ?? ""}</span>
              <span className="mr-sign">{line.kind === "add" ? "+" : line.kind === "del" ? "-" : " "}</span>
              <span className="mr-code">{line.text || " "}</span>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}
