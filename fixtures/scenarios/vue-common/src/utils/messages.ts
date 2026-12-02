import { i18n } from "../i18n";

// 模块级工具函数：没有组件实例，必须使用 i18n.global.t
export const EMPTY_TEXT = "暂无数据";

export function formatDeleted(name: string): string {
  return `${name} 已删除`;
}

export function toastSaved(): string {
  return i18n.global.t("utils.saved");
}
