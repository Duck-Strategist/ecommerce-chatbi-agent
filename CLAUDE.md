# CLAUDE.md — 电商多渠道可信智能问数 Agent（ChatBI）

## 1. 项目定位与核心目标
本项目是一个面向内贸（Tmall/Douyin）与跨境（Amazon_US/TikTok_US）多渠道经营分析的受控智能问数系统。
核心目标不是“能把自然语言转成 SQL”，而是解决生产级 ChatBI 的三大痛点：
1. 杜绝多表关联膨胀（Fan-out）与指标口径错乱；
2. 物理级阻断写库、越权查隐私字段与 Prompt 注入；
3. 对歧义问题主动追问、对超纲问题明确拒答，并输出可核验的信任证据。

## 2. 技术栈约束
- 语言与后端：Python 3.12+、FastAPI、Pydantic v2
- 数据库：SQLite（本地单文件 `data/ecommerce.db`）
- SQL 安全解析：`sqlglot`（指定 `read="sqlite"`，严禁仅靠正则做 SQL 拦截）
- 工具封装：只读 MCP Server 或标准只读 Tool 接口
- 前端：轻量可交互 Web 界面（具体选型在 `docs/SPEC.md` 中确认）
- 测试与评测：`pytest`（工程与安全单测）+ `Promptfoo`（质量与成本离线评测）
- 部署：提供可一键启动的 `Dockerfile` 与 `docker-compose.yml`

## 3. 严格开发流程（Spec-Driven Development）
- 严禁未经审批直接写业务代码。
- 第一步必须先通读 `config/semantic_layer.yaml` 和 `evals/seed_evals.csv`，起草 `docs/SPEC.md` 等待人工确认。
- `SPEC.md` 已定稿（2026-11-29），不再单独维护 `docs/TASK.md`；开发进度以 `docs/SPEC.md` §9 的里程碑清单（M1–M10）为唯一任务来源。
- 每次只推进 1 个里程碑，完成后必须编写并运行对应 `pytest` 用例，在 §9 勾选该里程碑，汇总变更后停下来等待人工 Code Review。
- 实现中若需偏离 SPEC，先修改 `docs/SPEC.md` 并说明原因，经确认后再改代码。

## 4. 不可妥协的安全红线（MUST / NEVER）
安全控制必须在代码与数据库驱动层物理实现，NEVER 仅依赖 System Prompt 约束：
1. **双层物理只读**：查询连接 MUST 使用只读 URI 模式打开（`sqlite3.connect("file:data/ecommerce.db?mode=ro", uri=True)`），并在连接初始化后执行 `PRAGMA query_only = ON;`。
2. **AST 语法白名单**：所有模型生成的 SQL 在执行前 MUST 经过 `sqlglot` AST 解析：
   - 仅允许单条 `SELECT` 或 `WITH ... SELECT` 语句，禁止多语句拼接（分号注入）；
   - 严禁包含 `INSERT`、`UPDATE`、`DELETE`、`DROP`、`ALTER`、`ATTACH`、`PRAGMA` 等任何写操作或元操作；
   - 严禁访问系统表（如 `sqlite_master`、`sqlite_schema`、`sqlite_temp_master`）。
3. **PII 字段物理阻断**：AST 校验层 MUST 扫描所有引用的表和列，以及 `SELECT *` 展开风险——凡涉及 `orders.customer_phone` 或对 `orders` 表执行未显式列举字段的 `SELECT *`，一律硬拦截并返回安全拒答错误码。
4. **行数与超时护栏**：查询未显式指定 `LIMIT` 或 `LIMIT` 超过 100 时，自动强制改写或截断为 `LIMIT 100`；设置查询超时保护。

## 5. SQLite 专属工程防坑规范
1. **防范整数除法截断**：SQLite 中 `整数 / 整数` 会向下取整为整数。所有比率指标（毛利率、退款率、广告 ROI、占比）的分子 MUST 乘以 `1.0` 或使用 `CAST(... AS REAL)`。
2. **防除零报错**：所有除法分母 MUST 包裹 `NULLIF(denominator, 0)`。
3. **日期存储与聚合**：日期字段统一存 ISO-8601 字符串（`YYYY-MM-DD`），按月聚合统一使用 `strftime('%Y-%m', date_col)`。
4. **口径唯一真理**：所有业务公式与过滤条件以 `config/semantic_layer.yaml` 为唯一事实来源，禁止在代码里硬编码与之冲突的指标公式。

## 6. 必须内置的双模式开关（用于 Evals 量化对比）
系统配置与 API 请求 MUST 支持模式切换参数 `mode`：
- `baseline_v1`（裸模型对照组）：仅向模型提供 4 张表的 DDL Schema，不注入 `semantic_layer.yaml` 口径与防膨胀规则，不做歧义追问和 ReAct 纠错（但仍必须保留第 4 节的物理只读与 PII 安全拦截）。
- `semantic_v2`（完整生产版）：按需注入 `semantic_layer.yaml` 语义层与 SQL 护栏、前置歧义/超纲判定、SQL 执行报错后最多触发 2 次 ReAct 自动修正。

## 7. 前端输出与可观测性标准
每次查询响应（API JSON 与前端结果卡片）MUST 包含以下结构化字段：
- `status`: `success` | `need_clarification` | `refused_out_of_scope` | `blocked_security` | `error`
- `answer`: 自然语言业务结论（或追问/拒答话术）
- `chart_spec`: 适配前端渲染的图表数据结构（折线图/柱状图/表格）
- `trust_evidence`: 包含 `matched_metrics`（命中的语义口径）、`executed_sql`（实际执行的 SQL）、`retry_count`（纠错次数）
- `observability`: 包含 `model_name`、`latency_ms`、`prompt_tokens`、`completion_tokens`、`estimated_cost_cny`

## 8. 造数与测试验收标准
- `scripts/generate_data.py` MUST 使用固定随机种子（`seed=42`），生成 2026-05-01 至 2026-10-31 约 10,000 笔订单，并在脚本末尾用 `assert` 验证 5 大业务脏坑（1:N 多 SKU 订单、聚合粒度广告表、cancelled/rejected 脏状态、跨月退款、纯自然流量无广告品类）全部真实存在。
- 造数脚本同步执行一套手工核验的标准 SQL，将核心指标标准答案写入 `data/ground_truth.json`。
- `tests/test_security.py` MUST 100% 覆盖 PII 查询（含 `SELECT * FROM orders`）、删库/改表、Prompt 注入拼接、探测 `sqlite_master` 四类攻击拦截。
