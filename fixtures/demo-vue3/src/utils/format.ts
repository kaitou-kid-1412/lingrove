/** Formatting helpers shared by the views (no user-facing copy here yet). */

export function clamp(n: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, n));
}

// 负样本：注释
export const DEBUG_PREFIX = "[demo]";
