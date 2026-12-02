# Lingrove — 架构设计与技术选型方案（v2.0）

> **目标定位**：对标一线大厂 **AI 全栈开发工程师** 与 **Agent 开发工程师** 岗位要求，打造一个**架构克制、工程扎实、全链路可观测、可量化评测**的企业级自动化国际化（i18n）改造平台。
> 覆盖 **Vue / React / Spring Boot** 三类技术栈，贯通「仓库探测规划 → AST 扫描 → 语义判定 → 确定性改写 → 术语感知翻译 → 校验自愈 → 人工审批（HITL）→ GitLab 提交/MR」完整闭环。

---

## 一、大厂视角：技术选型与架构权衡（ADR）

选型原则：**对齐大厂主流技术栈、保持单机可独立高质量落地、关键依赖全部面向接口设计以便水平演进（不为了炫技堆砌重型中间件）**。

### 1.1 编程语言与核心框架选型

| 层级 | 最终选型 | 大厂招聘视角解读 & 为什么这么选 | 明确排除的方案及原因 |
| :--- | :--- | :--- | :--- |
| **后端 & Agent 引擎** | **Python 3.11+** (`FastAPI` + `Pydantic v2` + `SQLAlchemy 2.0 Async` + `Alembic` + `uv` + `ruff`) | 大厂 Agent 团队（字节/阿里/腾讯/小米/AI 独角兽）90%+ 的 Agent Core、Eval、MCP SDK 均以 Python 为事实标准。使用 `uv`、`Pydantic v2` 强类型与 `Alembic` 迁移体现现代 Python 工程规范。 | **不拆 Java + Python 双后端**：会引入大量无意义的跨语言胶水代码；将 **Spring Boot 作为被改造的目标样例项目**，既发挥 Java/Spring 业务理解力，又保持平台主体纯净。 |
| **前端控制台** | **React 18 + TypeScript + Vite** (`Ant Design` + `Tailwind CSS` + `Diff Viewer` + `ECharts`) | 大厂 AI 应用/Agent 控制台几乎清一色 React + TS，强类型利于复杂流式状态（SSE / HITL Diff / Trace 瀑布图）的维护，实现 **Python + TypeScript 双修全栈**。 | 不使用低代码/纯 Jinja 模板：AI 全栈岗非常看重 AI-Native 流式交互与复杂状态管理能力。 |
| **代码 AST 解析引擎** | **`tree-sitter`**（Python 原生绑定：`javascript` / `typescript` / `java` / **`html`**） | 毫秒级增量解析、容错率高（存量项目偶发不规范语法也能解析）、单进程内统一覆盖前端与 Java，无重型外部构建依赖；同时保留扩展口应对复杂 Vue SFC 边界。 | **不手写正则全量替换**（易误改注释/字符串拼接）；**不让 LLM 直接输出整文件代码**（幻觉率高、不可控）。 |
| **Agent 编排内核** | **自研轻量 Hybrid 编排引擎**（确定性状态机主干 + ReAct 自主决策/自愈循环） | 约 500 行核心代码完全自主可控，能精细实现 **Prefix Cache 友好排布、Token 预算裁剪、死循环检测、Checkpoint 挂起恢复、Trace 埋点**，面试可逐行讲透。 | **不直接套 LangGraph / CrewAI**：重型框架黑盒多、升级变动大，面试官更看重底层编排与工程掌控力。 |
| **协议与多入口** | **OpenAI 兼容接口抽象** + **官方 `mcp` Python SDK** + **Typer CLI** | 屏蔽具体模型厂商差异（DeepSeek/Qwen/GLM/OpenAI 可无缝切换）；通过 MCP Server 与 CLI 复用同一套 Core Engine，落地大厂高频考点 `MCP` 与 `CLI 工具`。 | 不强绑定单一厂商私有 SDK。 |

### 1.2 数据库与存储选型（结合本地 MySQL 实例 + 大厂规模演进）

| 存储角色 | 落地选型（当前单机/中小规模） | 为什么合理（大厂视角） | 抽象接口 & 大规模演进路线（面试必答） |
| :--- | :--- | :--- | :--- |
| **关系型主库** | **MySQL 8.0**（本地已有实例） | 国内大厂核心业务主库以 MySQL 8.0 为主力；原生支持 `JSON`、`FULLTEXT ngram` 中文分词、行级锁与乐观锁 CAS，一库搞定任务状态机、Trace、Checkpoint、记忆与评测数据，零额外运维负担。 | 分库分表 / 读写分离；冷热分离（历史 `agent_steps` 与 `eval_results` 定期归档）。 |
| **记忆检索（RAG/Recall）** | **MySQL `FULLTEXT (ngram)` + Python `numpy` 余弦相似度混合检索（Hybrid + RRF）** | 单个平台长期/情景记忆量级在数百至数万条，内存向量计算延迟 `< 5ms`；避免“500 条数据部署 4GB 向量库”的过度设计，同时完整落地 **混合检索 + RRF 融合排序** 算法。 | 抽象 `MemoryRetriever` 接口：记忆突破 10 万+ 条时，无痛切换为 `pgvector` / `Qdrant` / `Milvus`。 |
| **任务队列与 SSE 事件总线** | **MySQL 乐观锁 CAS 任务抢占** + **进程内异步事件总线（配合 MySQL 持久化支持 `Last-Event-ID` 补发）** | 单机部署无需额外启动 Redis/MQ；依托 MySQL 持久化事件序列，前端断线/刷新重连依然 100% 不丢事件。 | 抽象 `TaskQueue` 与 `EventBus` 接口：多实例水平扩容时切为 **Redis Streams / PubSub + Redlock** 或 **RocketMQ**。 |
| **大产物存储（Artifact）** | **本地隔离文件系统** (`data/artifacts/{task_id}/`) + MySQL 元数据索引 | 扫描出的数千条候选项、超长编译日志、全量 Diff 落盘不撑爆数据库行与模型上下文，通过 `artifact_id` 按需分页读取。 | 抽象 `ArtifactStore` 接口：生产多节点部署直接切换为 **OSS / S3 / MinIO**。 |

---

