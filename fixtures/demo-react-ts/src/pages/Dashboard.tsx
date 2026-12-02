import React from "react";

export default function Dashboard() {
  const user = { name: "张鑫", role: "admin" };
  return (
    <main>
      <h1>欢迎回来，{user.name}</h1>
      <p>今天是新的一天，加油！</p>
      <nav aria-label="主导航">
        <a href="/orders">订单管理</a>
        <a href="/users">用户管理</a>
        <a href="/settings" title="系统设置">设置</a>
      </nav>
    </main>
  );
}
