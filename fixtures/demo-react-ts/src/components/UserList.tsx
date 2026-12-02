import React from "react";
import { useTranslation } from "react-i18next";

type Item = { id: number; name: string; status: "active" | "inactive" };

// 负样本：该组件已接入 react-i18next，不应重复注入 hook 或 import
export function UserList({ items }: { items: Item[] }) {
  const { t } = useTranslation();
  const count = items.length;
  return (
    <section>
      <header>
        <h3>用户列表</h3>
        <span className="count">{t("users.count", { count })}</span>
      </header>
      {items.length === 0 ? (
        <p>暂无数据</p>
      ) : (
        <ul>
          {items.map((it) => (
            <li key={it.id} data-status={it.status}>
              {it.name}
              <button className="link">编辑</button>
              <button className="link danger">删除</button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