## 二、总体系统架构

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│                        双入口层 (Web Console + IDE/CLI)                       │
│  ┌─────────────────────────────────────────────┐  ┌───────────────────────┐  │
│  │   React + TypeScript AI-Native 控制台        │  │  CLI / MCP Server     │  │
│  │ • 任务创建 & GitLab/本地仓库管理              │  │ • 供 Cursor/Claude    │  │
│  │ • 三栏式 SSE 执行流 & Mini Trace 瀑布图       │  │   Code 直接调用扫描/  │  │
│  │ • HITL 协作审批台 (Diff/编辑译文/反哺记忆)    │  │   改写/术语查询能力   │  │
│  │ • 三层评测 & pass@k & Rule vs Agent 成本看板 │  └───────────┬───────────┘  │
│  └──────────────────────┬─────────────▲────────┘              │              │
└─────────────────────────┼─────────────┼───────────────────────┼──────────────┘
                          │ REST API    │ SSE (Last-Event-ID)   │ MCP (stdio/SSE)
┌─────────────────────────▼─────────────┴───────────────────────▼──────────────┐
│                        FastAPI 应用服务与异步 Worker 层                       │
│   Task StateMachine (CAS防重入) │ HITL Approval Gate │ Eval Runner │ Trace   │
└───────────────────────────────────────┬──────────────────────────────────────┘
                                        │
┌───────────────────────────────────────▼──────────────────────────────────────┐
│                  Hybrid 混合编排引擎 (Deterministic + ReAct)                  │
│  ┌────────────────────────────────┐  ┌────────────────────────────────────┐  │
│  │ 确定性批处理主干 (Workflow)     │  │ ReAct 自主决策与自愈循环 (Agent)   │  │
│  │ • 全量 AST 扫描                │  │ • 阶段 0：异构仓库探测 & 策略规划   │  │
│  │ • Map-Reduce 并发语义判定/翻译 │  │ • 阶段 2：复杂文案跨文件语境消歧    │  │
│  │ • 倒序偏移确定性改写 & 语言包  │  │ • 阶段 5：校验报错根因诊断与自愈    │  │
│  │ • 批次级 Checkpoint 断点续跑   │  │ • 渐进式加载 Framework Skills       │  │
│  └───────────────┬────────────────┘  └─────────────────┬──────────────────┘  │
│  ┌───────────────▼─────────────────────────────────────▼──────────────────┐  │
│  │  安全护栏 Guardrails                │  上下文工程 Context Manager       │  │
│  │  • 死循环检测 (参数哈希+无进展)     │  • Prefix-Cache 友好消息排布      │  │
│  │  • 步数/Token 预算控制              │  • LogCompactor 报错结构化提取    │  │
│  │  • 工具风险分级 & HITL 挂起         │  • Artifact 摘要 + 按需分页读取   │  │
│  │  • 路径穿越防护 & 凭据自动脱敏      │  • 优先级 Token 预算动态裁剪      │  │
│  └─────────────────────────────────────┴──────────────────────────────────┘  │
└──────────────────┬─────────────────────────────────────┬─────────────────────┘
                   │ Tool Invocation                     │ Recall / Governance
┌──────────────────▼──────────────────┐  ┌───────────────▼─────────────────────┐
│   确定性工具箱 & Skills (Sandbox)    │  │           三层记忆引擎               │
│ • GitTool (GitLab/GitHub/Local/MR)  │  │ • 短期记忆: Working State / 窗口    │
│ • AST Scanners (Vue/React/Spring)   │  │ • 长期记忆: 约定/术语表/忽略规则    │
│ • AST Rewriters & LocaleWriter      │  │   (human_verified > auto_inferred) │
│ • Validator (AST/tsc/mvn/占位符)    │  │ • 情景记忆: 报错→根因→验证修复策略  │
│ • Skills (vue3 / react / spring)    │  │ • Hybrid 混合召回 (ngram + Cosine)  │
└─────────────────────────────────────┘  └───────────────┬─────────────────────┘
                                                         │
