export type UserState = { name: string; role: "admin" | "guest" };

export const ROLE_LABELS: Record<UserState["role"], string> = {
  admin: "管理员",
  guest: "访客",
};

export function greeting(user: UserState): string {
  return `欢迎回来，${user.name}`;
}

// 负样本：路由 / 标识
export const DEFAULT_ROUTE = "/users";
