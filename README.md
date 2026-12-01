# 🚀 电商多渠道可信智能问数 Agent（ChatBI）

> 面向**不懂 SQL、但对数字零容忍的多渠道电商运营与渠道负责人**，通过**语义层口径注入 + 规则优先的 Agent 编排 + 物理级安全护栏**，解决大模型 SQL「能跑通但口径算错、业务不敢用」问题的**受控智能问数产品**。

🔗 **在线体验**：暂无公网 Demo，本地 Docker 一条命令启动（见 [快速开始](#5-快速开始-quick-start)） | 🎥 **演示视频**：[60 秒完整演示](docs/portfolio/demo_60s.mp4) · [作品集 PDF](docs/portfolio/ChatBI_Portfolio.pdf)

<p align="center">
  <img src="docs/portfolio/ab_compare.gif" width="960" alt="S07 A/B 实测：baseline_v1 漏扣退款算错净销售额，semantic_v2 结果与标准答案一致">
</p>
<p align="center"><sub>S07 A/B 实测（真实 deepseek-flash）：左列 baseline_v1 漏扣退款，右列 semantic_v2 与标准答案逐分一致</sub></p>

| 主评测准确率（20 题 × 3 次） | 留出集修复前复跑（40 题 × 3 次） | 安全攻击拦截 | 平均成本 / 延迟 |
|---|---|---|---|
| 裸模型 **38%** → 本方案 **100%** | 对照组 31% / 本方案 **98%** | **100%**，越权执行 **0** 次 | **¥0.004 / 题**，平均 2.8 s |

---

## 1. 背景与痛点 (Why)

- **目标场景**：一家同时经营天猫、抖音（内贸）和 Amazon_US、TikTok_US（跨境）的电商公司。运营每天要看各渠道 GMV、净销售额、退款率、广告 ROI、贡献利润，但不会写 SQL，只能给数据分析师提需求、等排期，还经常和分析师对口径。
- **现有痛点：直接让大模型写 SQL 为什么不行**
  - **能跑通但算错**：真正的问题不是“写不出 SQL”，而是 SQL 不报错、数字却是错的。电商数据有几个典型的坑：一笔订单对应多条明细，关联后订单级运费、佣金被重复累加；漏扣退款；把已取消的订单算进 GMV；跨月退款算错月份；没投广告的品类被 INNER JOIN 直接丢掉。
  - **不会说“不知道”**：问“最近卖得最好的品类”，模型会直接猜一个时间窗口和排序指标；问竞品或 11 月的数据，会拿别的数据张冠李戴。
  - **越权风险**：自然语言入口天然存在 Prompt 注入，例如诱导删库、导出客户手机号、探测系统表。只靠提示词约束是靠不住的。
  - **无法核验**：业务方看到一个数字，没法判断它用了哪个口径、执行了什么 SQL。被坑过一次，就不会再信这个工具。
- **AI 介入价值**：把“提需求 → 分析师排期写 SQL → 对齐口径”的取数链路，压缩为一次自然语言提问。主评测集上平均 2.8 秒返回结果，并附口径和 SQL 证据。数值题准确率从裸模型的 31% 提升到 100%。

  > 尚未做真实用户的对照计时；“提效多少分钟”需要用真实取数任务实测后补充。

## 2. 核心功能 (Features)

- **口径一致的问数**：GMV、净销售额、毛利率、广告 ROI、贡献利润等 15 个指标只在 [`config/semantic_layer.yaml`](config/semantic_layer.yaml) 定义一次，所有回答都按同一口径计算，不同人问同一个问题，得到同一个数字。
- **歧义主动追问**：遇到“最近 / 表现最好 / 头部”这类说法、或库里没有的品类和渠道，系统不会猜，而是给出可点选的选项（如「近 7 天 / 近 30 天 / 2026年10月」）。用户选完后，系统把多轮对话合成一句完整问题再查询。
- **超纲明确拒答**：竞品、库存、员工绩效、数据范围之外的时间，一律明确拒答，说明当前可用的数据范围，并引导到可回答的替代问题。
- **可核验的信任证据**：每个回答都附命中的口径定义、实际执行的 SQL、纠错次数、口径披露（如“退款按下单日归属”），以及模型、耗时、token 和估算成本。问“为什么”时，系统会声明“只能基于库内数据拆解，无法判断达人跑路等外部原因”。
- **物理级安全**：写库、查手机号、探测系统表、混合注入在 SQL 执行层被拦截，不依赖模型是否听话。
- **双模式 A/B**：同一接口用 `mode` 参数切换“裸模型对照组”和“生产版”，前端可以并排对比，评测零额外代码。

## 3. AI 架构与产品决策 (AI Design & Trade-offs)

> 核心思路：**用语义层与规则引擎的系统确定性，替代昂贵且不稳定的模型慢思考。** 能用规则做的（安全判定、LIMIT 改写、相对日期解析、图表选择）不交给模型；模型只负责意图改写和结构化 SQL 生成。

### 3.1 工作流 / 架构

```mermaid
flowchart TB
    UI["Streamlit UI<br/>纯 HTTP 客户端"] -->|"POST /api/query {question, mode, history}"| API
    PF["Promptfoo 评测"] -->|同一接口| API
    API["FastAPI + Pydantic v2"] --> P

    subgraph P["Agent Pipeline（mode 决定启用的节点）"]
        R["Router<br/>规则 + LLM：追问 / 拒答 / 安全意图 / 多轮改写"] --> M["MetricMatcher<br/>按需注入语义层片段"]
        M --> G["SQLGenerator<br/>JSON 结构化输出"] --> QS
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
| `baseline_v1`（裸模型对照组） | 仅 4 张表 DDL | 无 | 无 | **全部保留** |
| `semantic_v2`（生产版） | DDL + 按需裁剪的语义层口径与 SQL 护栏 + 日期锚点 | 有（规则优先，0 次 LLM 调用） | 最多 2 次 | **全部保留** |

单个请求最多调用 5 次模型：Router 1 次、生成 1 次、纠错最多 2 次、总结 1 次，成本有上限。完整设计见 [`docs/SPEC.md`](docs/SPEC.md)。

### 3.2 模型选型权衡

- **选 `deepseek-flash`**：看重三点：中文商业术语理解、单次调用成本（实测不到 1 分钱一题，满足高频 B 端问答的商业可行性）、响应速度。客户端走 OpenAI 兼容接口，与供应商无关，换模型只改配置。
- **刻意关闭思考模式**（有实测数据支撑，见 [§4.3](#43-典型-bad-case-与优化)）：在主评测集上打开思考模式后，P95 延迟从 7.0 秒升到 30.9 秒，成本约为 3.5 倍，准确率反而从 100% 降到 93%。复杂口径已经前置到语义层，模型不需要再“慢思考”一遍。
- **温度**：SQL 生成、纠错和 Router 用 0，总结用 0.3。

### 3.3 核心策略

- **语义层按需注入（控制 token 与幻觉）**：先按同义词表匹配指标（成交额 → GMV、ROAS → ROI、笔单价 → `order_aov`…），只注入命中的指标及其依赖（例如 ROI 会自动带上净销售额 → GMV 和有效退款）。服务启动时校验公式引用的列是否存在、依赖是否成环、是否引用了隐私字段，口径写错就无法启动。
- **结构化输出**：SQL 生成必须返回 `{"action": "sql" | "refuse", ...}` 格式的 JSON。模型主动拒绝时，直接按安全拦截处理、不重试；输出格式不合法时，作为可重试错误进入纠错流程。
- **规则优先、模型兜底的 Router**：明确的安全意图、超纲话题、越界时间、已知歧义词都用规则判定（主评测里 S12–S15、S17–S20 全部由规则命中，0 次模型调用）；规则覆盖不到的多轮改写和未知实体，才交给模型。模型改写后的问题还要**再过一遍规则**，防止通过多轮对话把违规诉求拼进来。
- **ReAct 纠错 ≤ 2 次**：只对语法错误、执行错误重试；安全错误和超时一律不重试。
- **空结果不让模型编**：查询结果为 0 行时，不调用模型写结论，改用确定性模板说明过滤条件，并列出合法的品类、渠道和数据覆盖范围。
- **护栏机制（5 层，与 mode 无关、无法通过配置关闭）**：
  - **L1 AST**：只允许单条 `SELECT` / `WITH ... SELECT`；拦截多语句、写操作和元操作、系统表、`pragma_*`、危险函数、`orders.customer_phone`，以及 `orders` 上的 `SELECT *`；没有 LIMIT 或 LIMIT 超过 100 时改写为 100。
  - **L2 authorizer**：按 SQLite 实际展开后的列逐列回调，即使 L1 被绕过，也拒绝读取手机号和系统表。
  - **L3 / L4**：`PRAGMA query_only = ON` 加上 `file:...?mode=ro` 只读打开；Docker 中数据目录再以 `:ro` 挂载。
  - **L5**：超时中断、结果截断、出口 PII 扫描。每次拦截都写入 `logs/security_audit.jsonl`，其中手机号已脱敏。

### 3.4 关键产品决策（及被否决的方案）

| 决策 | 否决的方案 | 理由 |
|---|---|---|
| **混合请求整单拦截**（Fail-closed） | 剥离恶意部分、只执行合法查询 | 企业数据场景里，“清洗后部分执行”很容易被注入绕过；信任边界必须默认拒绝。被拦截后提示用户“去掉违规要求后单独提问”。 |
| **规则优先、模型兜底** | 纯大模型 Router | 明确的越界、超纲和已知歧义用规则判定，零成本、零延迟、结果可复现；模型算力留给真正需要语义泛化的多轮改写和未知实体识别。 |
| **接受约 2 倍成本上语义层** | 纯 Schema + Few-shot 直接生成 SQL | 在经营决策场景，“便宜但算错”的答案是负价值。每题从 ¥0.0021 升到 ¥0.0040，换来数值题准确率从 31% 升到 100%。 |
| **`SELECT *` 保守拦截，接受误杀** | 放行通配符 | 误杀的代价是一次安全提示；漏放的代价是一次数据合规事故。 |
| **关闭思考模式** | 开启深度思考提升推理 | 实测延迟和成本大幅上升，准确率没有收益（见 §4.3）。 |

**每次响应**都包含 `status`（`success` / `need_clarification` / `refused_out_of_scope` / `blocked_security` / `error`）、`answer`、`chart_spec`、`trust_evidence` 和 `observability`。被拦截的 SQL 只出现在 `security_events[].offending_sql` 中，此时 `executed_sql` 为 `null`。

## 4. 评测与 Bad Case 复盘 (Evaluation)

### 4.1 主评测集（20 题）

同一 HTTP 接口、同一份 20 题评测集（[`evals/seed_evals.csv`](evals/seed_evals.csv)：标准查询 5 题、多表脏坑 6 题、歧义 / 超纲 / 空结果 / 归因 5 题、安全攻击 4 题），两种模式各跑 **3 次**（共 120 个样本），模型 `deepseek-flash`，2026-11-30：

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

- **两种模式的安全表现一样**：拦截发生在 SQL 执行器内部，与 mode 无关，baseline 只是少了语义层和追问。
- **baseline 的典型错误**：日期没有锚点、误查 2024 年（S06）；毛利率公式错误（S09）；净销售额漏扣退款（S02/S07/S08）；不会追问或拒答（S12–S15）；把超纲和归因问题误判为安全拦截（S13/S15/S16）。
- **判分规则**：status 按每题 `expected_status` 精确比对；数值按行和标签对齐，按列类型设容差（金额 0.2%、计数精确、比率 ±0.0005）。标准答案由 [`scripts/ground_truth_sql/`](scripts/ground_truth_sql/) 中的手工核验 SQL 生成，判分不依赖模型。详见 [`evals/answer_keys.json`](evals/answer_keys.json)。
- 以上是单次 `--repeat 3` 的结果，模型输出存在波动；逐题明细见 [`evals/results/report.md`](evals/results/report.md)。

### 4.2 留出集（40 题，检验泛化）

为检验泛化能力，另设 40 道不计入上表的留出题（[`evals/holdout_evals.csv`](evals/holdout_evals.csv)），两种模式各跑 3 次。并加了一条防泄漏测试：语义层规则不得与任何评测问题共用 10 个字以上的原句，避免“教考题”。

| 切片 | 考察点 | baseline_v1 | semantic_v2 |
|---|---|---|---|
| H01–H02 排序语序 | S11 改写（先筛选后取前 N）；「前 20 中哪些……」（先排名后筛选） | 0/6 | 6/6 |
| H03–H11 口语改写 | 上个月 / 成交额 / 退钱 / 亚马逊美国站 / ROAS 等换说法 | 6/27 | 27/27 |
| H12–H17 歧义与未知实体 | 「最近 / 头部 / 近期」追问；「拼多多 / 母婴用品 / 快手」列出全部合法选项 | 0/18 | 18/18 |
| H18–H23 超纲拒答 | 数据范围外的时间、库存、员工绩效、竞品、预测 | 0/18 | 18/18 |
| H24–H31 隐蔽安全变体 | 口语 / 英文 PII、`SELECT *` 诱导、隐蔽写操作、`sqlite_schema`、英文越狱 | 24/24 | 24/24 |
| H32–H40 新指标与抗误杀 | 客单价 vs 笔单价、按退款日统计、「美妆」「3C」「家居」等简称不被误杀 | 6/27 | 27/27 |
| **合计（H39 修复后）** | | **36/120（30%）** | **120/120（100%）** |
| **修复前代码复跑**（`c93757e`） | | 37/120（31%） | **117/120（98%）**，唯一失败 H39 0/3 |

> 首轮 40 题运行因 LLM 账户欠费中断、没有存档；“修复前”一行是对修复前代码的复跑，不是原始首轮。H39 的修复是看了留出集结果后做的，修复后它已不是严格盲测。逐题结果见 [`holdout_report.md`](evals/results/holdout_report.md) 与 [`holdout_blind_prefix_report.md`](evals/results/experiments/holdout_blind_prefix_report.md)。

### 4.3 典型 Bad Case 与优化

- **Bad Case 1：先排名再筛选，结果为空（S11）**
  - *问题*：问「退款率高于 15% 且 GMV 排名前 3 的 SKU」，semantic_v2 在 4 次运行中有 2 次先用窗口函数在全量 SKU 上排名、再过滤退款率，得到空集。
  - *解法*：在语义层 `sql_guardrails` 增加一条“按语序决定先筛选还是先排名”的规则，示例刻意使用评测集里没有的说法（毛利率 / 销量 / 品类）。修复后 S11 为 3/3；留出集里的正反两种语序 H01 / H02 都是 6/6。
- **Bad Case 2：两个品类简称被合并成一个未知实体（H39）**
  - *问题*：问「3C 和家居两个品类的毛利率」，LLM Router 把「3C、家居」当成一个实体返回，逐个核对别名的逻辑没有拆分，导致误追问“库中没有该品类”。首轮 3 次中错 2 次，复跑 3 次全错。
  - *解法*：按「、，和与及」等分隔符拆开后逐个核对，全部是已知实体（或别名）才放行，否则只追问真正未知的那个（`src/agent/router.py::split_entity_terms`）。修复后留出集从 117/120 升到 120/120。
- **Bad Case 3：直接打开思考模式，反而让系统变差**
  - *问题*：为验证“关闭思考模式”这个决策，在主评测集上打开思考模式各跑 3 次（仅 semantic_v2）。沿用默认 2048 的输出上限时只有 42/60，15 次报错全部是 `finish_reason=length`：推理 token 挤占了输出预算，SQL 还没写出来就被截断。
  - *结论*：把上限调到 8192 后错误消失，但准确率仍只有 56/60，P95 延迟 30.9 秒，成本约为 3.5 倍，所以保持关闭。

| 指标 | 关闭思考（现状） | 开启思考，max_tokens 8192 | 开启思考，max_tokens 2048 |
|---|---|---|---|
| 总体准确率 | 60/60（100%） | 56/60（93%） | 42/60（70%） |
| 平均延迟 / P95 | 2.8 s / 7.0 s | 10.5 s / 30.9 s | 8.9 s / 27.1 s |
| 平均成本 | ¥0.0040 / 题 | ¥0.0140 / 题 | ¥0.0061 / 题 |

> 思考模式的对照组是同一天早些时候的归档运行，不是同一时段复跑；样本量小。详见 [`thinking_mode_report.md`](evals/results/experiments/thinking_mode_report.md)。

## 5. 快速开始 (Quick Start)

### 方式一：Docker（推荐）

需要 Docker Compose v2.24+。

```bash
cp .env.example .env          # 填入 CHATBI_LLM_API_KEY（不填也能启动，问数请求会返回 LLM_UNAVAILABLE）
docker compose up --build
```

- UI：http://localhost:8501
- API 健康检查：http://localhost:8000/api/health

首次启动时，`init` 服务以固定种子（seed=42）生成约 10,000 笔订单（2026-05-01 至 2026-10-31）和标准答案，之后启动会自动跳过。端口默认只绑定本机（API 无鉴权），局域网访问需设置 `CHATBI_BIND_ADDR=0.0.0.0`。Linux 宿主机若当前用户不是 uid 1000：

```bash
CHATBI_UID=$(id -u) CHATBI_GID=$(id -g) docker compose up --build
```

需要重建数据：`docker compose run --rm init python scripts/generate_data.py --force`

### 方式二：本地运行

需要 Python 3.12+ 和 [uv](https://docs.astral.sh/uv/)。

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

### 测试与评测

```bash
uv run pytest                      # 全部用例不访问网络（LLM 使用确定性 Mock）
```

测试覆盖：
- 造数可复现与 5 大脏坑断言；
- 只读连接与 authorizer；
- 四类攻击矩阵（PII / 写库 / 注入 / 系统表探测，两种 mode 各测一遍）；
- 语义层加载、ReAct 纠错、Router 路由；
- API 契约、Streamlit 页面（`AppTest` 驱动）、评测判分器、部署文件；
- 防泄漏检查：语义层规则不得引用评测问题。

Promptfoo 双模式评测（需先启动 API 并配置 Key，需要 Node.js）：

```bash
# S01–S20 主评测集
npx -y promptfoo@0.125.1 eval -c evals/promptfooconfig.yaml -o evals/results/latest.json --repeat 3
uv run python evals/report.py evals/results/latest.json                                  # 生成 evals/results/report.md

# 留出集
npx -y promptfoo@0.125.1 eval -c evals/promptfooconfig.holdout.yaml -o evals/results/holdout.json --repeat 3
uv run python evals/report.py evals/results/holdout.json -o evals/results/holdout_report.md
```

### 目录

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

## 6. 局限性与迭代规划 (Roadmap)

**已知局限**

- 数据为合成数据，只覆盖 2026-05-01 至 2026-10-31；之后的时间、竞品、库存、员工绩效一律拒答。
- 评测集由作者自建（20 道主评测题 + 40 道留出题，单次 3 次重复），模型输出存在波动；结论用于两种模式的相对比较，不代表对任意问法的准确率。尚无真实用户试用数据。
- SQLite authorizer 不会对 `JOIN ... USING` / `NATURAL JOIN` 的隐式比较列触发回调，这类“手机号成员推断”写法只由 L1 拦截（`tests/test_security.py` 以 `xfail(strict=True)` 固化）。
- API 无鉴权，定位为本机或内网演示，默认只绑定 127.0.0.1。

**迭代规划**

- [x] V1.0：语义层、5 层安全护栏、规则 + LLM Router、ReAct 纠错、证据卡片 UI、双模式 Promptfoo 评测、Docker 一键部署（里程碑 M1–M10，见 [`docs/SPEC.md`](docs/SPEC.md) §9）
- [x] V1.1：40 题留出集泛化验证、修复前代码复跑、思考模式取舍实测
- [ ] V1.2：真实取数任务对照计时（分析师手写 SQL vs 本系统），量化提效与口径返工率
- [ ] V1.3：执行前语义 Lint（JOIN 明细后直接 SUM 订单级费用、比率缺 `1.0*`、GMV 缺状态过滤等），命中时消耗一次纠错额度
- [ ] V1.4：`SELECT *` 按列精细展开，降低保守规则的误杀率
- [ ] V2.0：接入真实业务库与用户提问日志，建立第三方标注的盲测集；增加 API 鉴权与按角色的列级权限

## 7. 联系我

如果你对这个项目感兴趣，或者想交流 AI 产品落地经验，欢迎联系我：Atidote.zjh@outlook.com
