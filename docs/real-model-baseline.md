# 真实模型（DeepSeek）接入验证与基线数据

> 日期：2026-12-02
> 模型：`deepseek-chat`（DeepSeek-V4.1-Flash 非思考别名，官方文档 2026-12 定价：输入 $0.15 / 输出 $0.60 / 缓存命中 $0.003 每百万 tokens，峰时 2x）
> 端点：`https://api.deepseek.com/v1`（OpenAI 兼容协议）
> 运行环境：本机 MySQL 主库 + mock 关闭，`backend/.env` 切换为 `LLM_PROVIDER=openai`
> 结论：**三套 demo 与三套场景 fixture 全部真实模型跑通，M4 评测 F1 = 1.00 / 构建 100% / pass@k 100%**；全部任务 + 评测合计成本约 **$0.026**。

---

## 一、真实任务结果

每行 = 一次真实 DeepSeek 任务（扫描 → ReAct 规划 → 语义判定 → 确定性改写 → 翻译 → 校验 → 人工审批 → 推送，全部 SUCCEEDED）：

| fixture | 框架 | 候选 | 文件 | Tokens（in+out） | 成本 | 校验 | 结果 |
| :--- | :--- | ---: | ---: | ---: | ---: | :--- | :--- |
| demo-react-ts | React | 39 | 4 | 25,031 | $0.003223 | 通过 | SUCCEEDED |
| demo-vue3 | Vue 3 | 41 | 5 | 20,675 | $0.003492 | 通过 | SUCCEEDED |
| demo-springboot | Spring Boot | 27 | 5 | 19,296 | $0.003124 | 通过 | SUCCEEDED |
| scenarios/react-common | React | 24 | 4 | 14,018 | $0.002502 | 通过 | SUCCEEDED |
| scenarios/vue-common | Vue 3 | 16 | 3 | 13,020 | $0.001584 | 通过 | SUCCEEDED |
| scenarios/spring-common | Spring Boot | 16 | 3 | 12,821 | $0.002019 | 通过 | SUCCEEDED |

任务阶段表现：
- **PLAN**：ReAct 真实执行（`agent_steps` 有数据），自动读取 package.json / 配置 / 代表性组件，加载对应 Framework Skill；不会读全仓库。
- **CLASSIFY / TRANSLATE**：JSON schema 稳定；未出现解析失败重试；占位符 100% 保留。
- **VERIFY**：全部 0 syntax / 0 missing key / 0 placeholder mismatch / 0 residual CJK。
- **Trace**：`llm.plan / llm.classify / llm.translate` span 均带真实 token / 成本。

译文质量示例（React 场景）：

| 源文案 | DeepSeek 译文 |
| :--- | :--- |
| 共 {{count}} 条记录 | {{count}} records in total |
| 欢迎 {{user_name}} | Welcome, {{user_name}} |
| 暂无数据 | No data |
| 保存成功 | Saved successfully |
| 用户名长度必须在2到20之间 | Username length must be between 2 and 20 characters |
| 共 {{0}} 名用户 | {{0}} users in total |

---

## 二、M4 评测（真实模型）

命令（REST API 默认固定 mock 防误烧 token，真实评测走显式脚本）：

`bash
cd backend
uv run python scripts/eval_real_llm.py --k 1 --run-name real-deepseek-baseline
`

结果（run_id `0fbb5e6280294c80b91b0cbf715c4d59`）：

| 指标 | 值 |
| :--- | ---: |
| Precision | **1.000** |
| Recall | **1.000** |
| F1 | **1.000** |
| 误改率（FPR） | 0.000 |
| 构建通过率 | **100%** |
| 占位符一致率 | **100%** |
| 术语命中率 | 87.8% |
| 严格通过率（passed） | **100%** |
| pass@k（k=1） | 100% |
| Tokens / 成本 | 63,368 / **$0.010528** |
| 总耗时 | 41.9 s |

对照 mock 基线（M4 默认离线模式）：Agent F1 99.3% / 构建 100% / $0.026；Rule-only F1 89.1% / 构建 0%。真实模型在误改率与严格通过率上更好，成本约为 mock 的 40%。

---

## 三、场景覆盖清单（真实模型已验证）

`fixtures/scenarios/` 下三套小型工程，覆盖日常开发最常遇到的 i18n 改造点：

### React（`react-common`）

| 场景 | 覆盖 |
| :--- | :--- |
| JSX 文本节点 | `<h2>用户列表</h2>` |
| JSX 文案属性 | `placeholder / title / aria-label / alt`（alt 是可访问性文案，已纳入） |
| JSX 表达式内字符串 | `{loading ? "加载中" : "加载完成"}`、三元表达式 |
| **文本 + 表达式整句** | `共 {count} 条记录` 合并为一个 key + `{{count}}` 占位符 |
| 模板字符串 | ``欢迎 ${user.name}``、`共 ${count + 1} 条`（复杂表达式） |
| 已有 i18n 的组件 | 不重复注入 hook / import |
| **模块级常量** | 通过 `i18n.t()`（自动探测 `src/i18n.ts` 导出实例） |
| **class 组件** | 通过 `i18n.t()`（hook 不可用） |
| 无实例时降级 | 跳过并报告，不生成未定义引用 |
| 负样本 | console.log、注释、测试文件、className、data-testid、htmlFor |

