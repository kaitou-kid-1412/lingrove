import React from "react";

// 插值样本：模板字符串 + 三元表达式
export function OrderCard({ total, currency, paid }: { total: number; currency: string; paid: boolean }) {
  const label = `共 ${total} ${currency}`;
  const hint = paid ? "已支付" : "待支付";
  return (
    <div className="card" title={label}>
      <p>{hint}</p>
      <span>订单金额</span>
      <strong>{label}</strong>
      <small>温馨提示：请在 30 分钟内完成支付</small>
    </div>
  );
}

// 表达式体箭头函数（块体转换场景）
export const PriceTag = ({ amount }: { amount: number }) => (
  <span className="price">金额：{amount.toFixed(2)}</span>
);

// 普通函数组件（块体内插入 hook）
export function StatusBadge({ status }: { status: string }) {
  const text = status === "ok" ? "正常" : "异常";
  return <span className="badge">{text}</span>;
}

export default OrderCard;
