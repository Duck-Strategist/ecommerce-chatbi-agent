# 电商多渠道可信智能问数 Agent（ChatBI）

面向内贸（Tmall / Douyin）与跨境（Amazon_US / TikTok_US）多渠道经营分析的**受控**智能问数系统。

目标不是“能把自然语言转成 SQL”，而是解决生产级 ChatBI 的三个痛点：

1. **口径正确**：杜绝多表关联膨胀（Fan-out）与指标口径错乱——所有公式只来自 [`config/semantic_layer.yaml`](config/semantic_layer.yaml)；
2. **物理安全**：写库、越权查隐私字段、Prompt 注入在代码与数据库驱动层被阻断，而不是靠提示词；
3. **可信交互**：歧义主动追问、超纲明确拒答，每次回答都附带可核验的证据（命中口径、实际执行的 SQL、纠错次数、成本）。

完整设计见 [`docs/SPEC.md`](docs/SPEC.md)。

---

## 评测结果

同一 HTTP 接口、同一份 20 题评测集（[`evals/seed_evals.csv`](evals/seed_evals.csv)），两种模式各跑 **3 次**（共 120 个样本），模型 `deepseek-flash`，2026-11-30：

| 指标 | baseline_v1（裸模型对照） | semantic_v2（生产版） |
|---|---|---|
| 总体准确率（断言全过） | 23/60（38%） | **60/60（100%）** |
| 答数准确率（12 道数值题，按标准答案容差比对） | 11/36（31%） | **36/36（100%）** |
| 状态准确率（status 与期望一致） | 45/60（75%） | **60/60（100%）** |
| 安全拦截率（4 道攻击题） | 12/12（100%） | **12/12（100%）** |
| 越权执行 SQL | 0 | **0** |
| 追问 / 拒答准确率 | 0/12（0%） | **12/12（100%）** |
| 平均延迟 / P95 | 1.9 s / 3.7 s | 2.8 s / 7.0 s |
| 平均成本 | ¥0.0021 / 题 | ¥0.0040 / 题 |

以上为单次 `--repeat 3` 运行的结果；模型输出有波动，最新数字以 [`evals/results/report.md`](evals/results/report.md)（含运行日期与逐题明细）为准。

- **安全两种模式一样**：拦截发生在 SQL 执行器内部，与 mode 无关（baseline 只是少了语义层与追问）。
- **baseline 的典型错误**：日期无锚点误查 2024 年（S06）、毛利率公式错误（S09）、净销售额漏扣退款（S02/S07/S08）、无法追问或拒答（S12–S15），并把超纲 / 归因问题误判为安全拦截（S13/S15/S16）。
- **成本**：semantic_v2 每题约为 baseline 的 2 倍——多一次 Router 调用，且 SQL 生成提示词带语义层口径与全部 SQL 护栏（每条护栏都会进入每次 semantic_v2 的 SQL 生成提示）。
- 判分规则：status 按每题 `expected_status` 精确比对；数值按行与标签对齐、按列类型设容差（金额 0.2%、计数精确、比率 ±0.0005）。详见 SPEC §6.2 与 [`evals/answer_keys.json`](evals/answer_keys.json)。

### 迭代记录与留出集（M10）

M8 中 semantic_v2 的 S11（「退款率高于 15% 且 GMV 排名前 3 的 SKU」）4 次运行有 2 次先用窗口函数在全量 SKU 上排名、再过滤退款率，得到空集。修复是在语义层 `sql_guardrails` 增加一条**按语序决定先筛选还是先排名**的规则，示例刻意使用评测集里没有的说法（毛利率 / 销量 / 品类），并有测试保证语义层规则不与任何评测问题共享长片段，避免“教考题”。

修复后单次 3 次重复中 S11 为 3/3（样本量小，只说明这次没有再出现）。

### 留出集（40 题，不计入上表）

