<p align="center">
  <a href="https://github.com/kaitou-kid-1412/lingrove">
    <img src="site/assets/banner.png" alt="Lingrove — 为存量代码库而生的 Agent 国际化流水线" width="100%">
  </a>
</p>

<p align="center">
  <a href="https://github.com/kaitou-kid-1412/lingrove/actions/workflows/ci.yml"><img src="https://github.com/kaitou-kid-1412/lingrove/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-3776AB.svg?logo=python&logoColor=white" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/react-18-61DAFB.svg?logo=react&logoColor=black" alt="React 18">
  <img src="https://img.shields.io/badge/tests-97%20passing-brightgreen.svg" alt="97 tests">
  <img src="https://img.shields.io/badge/status-beta-orange.svg" alt="Status: beta">
  <a href="https://kaitou-kid-1412.github.io/lingrove/"><img src="https://img.shields.io/badge/live%20demo-GitHub%20Pages-6d28d9.svg" alt="在线演示"></a>
</p>

<p align="center">
  <b>React · Vue 3 · Spring Boot</b> &nbsp;·&nbsp; <b>确定性 AST 改写</b> &nbsp;·&nbsp; <b>人工审批</b> &nbsp;·&nbsp; <b>可量化评测</b>
</p>

Lingrove 为存量代码库补齐国际化（i18n），但**不让大模型直接改源码**：LLM 只负责判断「哪些文案是用户可见的」和「怎么翻译」，所有代码变换由框架感知的确定性 AST 引擎完成，翻译与审批始终由人把关。