┌────────────────────────────────────────────────────────▼─────────────────────┐
│               数据与存储层 (MySQL 8.0 本地实例 + Local Artifacts)             │
│  projects | tasks | task_batches | agent_steps | trace_spans | checkpoints   │
│  project_memories | episodic_memories | eval_runs | eval_results             │
└──────────────────────────────────────────────────────────────────────────────┘
```

---

## 三、核心子系统详细设计

### 3.1 为什么用 Hybrid 混合编排（解决 Agent 岗第一高频拷问）

> **核心原则**：**固定流程不滥用 ReAct，非确定性探索与容错才交由 ReAct；模型只做语义判断，代码与资源变换全部交由确定性程序执行。**

| 改造阶段 | 编排模式 | 执行主体 | 设计理由 |
| :--- | :--- | :--- | :--- |
| **0. 仓库探测与规划** | **ReAct Agent** | LLM + 只读工具 + Skills | 存量老项目结构千差万别（Vue2/3、Options/Setup、已有/未装 i18n 库、自定义工具类），需要 Agent 自主查看 `package.json`/`pom.xml` 和目录结构，产出 `MigrationPlan` 并按需加载对应 Skill。 |
| **1. 全量扫描** | **确定性主干** | AST Scanner (`tree-sitter`) | 一次遍历全仓提取所有含中文节点及精确字节偏移、AST 类型、前后上下文，毫秒级完成，零幻觉、零遗漏。 |
| **2. 语义判定 & Key 生成** | **Map-Reduce 并发 + ReAct 消歧** | LLM (Structured Output) | 常规候选按文件分批（30–50 条/批）并发判定（过滤日志/注释/SQL/枚举/测试），生成规范 Key 与插值模板；仅对低置信度/跨文件引用项触发 ReAct 查上下文消歧。 |
| **3. 确定性改写 & 语言包写入** | **确定性主干** | AST Rewriter + LocaleWriter | 按精确字节偏移**倒序替换**源码，自动注入 `import`/`useI18n`/`useTranslation`，幂等合并排序 `zh-CN.json` / `messages_*.properties`。绝不让 LLM 重写整文件。 |
| **4. 术语感知翻译** | **Map-Reduce 并发** | LLM + 长期记忆 Glossary | 增量翻译新增 Key，强制注入项目术语表与占位符约束（`{name}`/`%s`/`{{count}}`）。 |
| **5. 校验与自主自愈** | **确定性校验 + ReAct 自愈循环** | Validator + ReAct + 情景记忆 | 执行语法/编译校验 + 占位符一致校验 + Key 对齐校验；通过则进入 HITL；失败则由 ReAct 检索情景记忆诊断根因、局部修复或回滚单条高风险改写，最多循环 $N$ 轮。 |
| **6. 审批与推送** | **HITL 检查点 + 确定性工具** | Human + GitTool | 写回前 / Push 前触发人工确认，审批通过后执行 `git commit`、`git push` 及可选创建 GitLab MR。 |

### 3.2 三大技术栈的确定性扫描与改写策略

1. **Vue（Vue 2 / Vue 3 SFC）**
   - 扫描：`<template>` 文本节点（含 `{{ }}` 插值）、静态/绑定属性、`<script>`（setup / Options / module 三种作用域）里的字符串与模板字符串；另扫描**纯 `.ts/.js` 模块文件**里的用户文案。SFC 本身用 `tree-sitter-html` 解析（`tree-sitter-vue` 在 PyPI 不存在），`<script>` 的 `raw_text` 再交给 TS/JS 语法二次解析。
   - 改写：模板文本 → `{{ $t('key') }}`；模板静态属性 → `:placeholder="$t('key')"`；`<script setup>` → `t('key')` 并按需自动注入 `import { useI18n } from 'vue-i18n'` 与 `const { t } = useI18n()`；Options API → `this.$t(...)`。
   - **纯 `.ts/.js` 模块**（utils / stores / 拦截器 / 路由 meta）：模块作用域无组件实例，`$t` 与 `this.$t` 都不可用，确定性改写为 `i18n.global.t(...)` 并自动注入 `import { i18n } from "@/i18n"`；实例路径由 planning 从**导出 `createI18n(...)` 的模块**探测；实例内联创建且未导出时**跳过这些站点**（宁可不动，也不生成无法编译的代码）。
   - 语言包：`src/locales/zh-CN.json`、`en-US.json`（嵌套或扁平由项目长期记忆决定）。
2. **React（JSX / TSX）**
   - 扫描：`JSXText`、`JSXAttribute`（非 `className`/`id`/`key`/`data-*`）、TS/JS 字符串与 `TemplateLiteral`。
   - 改写：JSX 文本 → `{t('key')}`；JSX 属性 → `placeholder={t('key')}`；按需注入 `useTranslation` Hook（函数组件）或 `i18next.t`（非组件工具函数，由 AST 作用域判定）。
   - 语言包：`src/locales/zh-CN.json`、`en-US.json`。
3. **Spring Boot（Java）**
   - 扫描：Controller/Service/Exception 中的硬编码中文、`Result.fail("...")`、Bean Validation 注解（`@NotBlank(message = "...")` 等）；自动跳过 `log.info/debug/error`、`@ApiOperation` 注释等。
   - 改写：业务代码 → `I18nUtils.getMessage("key", args)`；**Bean Validation 注解特殊处理** → `message = "{key}"`（遵守 Java 注解编译期常量约束，也是情景记忆的经典沉淀场景）。
   - 语言包：`src/main/resources/i18n/messages_<lang>.properties`（UTF-8，增量按键排序合并，保留原作者注释）；校验文案单独写入 `ValidationMessages_<lang>.properties`——Hibernate Validator 只从该 bundle 解析 `{key}`。占位符在 bundle 边界做 `{{0}}` ↔ `{0}` 转换（内部统一 `{{name}}`，Java `MessageFormat` 是位置参数）。

### 3.3 Framework Skills（渐进式披露）与 MCP / CLI 设计

- **Framework Skills（渐进式上下文加载）**：
  - 将各技术栈的最佳实践、常见坑点、示例拆分为独立规范文件：
    - `skills/vue3-i18n/SKILL.md`
    - `skills/react-i18next/SKILL.md`
    - `skills/springboot-messagesource/SKILL.md`
  - 初始 System Prompt 仅包含 Skill 目录索引（~100 tokens）；仅当探测阶段识别出目标仓库框架后，Agent 调用 `load_skill(framework)` 按需注入对应规范，显著节省 Token 并降低无关规则干扰。
- **MCP Server + CLI 双入口**：
  - 核心能力（`scan_repo`、`lookup_glossary`、`rewrite_file`、`verify_i18n`）封装为独立 Service，同时提供：
    1. **Web 控制台**（面向整仓异步改造、审批与评测管理）；
    2. **轻量 MCP Server**（基于 Python `mcp` SDK，开发者可在 Cursor / Claude Code 等 AI IDE 中挂载，日常写需求时实时调用公司术语库与确定性改写工具）；
    3. **CLI 工具**（`lingrove scan / rewrite / validate`，便于集成进 GitLab CI 流水线做国际化覆盖率门禁）。

### 3.4 三层记忆治理与上下文工程

1. **三层记忆数据结构与生命周期治理**：
   - **短期记忆（Working Memory）**：任务内结构化状态（`MigrationPlan`、批次进度、已改写文件集合、最近 $K$ 轮对话窗口），随任务结束归档。
   - **长期记忆（Long-Term Semantic Memory）**：按 `project_id` 持久化三类知识——`convention`（i18n 库/Key 规范/路径）、`glossary`（领域术语表）、`ignore_rule`（忽略路径/函数/模式）。
     - **防污染与冲突消解**：每条记忆标记来源 `source`（`human_verified` / `auto_inferred`）与 `version`。冲突时 **人工确认固化 > 自动推断**；用户在 HITL 审批台修改译文或标记“无需国际化”时，自动增量反哺写入长期记忆。
   - **情景记忆（Episodic Memory）**：跨项目沉淀排障经验 `(framework, error_signature, code_pattern, root_cause, fix_strategy, success_count, fail_count)`。
     - **写入准入**：仅当 Agent 自愈修复后**校验真正通过**，才提炼写入情景记忆；后续召回若助推修复成功则提升权重，连续失效则自动降权淘汰。
   - **混合召回（Hybrid Retrieval）**：先按 `framework` / `project_id` 精确过滤，再通过 **MySQL `FULLTEXT ngram` 关键词召回 + Python `numpy` 余弦相似度** 做 RRF（Reciprocal Rank Fusion）融合取 Top-K。

2. **上下文工程（Context Engineering）**：
   - **Prompt Prefix Cache 友好排布**：消息前缀严格固定为 `[System Prompt + Tool Schemas + 已加载 Skill + 项目长期记忆]`（缓存友好、降低 50%+ 重复输入成本），动态变化的 `[Working State + 召回的情景记忆 + 最近 K 轮完整交互 + 早期轨迹摘要]` 放在尾部。
   - **超长输出处理与结构化压缩**：
     - 普通大输出（如 2,000 条扫描结果、超大 Diff）超过阈值（如 2,000 tokens）即落盘为 Artifact，仅返回「结构化统计摘要 + Top 样例 + `artifact_id`」，配套 `read_artifact(id, offset, limit)` 按需翻页。
     - **编译日志专用 `LogCompactor`**：正则提取 `ERROR / TSxxxx / [ERROR] / file:line` 关键行及前后 2 行上下文，避免粗暴截断丢掉真正根因。
   - **优先级预算裁剪**：`P0(System/安全规范) > P1(任务状态摘要) > P2(记忆命中) > P3(最近 4 轮完整工具交互) > P4(早期压缩摘要)`，超预算从低优先级起裁剪。

### 3.5 安全护栏、长任务可靠性与 HITL 闭环

- **死循环检测（Loop Detector）**：
  1. **重复动作检测**：对 `(tool_name, canonical_args_hash)` 计数，连续 2 次或最近 5 步内 ≥ 3 次相同调用，立即阻断并注入反思引导（`Reflective Nudge`）；
  2. **无进展检测**：校验报错指纹（`error_signature`）连续 3 轮未收敛，中止自动重试并挂起转人工诊断；
  3. **硬预算限制**：单任务 `max_steps`（默认 40）与 `max_tokens` / `max_cost_usd` 熔断。
- **高风险操作与 HITL 检查点**：
  - 工具分为 `READ_ONLY`、`LOCAL_MUTATION`、`REMOTE_MUTATION` 三级。
  - 在「写回修改/提交推送」前自动创建 `task_checkpoints`（保存 `agent_state_snapshot` + `preview_diff` + 翻译对照表 + 校验报告），状态流转为 `WAITING_APPROVAL` 并推送 SSE。
  - 用户支持三种决策：`APPROVE`、`EDIT_AND_APPROVE`（在线改译文或剔除某条并反哺长期记忆）、`REJECT_WITH_FEEDBACK`（带意见打回 ReAct 继续修正）。
- **任务状态机与并发安全**：
  - 状态机：`PENDING → CLONING → PLANNING → PROCESSING → VERIFYING → WAITING_APPROVAL → PUSHING → SUCCEEDED / FAILED / CANCELLED`
  - Worker 采用 MySQL 乐观锁 CAS（`version` 字段）抢占任务与推进状态，防重复执行；批次级进度落库，支持断点重试。
- **SSE 断线补发（`Last-Event-ID`）**：
  - 所有事件先落库 `task_events`（带全局递增 `id`）再推流；前端 `EventSource` 断线重连携带 `Last-Event-ID`，后端先补发 `id > last_event_id` 的增量事件，再无缝衔接实时流。
- **代码 Agent 安全沙箱**：
  - 每个任务独立隔离工作目录 `data/workspaces/task_{id}/`，任务结束后按策略清理。
  - 全部文件工具强制做 `realpath` 前缀校验，杜绝路径穿越。
  - 禁止执行不可信仓库的 `npm install` 生命周期脚本（优先 AST Re-parse 与受限超时的只读类型/编译检查，不暴露宿主机环境变量）。
  - GitLab Access Token 使用对称加密（Fernet）落库，日志、Trace 与 LLM Prompt 入口统一执行敏感凭据脱敏。

### 3.6 全链路可观测（Mini Trace）与三层评测体系

1. **全链路 Trace 可观测**：
   - 每次任务绑定 `trace_id`，每次阶段、LLM 调用、Tool 执行、记忆召回均记录为父子 `trace_spans`（含 `span_type`、`latency_ms`、`prompt_tokens`、`completion_tokens`、`cached_tokens`、`cost_usd`、`status`）。
   - 前端提供 **执行瀑布图（Waterfall）** 与 **分阶段 Token/成本拆解图**。
2. **标准评测基准集（Golden Benchmark）**：
   - 在 `fixtures/` 中内置 3 套覆盖真实痛点的样例仓库（`demo-vue3`、`demo-react-ts`、`demo-springboot`），含人工标注的 Ground Truth（正样本、插值样本、负样本如日志/注释/SQL/枚举/测试、边界样本如 Spring 校验注解与 Vue 动态属性）。
3. **三层评测指标**：
   - **L1 确定性工程层**：扫描+判定 `Precision / Recall / F1`、误改率（负样本 FPR）、改写后语法/编译通过率（`Build Pass Rate`）、占位符 100% 匹配率、Key-文案对齐率。
   - **L2 语义与翻译质量层**：术语表命中率（Glossary Hit Rate）、Key 命名规范率、LLM-as-a-Judge 翻译质量分（1–5 分固定 Rubric）。
   - **L3 端到端可靠性层（`pass@k` & `pass^k`）**：
     - 单次通过标准：`F1 ≥ 0.90` ∧ `Build Pass = True` ∧ `Placeholder Match = 100%` ∧ `No Loop Abort`。
     - 独立重复跑 $n$ 次（如 $n=5$），计算 $\text{pass@}k = 1 - \frac{\binom{n-c}{k}}{\binom{n}{k}}$（能力上限）与 $\text{pass}^k = (c/n)^k$（连续稳定度）。
4. **对照基线、消融实验与失败归因**：
   - **Rule-only Baseline**：纯 AST/正则提取全部中文并无脑替换为 `key_001` + 直译，与 Agent 模式同集对比，量化**误改率下降、编译通过率提升、Token 成本与人工提效比**。
   - **消融实验支持**：可开关 `enable_episodic_memory` / `enable_skills` / 切换 Prompt 版本或模型，在看板做 A/B 回归对比。
   - **Bad Case 自动归因**：失败自动打标 `SCAN_MISS` / `CLASSIFY_FP` / `REWRITE_SYNTAX` / `PLACEHOLDER_MISMATCH` / `LOOP_ABORT`，形成「评测 → 归因 → 改 Prompt/规则/记忆 → 回归验证」闭环。

---

## 四、MySQL 8.0 核心表结构设计

> 所有表统一使用 `utf8mb4_0900_ai_ci` 字符集，`BIGINT UNSIGNED` 主键，`DATETIME(3)` 时间戳，通过 Alembic 管理版本迁移。

| 表名 | 核心用途 | 关键字段与索引设计 |
| :--- | :--- | :--- |
| `projects` | 纳管项目配置 | `id`, `name`, `repo_url`, `git_provider(gitlab/github/local)`, `framework(auto/vue/react/springboot)`, `default_branch`, `access_token_enc`, `created_at`, `updated_at` |
| `i18n_tasks` | 任务主表（状态机 + 成本聚合） | `id`, `project_id`, `trace_id`, `source_branch`, `target_branch`, `target_langs(JSON)`, `mode(agent/rule_baseline)`, `status`, `current_stage`, `version(乐观锁CAS)`, `mr_url`, `total_prompt_tokens`, `total_completion_tokens`, `total_cached_tokens`, `estimated_cost_usd`, `error_code`, `error_msg`, `started_at`, `finished_at`；索引 `(status, created_at)`, `(project_id, created_at)` |
| `task_batches` | 批次级断点续跑表 | `id`, `task_id`, `batch_no`, `stage(classify/translate/rewrite)`, `file_paths(JSON)`, `item_count`, `status(pending/running/done/failed)`, `result_artifact_path`, `retry_count`；唯一索引 `(task_id, stage, batch_no)` |
| `task_events` | SSE 事件持久化与断线补发 | `id(自增充当event_id)`, `task_id`, `event_type`, `payload(JSON)`, `created_at`；索引 `(task_id, id)` |
| `agent_steps` | ReAct 执行轨迹 | `id`, `task_id`, `step_no`, `phase(plan/disambiguate/verify_fix)`, `thought`, `tool_name`, `tool_args(JSON)`, `args_hash(死循环检测)`, `tool_result_summary`, `artifact_path`, `status`, `latency_ms`, `tokens_used`；索引 `(task_id, step_no)` |
| `trace_spans` | 全链路可观测 Span 树 | `id`, `trace_id`, `task_id`, `parent_span_id`, `span_name`, `span_type(stage/llm/tool/memory)`, `model_name`, `prompt_tokens`, `completion_tokens`, `cached_tokens`, `cost_usd`, `latency_ms`, `status`, `metadata(JSON)`, `started_at`；索引 `(trace_id, started_at)` |
| `task_checkpoints` | HITL 挂起与断点恢复 | `id`, `task_id`, `checkpoint_type(pre_write/pre_push)`, `risk_level`, `pending_action(JSON)`, `preview_diff_artifact`, `translations_preview(JSON)`, `validation_report(JSON)`, `approval_status(pending/approved/edited/rejected)`, `human_edits(JSON)`, `human_feedback`, `agent_state_snapshot(LONGTEXT)`, `resolved_at` |
| `project_memories` | 长期记忆（约定/术语/忽略） | `id`, `project_id`, `memory_type(convention/glossary/ignore_rule)`, `mem_key`, `mem_value(JSON)`, `source(human_verified/auto_inferred)`, `embedding_json(JSON)`, `version`, `is_active`, `updated_at`；唯一索引 `(project_id, memory_type, mem_key)` + `FULLTEXT(mem_key)` |
| `episodic_memories` | 情景记忆（失败修复策略） | `id`, `framework`, `error_signature`, `code_pattern`, `root_cause`, `fix_strategy`, `embedding_json(JSON)`, `hit_count`, `success_count`, `fail_count`, `updated_at`；索引 `(framework)` + `FULLTEXT(error_signature, root_cause, fix_strategy) WITH PARSER ngram` |
| `eval_runs` | 评测批次主表 | `id`, `run_name`, `mode(agent/rule_baseline)`, `model_name`, `prompt_version`, `ablation_flags(JSON)`, `k_trials`, `summary_metrics(JSON)`, `created_at` |
| `eval_results` | 单 Case / 单 Trial 评测明细 | `id`, `run_id`, `case_id`, `framework`, `trial_no`, `precision_score`, `recall_score`, `f1_score`, `false_positive_rate`, `build_passed`, `placeholder_ok`, `glossary_hit_rate`, `judge_score`, `passed`, `failure_category`, `tokens_used`, `cost_usd`, `duration_ms`, `trace_id` |

---

## 五、API 与 SSE 事件协议设计

### 5.1 核心 REST API
- **项目与长期记忆**：
  - `GET/POST /api/v1/projects`、`PUT/DELETE /api/v1/projects/{id}`
  - `GET/POST/PUT/DELETE /api/v1/projects/{id}/memories`（管理术语表、忽略规则、框架约定）
- **任务与执行控制**：
  - `POST /api/v1/tasks`（创建改造任务：选仓库、源/目标分支、目标语言、模式 `agent | rule_baseline`）
  - `GET /api/v1/tasks`、`GET /api/v1/tasks/{id}`（含状态、阶段进度、成本汇总）
  - `POST /api/v1/tasks/{id}/retry`（支持 `resume_from_checkpoint=true` 断点续跑或全量重跑）
  - `POST /api/v1/tasks/{id}/cancel`
  - `GET /api/v1/tasks/{id}/stream`（**SSE 流端点**，支持请求头 `Last-Event-ID` 断线补发）
  - `GET /api/v1/tasks/{id}/trace`（返回 `trace_spans` 树与分阶段 Token 拆解）
  - `GET /api/v1/tasks/{id}/artifacts/{artifact_id}?offset=0&limit=100`
- **HITL 人工审批**：
  - `GET /api/v1/tasks/{id}/checkpoints/latest`（获取待审批 Diff、翻译表、校验报告）
  - `POST /api/v1/checkpoints/{id}/resolve`（提交 `approve / edit_and_approve / reject`，同时自动反哺长期记忆）
- **评测与看板**：
  - `POST /api/v1/evals/runs`（触发基准评测或对照实验）
  - `GET /api/v1/evals/runs`、`GET /api/v1/evals/runs/{id}`
  - `GET /api/v1/evals/compare?run_a={id1}&run_b={id2}`（Rule vs Agent / 版本回归对比）

### 5.2 SSE 标准事件类型
- `stage_changed`：阶段流转（规划 / 扫描 / 判定 / 改写 / 翻译 / 校验 / 推送）
- `batch_progress`：大仓库批处理进度（已完成批次数 / 总批次数）
- `agent_thought`：ReAct 思考摘要（仅在探测规划、消歧、校验自愈阶段产生）
- `tool_start` / `tool_end`：工具调用名称、脱敏入参、耗时、摘要与 `artifact_id`
- `memory_recalled`：命中的术语表/忽略规则/历史修复策略提示
- `approval_required`：触发 HITL 审批卡片（携带 `checkpoint_id` 与风险等级）
- `token_usage`：实时累计 Token、Cache 命中与预估成本
- `task_finished` / `task_failed`：终态汇总（含 MR 链接或错误归因）

---

## 六、前端 AI-Native 控制台页面规划

1. **项目与记忆中心（`/projects`）**：管理 GitLab/本地仓库，直观维护每个项目的**术语表（Glossary）**、**忽略规则**与**框架规范**，展示 `human_verified` vs `auto_inferred` 来源标签。
2. **任务列表与创建（`/tasks`）**：支持快速选择样例库或 GitLab 仓库、源分支、目标语言、运行模式（Agent / Rule Baseline）。
3. **三栏式任务执行与回放工作台（`/tasks/:id`）**：
   - **左栏**：阶段进度条 + ReAct 步骤与批次树（支持点击任意历史步骤回查）。
   - **中栏**：SSE 流式卡片（折叠思考、工具入参/摘要、Artifact 抽屉展开）与 **Tab 切换「Mini Trace 耗时瀑布图」**。
   - **右栏**：实时 Token / Prefix Cache / 成本仪表盘 + **本轮记忆命中卡片**（可视化展示 Agent 召回了哪些长期/情景记忆）。
4. **HITL 协作审批工作台（内嵌于任务详情审批态）**：
   - 左侧文件变更树 + 中间 Side-by-Side Git Diff + 底部翻译对照表格（支持行内直接修改译文）。
   - 每条文案提供 **「标记为无需国际化（写入长期记忆）」** 快捷按钮，直观呈现人机协同与记忆闭环。
5. **评测与 ROI 成本看板（`/evals`）**：
   - Rule-only vs Agent 核心指标对比（F1、误改率、编译通过率、`pass@1` / `pass@3` / `pass^3`、单千行成本）。
   - Bad Case 归因分布图 + 失败明细下钻到对应 `trace_id`。

---

## 七、推荐 Monorepo 工程目录结构

```text
lingrove/
├── PROJECT_ARCHITECTURE.md          # 本文档（唯一架构真相源）
├── backend/                         # Python 3.11+ (uv + FastAPI)
│   ├── pyproject.toml
│   ├── alembic/                     # MySQL 数据库版本化迁移脚本
│   ├── skills/                      # 渐进式披露 Framework Skills
│   │   ├── vue3-i18n/SKILL.md
│   │   ├── react-i18next/SKILL.md
│   │   └── springboot-messagesource/SKILL.md
│   ├── app/
│   │   ├── api/v1/                  # REST 路由 + SSE 流式端点
│   │   ├── core/                    # 配置、LLM Client 抽象、Token/成本核算、安全脱敏
│   │   ├── db/                      # Async Engine、Session、ORM Models
│   │   ├── schemas/                 # Pydantic v2 请求/响应/Structured Output Schema
│   │   ├── infra/                   # 可插拔基础设施接口 (EventBus / ArtifactStore / MemoryRetriever)
│   │   ├── orchestrator/            # Hybrid 混合编排核心
│   │   │   ├── workflow.py          # 确定性主干状态机 + Map-Reduce 并发 + CAS 抢占
│   │   │   ├── react_loop.py        # ReAct 循环（仓库规划 / 消歧 / 校验自愈）
│   │   │   ├── guardrails.py        # 死循环检测 / 预算熔断 / 工具风险分级 / 路径沙箱
│   │   │   ├── context_manager.py   # Prefix-Cache 排布 / 优先级裁剪 / LogCompactor
│   │   │   └── tracer.py            # Trace & Span 埋点器
│   │   ├── memory/                  # 短期 / 长期 / 情景记忆管理与 Hybrid 混合召回
│   │   ├── tools/                   # 确定性工具箱
│   │   │   ├── git_tool.py          # GitLab / GitHub / Local Git + MR
│   │   │   ├── scanners/            # tree-sitter AST 扫描 (vue / react / spring)
│   │   │   ├── rewriters/           # 倒序字节偏移确定性改写 + import 注入
│   │   │   ├── locale_writer.py     # JSON / Properties 幂等合并
│   │   │   └── validator.py         # AST / tsc / mvn / 占位符 / 覆盖率校验
│   │   ├── evals/                   # L1/L2/L3 评测器、Rule Baseline、pass@k、Bad Case 归因
│   │   ├── mcp_server/              # MCP Server 暴露（供 IDE 挂载）
│   │   └── cli.py                   # Typer CLI 入口
│   └── tests/
├── frontend/                        # React 18 + TypeScript + Vite
│   └── src/
│       ├── api/                     # 强类型 REST 客户端 + SSE (Last-Event-ID) Hook
│       ├── pages/
│       │   ├── Projects/            # 项目与长期记忆管理
│       │   ├── Tasks/               # 任务列表与创建
│       │   ├── TaskDetail/          # 三栏式流式执行 + Trace 瀑布图 + HITL 审批台
│       │   └── EvalDashboard/       # 三层评测、pass@k、Rule vs Agent 对比看板
│       └── components/
├── fixtures/                        # 内置三套标准演示 & Golden Benchmark 样例工程
│   ├── demo-vue3/                   # 含 ground_truth.json
│   ├── demo-react-ts/               # 含 ground_truth.json
│   └── demo-springboot/             # 含 ground_truth.json
└── data/                            # 运行期隔离目录 (.gitignore)
    ├── workspaces/                  # 任务隔离 Git 工作区
    └── artifacts/                   # 超长输出与 Diff 产物