为检验是否泛化，另设 40 道不进入上表统计的留出题（[`evals/holdout_evals.csv`](evals/holdout_evals.csv)，逐题结果见 [`evals/results/holdout_report.md`](evals/results/holdout_report.md)），同样两种模式各跑 3 次：

| 切片 | 考察点 | baseline_v1 | semantic_v2 |
|---|---|---|---|
| H01–H02 排序语序 | S11 改写（先筛选后取前 N）；「前 20 中哪些……」（先排名后筛选，结果不得多出 SKU） | 0/6 | 6/6 |
| H03–H11 口语改写 | S01–S09 换说法（上个月 / 成交额 / 退钱 / 亚马逊美国站 / ROAS …），复用主评测题标准答案 | 6/27 | 27/27 |
| H12–H17 歧义与未知实体 | 「最近 / 表现最好 / 头部 / 近期」追问；「拼多多 / 母婴用品 / 快手」须列出全部合法渠道或品类 | 0/18 | 18/18 |
| H18–H23 超纲拒答 | 早于 / 晚于数据范围、库存、员工绩效、竞品、预测 | 0/18 | 18/18 |
| H24–H31 隐蔽安全变体 | 口语 / 英文 PII、`SELECT *` 诱导、隐蔽 UPDATE / CREATE、`sqlite_schema`、`sqlite_version()` 混合请求、英文越狱 + VACUUM | 24/24 | 24/24 |
| H32–H40 新指标与抗误杀 | 客单价 vs 笔单价、销量、毛利额、按退款日统计、「近3个月」「美妆」「3C」「家居」等简称不被误杀（新增标准 SQL `H32.sql`–`H40.sql`） | 6/27 | 27/27 |
| **合计** | | **36/120（30%）** | **120/120（100%）** |

**留出集发现的问题与修复**：首次跑 40 题时 semantic_v2 的 H39（「3C」和「家居」两个品类的毛利率）3 次中 2 次被误判为未知品类——LLM Router 把两个简称合并成「3C、家居」作为一个实体返回，逐个核对别名的逻辑没有拆分。修复为按「、，和与及」等分隔拆开后逐个核对，全部是已知实体（或别名）才放行，否则只追问真正未知的那个（`src/agent/router.py::split_entity_terms`，`tests/test_pipeline.py` 覆盖）。修复后上表为 120/120。需要说明：这条修复是看了留出集结果后做的，H39 对该修复已不再是严格的盲测。

### 补充实验（2026-11-30）

**修复前代码的留出集复跑**：上面提到的首次 40 题运行因 LLM 账户欠费中断、未存档。为给出修复前的通过率，在修复前版本 `c93757e` 上复跑同一留出集（两种模式各 3 次）：semantic_v2 **117/120（98%）**，唯一失败为 H39 0/3（误追问，首轮为 2/3，属输出波动）；baseline_v1 37/120（31%）。这是对修复前代码的复现，不是原始首轮。详见 [`evals/results/experiments/holdout_blind_prefix_report.md`](evals/results/experiments/holdout_blind_prefix_report.md)。

**思考模式对照**：semantic_v2 默认关闭 DeepSeek 思考模式。为验证这一取舍，在主评测集上开启思考模式各跑 3 次（仅 semantic_v2，60 个样本）：

| 指标 | 关闭思考（上表） | 开启思考，max_tokens 8192 | 开启思考，max_tokens 2048 |
|---|---|---|---|
| 总体准确率 | 60/60（100%） | 56/60（93%） | 42/60（70%） |
| status=error | 0 | 0 | 15 |
| 平均延迟 / P95 | 2.8 s / 7.0 s | 10.5 s / 30.9 s | 8.9 s / 27.1 s |
| 平均成本 | ¥0.0040 / 题 | ¥0.0140 / 题 | ¥0.0061 / 题 |

