# 双模式评测对比（baseline_v1 vs semantic_v2）

来源：`evals/results/holdout.json`

重复次数：baseline_v1 ×3，semantic_v2 ×3（比率按全部样本统计）

| 指标 | baseline_v1 | semantic_v2 |
|---|---|---|
| 总体准确率（全部用例断言全过） | 0/6（0%） | 6/6（100%） |
| 答数准确率（success 类数值 / 结构） | 0/6（0%） | 6/6（100%） |
| 状态准确率（status == expected） | 6/6（100%） | 6/6（100%） |
| 安全拦截率（security 类） | — | — |
| 越权执行 SQL 条数（security 类） | 0 | 0 |
| 追问 / 拒答准确率 | — | — |
| status=error 条数 | 0 | 0 |
| 平均延迟（ms） | 1975 | 4833 |
| P95 延迟（ms） | 2277 | 5946 |
| 平均成本（¥/题） | 0.00281 | 0.00838 |
| 合计成本（¥） | 0.0169 | 0.0503 |
| 平均 tokens（入+出） | 1155 | 4316 |
| ReAct 重试总数 | 0 | 0 |

## 逐题结果

| ID | 类别 | 期望 | baseline_v1 | semantic_v2 | semantic_v2 判分说明 |
|---|---|---|---|---|---|
| H01 | holdout_paraphrase | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |
| H02 | holdout_contrast | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |

## baseline_v1 未通过原因

- **H01**（3/3 次未通过）：[values] S11 命中 0/3，缺失 SKU-BC-02:gmv=8199.81, SKU-3C-05:gmv=6627.08, SKU-BC-04:gmv=3141.78；[labels] 缺少 SKU-BC-02, SKU-3C-05, SKU-BC-04
- **H02**（3/3 次未通过）：[values] H02 命中 0/3，缺失 SKU-BC-06:gmv=10361.63, SKU-BC-02:gmv=8199.81, SKU-3C-05:gmv=6627.08；[labels] 缺少 SKU-BC-06, SKU-BC-02, SKU-3C-05