```

---

## 八、分阶段落地路线图（4 个里程碑）

| 里程碑 | 核心交付内容 | 验收标准（DoD） |
| :--- | :--- | :--- |
| **M1：核心闭环 MVP** | 后端骨架（FastAPI + MySQL + Alembic）、LLM 抽象层、React AST Scanner/Rewriter、LocaleWriter、基础 Hybrid 编排、SSE 推流（含 `Last-Event-ID`）、前端任务详情页、`demo-react-ts` 样例库。 | 本地一键改造 `demo-react-ts`：端到端跑通扫描 → 语义判定 → 确定性改写 → 翻译 → 语法与占位符校验，前端实时看到流式进度与 Diff。 |
| **M2：三端覆盖 + GitLab + 安全护栏 + HITL** | 补齐 Vue 3 & Spring Boot 扫描改写、Framework Skills 渐进加载、GitLab 分支拉取/提交/MR、死循环检测、沙箱安全校验、HITL 检查点挂起与审批工作台（支持行内编辑）、批次级断点续跑。 | 三套 `fixtures/` 全部跑通；触发人工审批暂停与恢复正常；构造死循环 Case 能准确熔断；刷新页面 SSE 无漏事件。 |
| **M3：三层记忆 + 上下文工程 + Trace + MCP** | 长期记忆管理与 HITL 反哺闭环、情景记忆（校验失败 → 自愈沉淀 → 二次召回验证）、Hybrid 混合检索、Prefix-Cache 排布与 `LogCompactor`、Mini Trace 瀑布图、轻量 MCP Server + CLI。 | 人工在审批台修改术语/忽略项后，二次运行自动生效；故意注入 Spring 校验注解编译报错，能触发 ReAct 自愈并沉淀情景记忆；CLI 与 MCP Server 可正常调用。 |
| **M4：三层评测体系 + 对照看板** | 完善三套 Golden Benchmark 标注、实现 Rule-only Baseline、L1/L2/L3 评测脚本、`pass@k` / `pass^k` 计算、Bad Case 自动归因、前端评测与 ROI 成本对比看板。 | 产出真实可复现的对比数据表（Rule-only vs Agent、开/关情景记忆的 F1、编译通过率、`pass@k` 与单千行 Token 成本）。 |

> **当前状态（2026-12-02）：M1–M4 均已落地并通过真实模型验证**（三框架 + HITL + MySQL、远端 clone/MR、三层记忆 + MCP/CLI、三层评测 + 看板、DeepSeek 真实任务与真实模型评测）。真实模型基线见 [docs/real-model-baseline.md](./docs/real-model-baseline.md)，实现状态详见 §十。

---

## 九、大厂面试讲法映射（一鱼两吃）

- **投递「Agent 开发工程师」重点突出**：
  1. **架构判断力**：为什么从纯 ReAct 重构为「确定性批处理 + ReAct 探测规划/校验自愈」Hybrid 架构，以及“模型只做语义判断、确定性程序做代码变换”的边界划分。
  2. **前沿工程规范**：Framework Skills 渐进式披露、MCP Server/CLI 复用核心引擎、Prefix-Cache 友好的上下文排布、`LogCompactor` 结构化压缩、死循环与无进展检测。
  3. **记忆与评测闭环**：三层记忆的冲突治理与准入淘汰机制（防污染）、L1/L2/L3 三层评测、`pass@k` vs `pass^k`、Rule-only 对照基线与消融实验数据。
- **投递「AI 全栈开发工程师」重点突出**：
  1. **高可靠异步工程**：FastAPI 异步架构 + MySQL 乐观锁 CAS 状态机 + 批次级断点续跑 + 接口化演进（Redis/OSS/向量库平滑扩展）。
  2. **流式与人机协同体验**：SSE + `Last-Event-ID` 断线补发、AI-Native 三栏工作台、HITL Diff 与在线编辑审批并反哺长期记忆、Mini Trace 耗时与 Token 成本瀑布图。
  3. **生产安全意识**：代码 Agent 工作区隔离、路径穿越防护、编译校验安全限制、Git 凭据加密与 Prompt 脱敏。

---

## 十、实现状态（截至当前，与代码同步）

> 这一节记录「文档承诺」与「代码实际」的差异，避免方案与实现脱节。测试数字来自
> `cd backend && uv run pytest tests -q`（97 个用例，SQLite 与 MySQL 均全部通过）。

### 已完成并有自动化验证

| 能力 | 验证方式 |
| :--- | :--- |
| 三框架 AST 扫描 + 确定性改写（React / Vue / Spring Boot） | 每框架 3 个 workflow 级 e2e + ground truth 对照（precision/recall 断言） |
| Vue SFC 三种作用域（`<script setup>` / Options API / module）+ 纯 `.ts/.js` 模块 | 独立用例：`i18n.global.t` 改写、实例 import 注入、实例不可导入时安全跳过 |
| Spring：Bean Validation `{key}` 常量约束、`ValidationMessages` 独立 bundle、`{{0}}`↔`{0}` | 独立用例 + properties 注释保留断言 |
| React：JSX 文本/属性/表达式内字符串、表达式体组件转块体、hook/import 注入 | 独立用例 |
| Hybrid 编排：确定性主干 + ReAct（规划 / 消歧 / 自愈） | 脚本化 LLM 驱动 ReAct：工具链、观察回注、未知工具、沙箱逃逸 |
| 死循环检测（连续重复 + 无进展签名）与三条预算保险丝（步数 / Token / 成本） | 独立用例逐个触发 `GuardrailError` |
| Prefix-Cache 友好上下文排布 + 工作状态隔离 | 断言多轮往返中前缀字节不变 |
| HITL：审批 / 行内改译文 / 标记忽略（还原源码 + 删除语言包 key）/ 拒绝 | API 级 e2e（三框架参数化）+ 409 防重 + 事后重新校验 |
| SSE + `Last-Event-ID` 断线补发 | 带 header 重连只收到后续事件；无 header 全量重放；订阅自动释放 |
| 任务状态机 + CAS 抢占 + Worker 崩溃兜底 + 重启中断恢复 | 重试/拒绝/二次审批路径全部覆盖 |
| git 提交：纯净基线 + 仅含变更集的提交 + **真实远端推送** + MR 链接 | 本地裸仓库验证分支、提交数、变更文件、源分支未动 |
| 批次级断点续跑（重试复用已完成批次并回放产物） | 断言 `batch_resumed` 事件 + 决策集一致 |
| 可观测：Trace span 树 + Token/成本聚合 + 产物分页 | API 断言 span 集合、artifact 分页边界 |
| 前端三栏工作台 + 实时事件流 + Trace 瀑布 + HITL 审批台 | 浏览器实跑（项目 → 任务 → 审批 → 成功），MySQL 后端上同样验证 |
| MySQL 持久化 | Alembic 迁移 + 三框架端到端 + 全套测试在 MySQL 上通过（`TEST_DB_URL` 参数化） |
| 真实 provider HTTP 路径（非 mock） | 本地假 OpenAI 服务端到端：请求体/鉴权头/JSON 模式/工具调用/计费断言 |
| 接入自检 | `backend/scripts/preflight_llm.py`：配置 → 连通 → 结构化输出 → 占位符 → 工具调用 → 计费 |
| **远端 GitLab/GitHub clone**（M2 补齐） | 本地裸仓库 `file://` clone + push 分支验证；token 只在 clone/push 时注入、不落 `.git/config` |
| **真实 MR/PR 创建**（M2 补齐） | GitLab `/api/v4/.../merge_requests` 与 GitHub `/repos/.../pulls` 调用测试（`httpx.MockTransport` 断言 URL/鉴权头/body/返回 `web_url`） |
| **三层记忆（M3）** | `project_memories` 置信度治理（human_verified 优先）+ 上下文加载 + 忽略规则前置过滤 + 术语表 prompt 注入与翻译后确定性覆盖；HITL 改译文/标忽略自动反哺；`episodic_memories` 混合召回 |
| **MCP Server + CLI（M3）** | `python -m app.mcp_server` stdio 会话（initialize/tools/list/tools/call）+ `lingrove scan/rewrite/validate`，同一 `cli_ops` 引擎，10 个离线用例 |
| **三层评测（M4）** | 三套 ground truth 的 Precision/Recall/F1/FPR、build/placeholder/glossary 指标、失败归因、`pass@k`/`pass^k`、Rule-only vs Agent 对照，11 个用例 + API |
| **前端记忆中心 + 评测看板** | 浏览器实跑：HITL 反哺后记忆中心出现 human_verified 行；评测看板自动加载最新 run、指标对比/历史回看 |
| **路径修复回归** | checkout 位于 `out/build/dist` 等目录时不再整仓漏扫（scanner/planning 改为 repo-relative 判定） |
| **真实 DeepSeek 端到端**（2026-12-02） | demo 3 框架 + scenarios 3 框架共 **6/6 真实任务 SUCCEEDED**：ReAct 规划、分类、翻译、校验、审批、推送全链路；单任务 $0.0016–0.0035 / 15–25s，合计 <$0.04 |
| **真实模型评测**（2026-12-02） | `scripts/eval_real_llm.py`：Precision/Recall/F1 **100%**、构建 100%、pass@k 100%、$0.0105 / 63,368 tokens（run `0fbb5e62…`） |
| **常见场景矩阵**（2026-12-02） | `fixtures/scenarios/{react,vue,spring}-common` + 12 个场景用例：JSX 文本/属性/三元/整句插值/模板字符串/module/class、Vue Options API/module、Spring Validation/String.format 等；真实模型全部验证 |
| **真实模型触发的引擎加固** | tool_calls wire format、并行工具调用、上下文 tool 配对裁剪、规划 nudge/兜底、臆造占位符消毒、JSX 文本+表达式合并、React scope + i18n 实例、plan glob/ignore 护栏、alt 可访问性文案、占位符命名、DeepSeek V4.1 定价 |