**[产品介绍页 →](https://kaitou-kid-1412.github.io/lingrove/)** — 免费托管在 GitHub Pages 的产品概览页；完整流水线在本地或你自己的基础设施上运行（该页面不包含后端）。

[快速开始](#快速开始) · [工作原理](#工作原理) · [评测](#评测) · [CLI 与 MCP](#cli-与-mcp) · [English README](./README.md)

---

## 为什么是 Lingrove

大多数「AI 国际化」工具让模型直接编辑源码：演示很惊艳，上线很危险。Lingrove 拆开了这两种职责：

- **模型只做语义判断，代码由 AST 改写。** 分类和翻译交给模型；Hook 注入、JSX/属性改写、语言包写入、Spring message 转换全部是确定性 Python，不存在模型生成语法错误的问题。
- **人工审批是流水线的一环。** 每次任务都会停在检查点，提供 GitLab 风格 Diff、可编辑译文和逐条「忽略」开关；审批前不会推送任何远端。
- **记忆会自动复利。** 已确认的术语、忽略规则和审批反馈会沉淀到项目记忆，注入后续任务。
- **质量可以被度量。** Precision/Recall/F1、构建通过率、占位符一致率、术语命中率、pass@k 全部内置，并提供 Rule-only 对照基线。

<p align="center">
  <img src="site/assets/demo-review.png" width="100%" alt="Lingrove 审批工作台：文件树 + unified diff">
</p>

## 覆盖范围

| 技术栈 | 覆盖的文案位置 | 改写目标 |
| :--- | :--- | :--- |
| **React** | JSX 文本、属性（`placeholder` / `title` / `aria-label` / `alt`）、三元表达式、模板字符串、文本 + 表达式整句、模块级常量、class 组件、`memo` / `forwardRef` 组件 | 组件内 `t()` Hook；模块 / class 作用域 `i18n.t()` |
| **Vue 3** | 模板文本与插值、动态属性、Options API、`<script setup>`、纯 `.ts/.js` 模块 | `$t()`、`this.$t()`、`i18n.global.t()` |
| **Spring Boot** | Controller / Service 文案、Bean Validation 消息、`String.format` 参数、异常与提示语 | `I18nUtils.getMessage()`、`messages_*.properties`、`ValidationMessages_*.properties` |

同时包含：负样本保护（日志 / 注释 / 测试 / SQL / className）、key 与占位符校验、可恢复批次、SSE 实时进度、GitLab/GitHub MR 创建，以及三层项目记忆。

## 工作原理

<p align="center">
  <img src="site/assets/architecture.png" width="100%" alt="Lingrove 流水线：扫描、分类、改写、翻译、校验与人工审批">
</p>


- **规划器**：ReAct 探索仓库（文件树、框架配置、代表性组件），输出结构化计划；预算护栏会在失控前强制回退到确定性计划。
- **扫描器**：tree-sitter 按框架产出候选，带字节区间、占位符、作用域和负样本。
- **分类器**：只回答「这条是否用户可见」，严格 JSON schema；模型臆造的占位符会按扫描器真值消毒。
- **改写器**：纯 Python 生成 `t()` / `$t()` / `getMessage()` 与语言包，模型不写代码。
- **校验器**：重新解析每个改动文件，检查 key、占位符与残留源语言文案，然后才允许审批。

## 快速开始

### 环境要求

- Python **3.11+** 与 [uv](https://docs.astral.sh/uv/)
- Node.js **18+** 与 pnpm
- MySQL 8+ **可选**，默认 SQLite 零配置即可运行

### 后端

```bash
git clone https://github.com/kaitou-kid-1412/lingrove.git
cd lingrove/backend
cp .env.example .env        # 默认 SQLite + 离线 mock LLM
uv sync
uv run uvicorn app.main:app --reload --port 8000
```

### 前端

```bash
cd ../frontend
pnpm install
pnpm dev
```

打开 **http://localhost:5173**，在「项目」页填入本地仓库绝对路径（`fixtures/` 下有三套小型示例，同时也是测试使用的评测 ground truth），然后新建改造任务。

<details>
<summary><b>接入真实 LLM（DeepSeek / Qwen / GLM / OpenAI…）</b></summary>

Lingrove 兼容 OpenAI 协议。在 `backend/.env` 中配置：

```dotenv
LLM_PROVIDER=openai
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_MODEL=deepseek-chat
LLM_API_KEY=sk-your-key
```

先运行自检，确认配置、JSON 模式、工具调用与计费都正常：

```bash
cd backend
uv run python scripts/preflight_llm.py
```

</details>

<details>
<summary><b>改用 MySQL</b></summary>

```sql
CREATE DATABASE lingrove CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
CREATE DATABASE lingrove_test CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
CREATE USER 'lingrove'@'127.0.0.1' IDENTIFIED BY '<your-password>';
GRANT ALL PRIVILEGES ON lingrove.* TO 'lingrove'@'127.0.0.1';
GRANT ALL PRIVILEGES ON lingrove_test.* TO 'lingrove'@'127.0.0.1';
```

在 `backend/.env` 设置 `DB_URL=mysql+asyncmy://lingrove:<password>@127.0.0.1:3306/lingrove?charset=utf8mb4`。

</details>

> **不要提交 `backend/.env`。** 它已被 gitignore；仓库内置 pre-commit hook 与 CI 密钥扫描。

## 评测

内置离线评测台覆盖三套 fixture，并提供 Rule-only 对照。真实 DeepSeek `deepseek-chat` 基线（2026-12-02）：

| 指标 | Lingrove Agent | Rule-only 基线 |
| :--- | ---: | ---: |
| Precision | **100.0%** | 80.6% |
| Recall | **100.0%** | 85.6% |
| F1 | **1.000** | 0.891 |
| 误改率 | **0.0%** | 85.0% |
| 构建通过率 | **100.0%** | 0.0% |
| 占位符一致率 | **100.0%** | — |
| pass@k（k=1） | **100.0%** | 0.0% |
| Tokens / 成本 | 63,368 / **$0.0105** | 0 |

完整报告（含场景矩阵和真实模型暴露的 14 个引擎缺陷）见 [docs/real-model-baseline.md](docs/real-model-baseline.md)。

自己跑一遍：

```bash
cd backend
uv run pytest tests -q                 # 97 个确定性测试
uv run python scripts/eval_real_llm.py --k 1   # 显式启用真实模型评测
```

也可以打开 Web 控制台「评测」页，点击「运行评测」（mock，免费）。

## CLI 与 MCP

```bash
cd backend
uv run lingrove --help                 # scan / rewrite / validate
uv run python -m app.mcp_server        # MCP stdio server
```

## 架构与目录

```text
backend/
  app/orchestrator/   ReAct 循环、流水线阶段、上下文管理
  app/tools/          tree-sitter 扫描器、AST 改写器、校验器
  app/evals/          评测框架、指标、看板数据
  scripts/            LLM 自检、真实模型评测、密钥扫描
frontend/             React 18 + Ant Design 控制台
fixtures/             demo-* 与 scenarios/（评测 ground truth）
docs/                 架构、真实模型基线、UI 截图
```

更完整的设计文档（选型取舍、状态机、记忆模型、预算与计费护栏）见 [PROJECT_ARCHITECTURE.md](PROJECT_ARCHITECTURE.md)。

## 安全

- **远程写入前必须人工批准**：流水线在检查点挂起，没有 approve 不会推送分支。
- **密钥只存在本地**：`backend/.env` 被忽略，CI 与 pre-commit hook 会扫描 API key / 私钥。
- **Token 不落盘**：clone/push 凭据按次注入，不写入 `.git/config`。
- **校验不依赖模型**：语法、key、占位符与残留文案由确定性代码检查。

## 路线图

- [x] React / Vue 3 / Spring Boot AST 引擎
- [x] 人工审批、项目记忆与评测看板
- [x] DeepSeek 真实模型端到端验证
- [ ] CI 中运行真实 GitLab/GitHub 账号 E2E
- [ ] 编译器级校验（`tsc` / `mvn`）
- [ ] LLM-as-Judge 语义评分
- [ ] 大型仓库吞吐与成本曲线

## 贡献

欢迎 PR。请先阅读 [CONTRIBUTING.md](CONTRIBUTING.md)，提交前运行 `uv run pytest tests -q` 与 `uv run ruff check app tests scripts`，并确保不提交任何密钥。

## License

MIT © 2026 [kaitou-kid-1412](https://github.com/kaitou-kid-1412)，详见 [LICENSE](LICENSE)。