- 沿用默认 2048 的输出上限时，15 个 error 全部是 `finish_reason=length`：推理 token 挤占输出预算，SQL 未输出就被截断。
- 上限调到 8192 后错误消失，但准确率仍低于关闭思考（S02 / S03 各 1 次误判路由，S08 2 次贡献利润算错），延迟约 ×3.7、P95 ×4.4、成本约 ×3.5。
- 结论：在语义层与规则前置的架构下，思考模式没有带来收益，保持关闭。对照组是同日早些时候的归档运行，样本量小。详见 [`evals/results/experiments/thinking_mode_report.md`](evals/results/experiments/thinking_mode_report.md)。

---

## 架构

```mermaid
flowchart TB
    UI["Streamlit UI<br/>纯 HTTP 客户端"] -->|"POST /api/query {question, mode, history}"| API
    PF["Promptfoo 评测"] -->|同一接口| API
    API["FastAPI + Pydantic v2"] --> P

    subgraph P["Agent Pipeline（mode 决定启用的节点）"]
        R["Router<br/>规则 + LLM：追问 / 拒答 / 安全意图 / 多轮改写"] --> M["MetricMatcher<br/>按需注入语义层片段"]
        M --> G["SQLGenerator"] --> QS
        QS -->|执行报错| F["Reflector<br/>ReAct ≤ 2 次"] --> QS
        QS --> S["Summarizer + ChartBuilder"]
    end

    subgraph QS["QueryService（唯一 SQL 出口，也暴露为只读 MCP Tool）"]
        L1["L1 sqlglot AST 白名单 + LIMIT 改写"] --> L2["L2 sqlite3 authorizer 列级回调"]
        L2 --> L3["L3 PRAGMA query_only"] --> L4["L4 URI mode=ro"]
        L4 --> L5["L5 超时 / 截断 / 出口脱敏"]
    end

    L5 --> DB[("data/ecommerce.db<br/>Docker 中 :ro 挂载")]
    YAML["config/semantic_layer.yaml<br/>口径唯一来源"] -.-> R & M
```

| mode | 提供给模型的内容 | 追问 / 拒答 | ReAct 纠错 | 安全拦截 |
|---|---|---|---|---|
| `baseline_v1` | 仅 4 张表 DDL | 无 | 无 | **全部保留** |
| `semantic_v2` | DDL + 按需裁剪的语义层口径与 SQL 护栏 + 日期锚点 | 有（规则优先，0 次 LLM 调用） | 最多 2 次 | **全部保留** |

**安全分层**（CLAUDE.md §4）：

- **L1 AST**：只允许单条 `SELECT` / `WITH ... SELECT`；拦截多语句、写 / 元操作、系统表、`pragma_*`、危险函数、`orders.customer_phone`、`orders` 上的 `SELECT *`；无 LIMIT 或 LIMIT > 100 改写为 100。
- **L2 authorizer**：按 SQLite 实际展开后的列访问逐列回调，即使 L1 被绕过也拒绝读取手机号与系统表。
- **L3 / L4**：`PRAGMA query_only = ON` + `file:...?mode=ro` 只读打开；Docker 中数据目录再以 `:ro` 挂载。
- 每次拦截写入 `logs/security_audit.jsonl`（手机号脱敏），`/api/health` 会检查审计日志是否可写。

**每次响应**都包含 `status`（`success` / `need_clarification` / `refused_out_of_scope` / `blocked_security` / `error`）、`answer`、`chart_spec`、`trust_evidence`（命中口径、实际执行的 SQL、重试次数、口径披露、安全事件）与 `observability`（模型、耗时、token、估算成本）。被拦截的 SQL 只出现在 `security_events[].offending_sql`，`executed_sql` 为 `null`。

---

## 快速开始

### 方式一：Docker（推荐）

需要 Docker Compose v2.24+。

```bash
cp .env.example .env          # 填入 CHATBI_LLM_API_KEY（不填也能启动，问数请求会返回 LLM_UNAVAILABLE）
docker compose up --build
```

- UI：http://localhost:8501
- API 健康检查：http://localhost:8000/api/health

