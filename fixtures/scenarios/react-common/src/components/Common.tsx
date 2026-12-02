import React from "react";

type Props = { count: number; user: { name: string }; loading: boolean; kind: "create" | "edit" };

// 负样本：注释里的中文不应被提取
export function Common({ count, user, loading, kind }: Props) {
  const wrapperClass = "panel-主体";
  console.log("调试信息：组件渲染");
  return (
    <section className={wrapperClass} title="面板标题">
      <h2>用户列表</h2>
      <p>共 {count} 条记录</p>
      <p>{loading ? "加载中" : "加载完成"}</p>
      <input placeholder="请输入用户名" aria-label="用户名输入框" data-testid="user-name" />
      <img alt="用户头像" src="/avatar.png" />
      <span>{`欢迎 ${user.name}`}</span>
      <span>{`共 ${count + 1} 条`}</span>
      <button type="button">{kind === "create" ? "新增" : "编辑"}</button>
      <p hidden={count > 0}>暂无记录</p>
    </section>
  );
}