### 尚未实现 / 已知边界（如实标注，2026-12-02 更新）

| 项 | 现状 |
| :--- | :--- |
| GitLab/GitHub **真实账号**验证 | clone/MR API 已实现并被 mock 测试覆盖；尚未用真实 token/仓库联调（无凭据） |
| `tsc` / `mvn` 真实编译校验 | 目前用 AST 重解析做语法校验，未接入真实编译器（需要 Node/Maven 沙箱） |
| LLM-as-Judge 语义评分 | `judge_score` 字段保留但恒为 0；当前只有规则化指标与术语命中 |
| Web 评测接口固定 mock | 防误烧 token；真实模型评测走显式 `scripts/eval_real_llm.py`（结果同样落库并显示在看板） |
| Mock LLM 译文质量 | mock 逐词词典翻译（「参 数 校 验」这类空格），只用于离线链路/评测回归；真实模型已验证正常 |
| 大型仓库规模验证 | scenarios 是小而全的场景矩阵；大仓（数千文件）的分片吞吐/成本曲线需用真实项目继续验证 |
| 简历口径数据 | 三套 demo + 三套 scenarios 的评测数据已可复现；「20+ 项目 / 提效 90%」仍需真实业务数据支撑 |

### 已修复的观测 / 静默缺陷
- classify / translate 的模型调用原先**未包在 tracer span 内**，导致 Trace 瀑布里只有 stage 没有 llm、任务 Token/成本恒为 0。现已按批次记录 `llm.classify` / `llm.translate` span（含模型名、耗时、token、成本），并在 classify / translate / 审批三个时点刷写任务聚合，等待审批时即可看到真实花费。
- **时间戳时区混用**（2026-12-02 修复）：`created_at/updated_at` 走 MySQL `NOW()`（本地 +8），`started_at/finished_at/resolved_at` 走 `datetime.utcnow()`（UTC），同一行差 8 小时。统一改为 naive 本地 `datetime.now()`，并对旧数据做一次性 +8h 修复（条件：差值 400–560 分钟）。
- **绝对路径触发 skip-dir 误伤**（2026-12-02 修复）：scanner/planning 原先把**绝对路径的每一段**与 `SKIP_DIRS`（out/build/dist/public/.venv…）比较，checkout 目录名命中时整仓返回 0 候选。已改为仅比较 **repo-relative** 路径，并补 5 个回归测试。
- **真实模型暴露的 14 个缺陷**（2026-12-02，逐条见 [docs/real-model-baseline.md](./docs/real-model-baseline.md) §四）：tool_calls 协议不兼容、并行工具调用只回一条、上下文裁剪制造孤立 tool 消息、规划无限探索、模型臆造占位符、JSX 相邻文本+表达式被拆 key、React module/class 无法用 hook、plan glob include 失效、plan 误 ignore 源码目录、alt 被排除、占位符命名、agent_steps 懒加载崩溃、CLI 与工作流不一致、DeepSeek 定价过时。

### 已知工程约定

- 纯 `.ts/.js` 模块只在「应用导出了 i18n 实例」时才改写，这是**有意为之的保守降级**：不猜测不存在的绑定。
- `task_batches` 的唯一键是 `(task_id, stage, batch_no)`；重试时复用行而非重建，否则会撞唯一索引（已修复并有测试守住）。
- 审批恢复走的是**全新 workflow 实例**，所有内存状态必须能从 checkpoint + 语言包 + 源仓库重新推导；新增字段时要同步加进 `_restore_from_checkpoint`。
