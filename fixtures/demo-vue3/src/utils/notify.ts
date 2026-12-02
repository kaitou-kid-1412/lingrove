// 负样本：注释
export const MAX_RETRY = 3;

/** User-facing toasts live in plain modules too: guards, interceptors, stores. */
export function toastSaved(name: string): string {
  return `${name} 保存成功`;
}

export function toastDeleted(): string {
  return "已删除，可在回收站恢复";
}

// 负样本：开发者日志
export function logRetry(attempt: number): void {
  console.info(`第 ${attempt} 次重试`);
}

// 负样本：内部错误码
export const ERRORS: Record<string, string> = {
  NETWORK: "网络异常",
};