### Vue（`vue-common`）

| 场景 | 覆盖 |
| :--- | :--- |
| 模板文本 / mustache 字符串 | `{{ dark ? "深色模式" : "浅色模式" }}` |
| 模板插值整句 | `共 {{ count }} 条记录`（一个 key + count 参数） |
| 静态属性 | `placeholder / title` → `:placeholder="$t(...)"` |
| **Options API** | data / methods 中的文案 → `this.$t(...)` |
| **纯 .ts/.js 模块** | `utils/messages.ts` → `i18n.global.t(...)` + 实例 import 探测 |
| script setup 模板字符串 | ``已加载 ${count.value} 条`` |
| 负样本 | 模板注释、console.log、测试文件、class 名 |

### Spring Boot（`spring-common`）

| 场景 | 覆盖 |
| :--- | :--- |
| Controller 返回 / 异常文案 | `I18nUtils.getMessage(...)` |
| Service 业务文案 | `I18nUtils.getMessage(...)` |
| **Bean Validation** | `@NotBlank/@Size/@Email/@Pattern(message=...)` → `message = "{key}"` + `ValidationMessages_*.properties` |
| **String.format** | `String.format("共 %d 条记录", n)` → `getMessage(key, n)` + `{{0}}` 占位符 |
| 双 bundle | `messages_*.properties` 与 `ValidationMessages_*.properties` 分开维护，已有文案保留 |
| 负样本 | 日志、SQL/正则、注释、注解文档、内部状态码 |

---

## 四、真实模型测试中发现并修复的缺陷（本轮）

1. **agent_steps 懒加载崩溃**（`MissingGreenlet`）：`_record_step` 读取 `task.steps` 触发 async 懒加载；改用实例内计数器。
2. **tool_calls 协议不兼容**：assistant 消息里的 tool_calls 缺少 `id/type/function` 且 arguments 是 dict；DeepSeek 返回 422。改为标准 OpenAI wire format（arguments 序列化为 JSON string）。
3. **并行 tool calls 只回应了一个**：模型一次返回多个工具调用时只追加一条 tool 消息，DeepSeek 报 "insufficient tool messages"。改为逐个执行并逐条回复 `tool_call_id`。
4. **上下文裁剪切断 tool 对**：按消息条数裁剪可能留下没有前置 assistant 的 tool 消息；改为按完整 round 裁剪 + 丢弃孤立 tool 消息。
5. **规划无限探索**：Vue demo 规划调用 10 轮仍未 finish；加入中段强制 nudge（"STOP exploring, call finish_plan now"）+ 迭代上限 + **确定性 plan 兜底**，不再让整个任务失败。
6. **模型臆造占位符**：对 "欢迎回来，{user.name}" 文本节点返回 `{{user.name}}`，生成非法对象 key。分类结果按扫描器占位符白名单消毒；`args_for` 丢弃非法标识符/无来源表达式。
7. **JSX 相邻文本+表达式被拆成两个 key**：`共 {count} 条记录` 现在合并为单条 `jsx_interpolated` 候选（一个 key + 参数）。
8. **React 模块级/class 组件无法用 hook**：新增 scope 检测（component/class/module）+ i18next 实例探测；无实例时安全跳过而不是生成未定义 `t`。
9. **Planner 的 include 使用 glob 不生效**：`src/components/**/*.vue` 原被当作前缀匹配，导致整仓只扫到 2 条；改为 path-aware glob（`**` 跨目录、`**/` 匹配零层）。
10. **Planner 随意 ignore 源码目录**：模型曾把 `src/utils/**` 加入 ignore，漏掉全部用户文案；新增 ignore 安全护栏（只允许构建/测试/locale/入口类）并对 React/Vue 自动追加模块扩展名扫描。
11. **alt 属性被误判为非文案**：`img alt` 是可访问性用户文案，已从排除列表移除。
12. **占位符命名难看**：`count + 1 → count___1` 改为清洗后的 `count_1`。
13. **DeepSeek 定价过时**：更新为 V4.1 官方 off-peak 价格 + 峰时 2x 计算（`price_for`）。
14. **CLI 与工作流行为对齐**：CLI 同样支持 React module/class 跳过与 i18n 实例；测试 10 个用例保持全绿。

---

## 五、成本汇总

| 项目 | 成本 |
| :--- | ---: |
| 6 次真实改造任务（2 demo + 3 场景 + 1 spring demo） | ~$0.0159 |
| 真实模型评测（3 fixture × 1 trial） | $0.0105 |
| 失败重试/调试（规划探索等） | ~$0.010 |
| **合计** | **< $0.04** |

`deepseek-chat` 价格低、JSON/工具调用稳定，适合作为默认 provider；若要更高语义质量可切 `deepseek-v4-pro`（约 4.4x 输入 / 3.3x 输出价格）。
