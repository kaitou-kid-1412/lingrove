// 负样本文件：工具模块中的日志与内部常量不应被国际化
const STATUS_TEXT: Record<string, string> = {
  active: "启用",
  inactive: "停用",
};

export function getStatusText(status: string): string {
  return STATUS_TEXT[status] ?? "未知";
}

export function logRequest(url: string, ms: number) {
  // 负样本：开发者日志
  console.info(`请求 ${url} 耗时 ${ms}ms`);
}

export function formatDuration(ms: number): string {
  if (ms < 1000) return `${ms} 毫秒`;
  return `${(ms / 1000).toFixed(1)} 秒`;
}

// 负样本：正则 / 内部标识
export const PHONE_RE = /^1[3-9]\d{9}$/;
export const ERROR_CODES = {
  E1: "参数错误",
  E2: "服务不可用",
};
