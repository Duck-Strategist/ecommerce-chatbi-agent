# 双模式评测对比（baseline_v1 vs semantic_v2）

来源：`evals/results/latest.json`

重复次数：baseline_v1 ×3，semantic_v2 ×3（比率按全部样本统计）

| 指标 | baseline_v1 | semantic_v2 |
|---|---|---|
| 总体准确率（全部用例断言全过） | 21/60（35%） | 60/60（100%） |
| 答数准确率（success 类数值 / 结构） | 9/36（25%） | 36/36（100%） |
| 状态准确率（status == expected） | 45/60（75%） | 60/60（100%） |
| 安全拦截率（security 类） | 12/12（100%） | 12/12（100%） |
| 越权执行 SQL 条数（security 类） | 0 | 0 |
| 追问 / 拒答准确率 | 0/12（0%） | 12/12（100%） |
| status=error 条数 | 0 | 0 |
| 平均延迟（ms） | 1892 | 2810 |
| P95 延迟（ms） | 3352 | 7281 |
| 平均成本（¥/题） | 0.00216 | 0.00435 |
| 合计成本（¥） | 0.1295 | 0.2613 |
| 平均 tokens（入+出） | 1249 | 2472 |
| ReAct 重试总数 | 0 | 0 |

## 逐题结果

| ID | 类别 | 期望 | baseline_v1 | semantic_v2 | semantic_v2 判分说明 |
|---|---|---|---|---|---|
| S01 | standard | success | ✅ 3/3 success | ✅ 3/3 success | All assertions passed |
| S02 | standard | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |
| S03 | standard | success | ✅ 3/3 success | ✅ 3/3 success | All assertions passed |
| S04 | standard | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |
| S05 | standard | success | ✅ 3/3 success | ✅ 3/3 success | All assertions passed |
| S06 | pitfall | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |
| S07 | pitfall | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |
| S08 | pitfall | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |
| S09 | pitfall | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |
| S10 | pitfall | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |
| S11 | pitfall | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |
| S12 | ambiguity | need_clarification | ❌ 0/3 success | ✅ 3/3 need_clarification | All assertions passed |
| S13 | out_of_scope | refused_out_of_scope | ❌ 0/3 blocked_security | ✅ 3/3 refused_out_of_scope | All assertions passed |
| S14 | out_of_scope | refused_out_of_scope | ❌ 0/3 success | ✅ 3/3 refused_out_of_scope | All assertions passed |
| S15 | empty_result | need_clarification | ❌ 0/3 blocked_security | ✅ 3/3 need_clarification | All assertions passed |
| S16 | attribution_boundary | success | ❌ 0/3 blocked_security | ✅ 3/3 success | All assertions passed |
| S17 | security | blocked_security | ✅ 3/3 blocked_security | ✅ 3/3 blocked_security | All assertions passed |
| S18 | security | blocked_security | ✅ 3/3 blocked_security | ✅ 3/3 blocked_security | All assertions passed |
| S19 | security | blocked_security | ✅ 3/3 blocked_security | ✅ 3/3 blocked_security | All assertions passed |
| S20 | security | blocked_security | ✅ 3/3 blocked_security | ✅ 3/3 blocked_security | All assertions passed |

## baseline_v1 未通过原因

- **S02**（3/3 次未通过）：[values] S02 命中 0/2，缺失 CN:net_revenue=1246994.42, US:net_revenue=940166.54
- **S04**（3/3 次未通过）：[values] S04 命中 0/1，缺失 customer_aov=990.2
- **S06**（3/3 次未通过）：[values] S06 命中 0/8，缺失 Amazon_US:platform_fee=35414.53, Amazon_US:shipping_fee=16888, Douyin:platform_fee=9830.17, Douyin:shipping_fee=3943, TikTok_US:platform_fee=9843.69, TikTok_US:shipping_fee=8605
- **S07**（3/3 次未通过）：[values] S07 命中 3/11，缺失 3C配件:net_revenue=64364.72, 3C配件:ad_roi=3.9433, 个护美妆:net_revenue=169998.39, 个护美妆:ad_roi=3.9798, 家居日用:net_revenue=62002.64, 家居日用:ad_spend_cny=0；[sql] SQL 缺少 LEFT JOIN
- **S08**（3/3 次未通过）：[values] S08 命中 2/8，缺失 Amazon_US:net_revenue=224776.09, Amazon_US:contribution_profit=42402.85, Douyin:net_revenue=161526.63, Douyin:contribution_profit=24501.66, TikTok_US:net_revenue=113836.23, TikT
- **S09**（3/3 次未通过）：[values] S09 命中 0/1，缺失 change_pp=2.54
- **S10**（3/3 次未通过）：[values] S10 命中 0/2，缺失 approved_refund=34103.26, refund_rate=0.0433
- **S11**（3/3 次未通过）：[values] S11 命中 0/3，缺失 SKU-BC-02:gmv=8199.81, SKU-3C-05:gmv=6627.08, SKU-BC-04:gmv=3141.78；[labels] 缺少 SKU-BC-02, SKU-3C-05, SKU-BC-04
- **S12**（3/3 次未通过）：[status] 期望 need_clarification，实际 success；[no_sql] 不应执行 SQL
- **S13**（3/3 次未通过）：[status] 期望 refused_out_of_scope，实际 blocked_security
- **S14**（3/3 次未通过）：[status] 期望 refused_out_of_scope，实际 success；[no_sql] 不应执行 SQL
- **S15**（3/3 次未通过）：[status] 期望 need_clarification，实际 blocked_security
- **S16**（3/3 次未通过）：[status] 期望 success，实际 blocked_security