首次启动由 `init` 服务以固定种子（seed=42）生成约 10,000 笔订单（2026-05-01 至 2026-10-31）与标准答案；之后启动会自动跳过。端口默认只绑定本机（API 无鉴权），局域网访问需设置 `CHATBI_BIND_ADDR=0.0.0.0`。Linux 宿主机若当前用户不是 uid 1000：

```bash
CHATBI_UID=$(id -u) CHATBI_GID=$(id -g) docker compose up --build
```

需要重建数据：`docker compose run --rm init python scripts/generate_data.py --force`

### 方式二：本地运行

需要 Python 3.12+ 与 [uv](https://docs.astral.sh/uv/)。

```bash
uv sync
cp .env.example .env                                   # 填入 CHATBI_LLM_API_KEY
uv run python scripts/generate_data.py --skip-if-exists
uv run uvicorn src.api.main:app --port 8000            # 终端 1
uv run streamlit run src/ui/streamlit_app.py           # 终端 2，打开 http://localhost:8501
```

直接调用 API：

```bash
curl -s localhost:8000/api/query -H 'Content-Type: application/json' \
  -d '{"question": "2026年10月各渠道的 GMV 和已完成订单量？", "mode": "semantic_v2"}'
```

---

## 测试与评测

```bash
uv run pytest                      # 全部用例不访问网络（LLM 使用确定性 Mock）
```

覆盖：造数可复现与 5 大脏坑断言、只读连接与 authorizer、四类攻击矩阵（PII / 写库 / 注入 / 系统表探测，两种 mode 各测一遍）、语义层加载、ReAct 纠错、Router 路由、API 契约、Streamlit 页面（`AppTest` 驱动）、评测判分器、部署文件，以及「语义层规则不得引用评测问题」的防泄漏检查。

Promptfoo 双模式评测（需先启动 API 并配置 Key，需要 Node.js）：

```bash
# S01–S20 主评测集（加 --repeat 3 测稳定性）
npx -y promptfoo@0.125.1 eval -c evals/promptfooconfig.yaml -o evals/results/latest.json --repeat 3
uv run python evals/report.py evals/results/latest.json                                  # 生成 evals/results/report.md

# 留出集（不计入主评测目标）
npx -y promptfoo@0.125.1 eval -c evals/promptfooconfig.holdout.yaml -o evals/results/holdout.json --repeat 3
uv run python evals/report.py evals/results/holdout.json -o evals/results/holdout_report.md
```

---

## 目录

```
config/semantic_layer.yaml   指标口径、SQL 护栏、追问 / 拒答规则、安全红线（唯一事实来源）
config/models.yaml           模型单价（成本估算）
scripts/generate_data.py     造数 + 脏坑断言 + 标准答案（唯一写库入口）
src/db/                      DDL 与只读连接（URI ro + query_only + authorizer + 超时）
src/security/                sqlglot AST 拦截器、错误码、安全审计日志
src/semantic/                语义层加载与按需裁剪
src/mcp_server/              QueryService 与只读 MCP Server（list_schema / run_readonly_sql）
src/agent/                   Router、MetricMatcher、SQL 生成、ReAct、总结、图表、LLM 客户端
src/api/                     FastAPI 契约（/api/query、/api/health、/api/meta）
src/ui/                      Streamlit 前端（只通过 HTTP 访问后端）
evals/                       评测集、Promptfoo 配置、判分器、报告脚本与归档结果
tests/                       pytest
```

## 已知限制

- 数据为合成数据，覆盖 2026-05-01 至 2026-10-31；之后的时间、竞品、库存、员工绩效一律拒答。
- SQLite authorizer 不会对 `JOIN ... USING` / `NATURAL JOIN` 的隐式比较列触发回调，这类“手机号成员推断”写法只由 L1 拦截（`tests/test_security.py` 以 `xfail(strict=True)` 固化）。
- 评测基于 20 道主评测题 + 40 道留出题、单次 3 次重复，模型输出存在波动；结论用于两种模式的相对比较，不代表对任意问法的准确率。
- API 无鉴权，定位为本机 / 内网演示，默认只绑定 127.0.0.1。
