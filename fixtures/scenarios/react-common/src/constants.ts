// 模块级常量：没有组件实例，必须通过 i18n 实例翻译
export const EMPTY_TEXT = "暂无数据";
export const STATUS_LABELS: Record<string, string> = {
  ok: "正常",
  bad: "异常",
};

export function statusText(status: string): string {
  return STATUS_LABELS[status] ?? "未知状态";
}
