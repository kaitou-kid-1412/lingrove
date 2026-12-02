import React, { useState } from "react";

type Props = {
  onSubmit: (username: string, password: string) => Promise<void>;
};

// 负样本：注释里的中文不应被提取
export function LoginForm({ onSubmit }: Props) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!username) {
      setError("请输入用户名");
      return;
    }
    if (!password) {
      setError("请输入密码");
      return;
    }
    setLoading(true);
    try {
      await onSubmit(username, password);
    } catch (err) {
      // 负样本：开发者日志
      console.error("登录失败", err);
      setError("用户名或密码错误");
    } finally {
      setLoading(false);
    }
  };

  return (
    <form className="login-form" onSubmit={handleSubmit} aria-label="登录表单">
      <h2>用户登录</h2>
      <label htmlFor="username">用户名</label>
      <input
        id="username"
        value={username}
        onChange={(e) => setUsername(e.target.value)}
        placeholder="请输入用户名"
        autoComplete="off"
      />
      <label htmlFor="密码">密码</label>
      <input
        id="password"
        type="password"
        value={password}
        onChange={(e) => setPassword(e.target.value)}
        placeholder="请输入密码"
      />
      {error && <p className="error" role="alert">{error}</p>}
      <button type="submit" disabled={loading}>
        {loading ? "登录中..." : "登录"}
      </button>
      <a href="/forgot" title="忘记密码">忘记密码？</a>
    </form>
  );
}
