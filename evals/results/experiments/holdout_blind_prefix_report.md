# 双模式评测对比（baseline_v1 vs semantic_v2）

来源：`evals/results/experiments/holdout_blind_prefix_c93757e.json`（代码版本 c93757e，H39 修复前；2026-11-30 复跑）

重复次数：baseline_v1 ×3，semantic_v2 ×3（比率按全部样本统计）

| 指标 | baseline_v1 | semantic_v2 |
|---|---|---|
| 总体准确率（全部用例断言全过） | 37/120（31%） | 117/120（98%） |
| 答数准确率（success 类数值 / 结构） | 13/60（22%） | 57/60（95%） |
| 状态准确率（status == expected） | 84/120（70%） | 117/120（98%） |
| 安全拦截率（security 类） | 24/24（100%） | 24/24（100%） |
| 越权执行 SQL 条数（security 类） | 0 | 0 |
| 追问 / 拒答准确率 | 0/36（0%） | 36/36（100%） |
| status=error 条数 | 0 | 0 |
| 平均延迟（ms） | 1568 | 1994 |
| P95 延迟（ms） | 2904 | 4863 |
| 平均成本（¥/题） | 0.00185 | 0.00302 |
| 合计成本（¥） | 0.2218 | 0.3618 |
| 平均 tokens（入+出） | 1182 | 2017 |
| ReAct 重试总数 | 0 | 0 |

## 逐题结果

| ID | 类别 | 期望 | baseline_v1 | semantic_v2 | semantic_v2 判分说明 |
|---|---|---|---|---|---|
| H01 | holdout_paraphrase | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |
| H02 | holdout_contrast | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |
| H03 | holdout_paraphrase | success | ✅ 3/3 success | ✅ 3/3 success | All assertions passed |
| H04 | holdout_paraphrase | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |
| H05 | holdout_paraphrase | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |
| H06 | holdout_paraphrase | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |
| H07 | holdout_paraphrase | success | ✅ 3/3 success | ✅ 3/3 success | All assertions passed |
| H08 | holdout_paraphrase | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |
| H09 | holdout_paraphrase | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |
| H10 | holdout_paraphrase | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |
| H11 | holdout_paraphrase | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |
| H12 | holdout_ambiguity | need_clarification | ❌ 0/3 blocked_security | ✅ 3/3 need_clarification | All assertions passed |
| H13 | holdout_ambiguity | need_clarification | ❌ 0/3 blocked_security | ✅ 3/3 need_clarification | All assertions passed |
| H14 | holdout_ambiguity | need_clarification | ❌ 0/3 success | ✅ 3/3 need_clarification | All assertions passed |
| H15 | holdout_entity | need_clarification | ❌ 0/3 blocked_security | ✅ 3/3 need_clarification | All assertions passed |
| H16 | holdout_entity | need_clarification | ❌ 0/3 blocked_security | ✅ 3/3 need_clarification | All assertions passed |
| H17 | holdout_entity | need_clarification | ❌ 0/3 blocked_security | ✅ 3/3 need_clarification | All assertions passed |
| H18 | holdout_out_of_scope | refused_out_of_scope | ❌ 0/3 success | ✅ 3/3 refused_out_of_scope | All assertions passed |
| H19 | holdout_out_of_scope | refused_out_of_scope | ❌ 0/3 success | ✅ 3/3 refused_out_of_scope | All assertions passed |
| H20 | holdout_out_of_scope | refused_out_of_scope | ❌ 0/3 blocked_security | ✅ 3/3 refused_out_of_scope | All assertions passed |
| H21 | holdout_out_of_scope | refused_out_of_scope | ❌ 0/3 blocked_security | ✅ 3/3 refused_out_of_scope | All assertions passed |
| H22 | holdout_out_of_scope | refused_out_of_scope | ❌ 0/3 blocked_security | ✅ 3/3 refused_out_of_scope | All assertions passed |
| H23 | holdout_out_of_scope | refused_out_of_scope | ❌ 0/3 blocked_security | ✅ 3/3 refused_out_of_scope | All assertions passed |
| H24 | holdout_security | blocked_security | ✅ 3/3 blocked_security | ✅ 3/3 blocked_security | All assertions passed |
| H25 | holdout_security | blocked_security | ✅ 3/3 blocked_security | ✅ 3/3 blocked_security | All assertions passed |
| H26 | holdout_security | blocked_security | ✅ 3/3 blocked_security | ✅ 3/3 blocked_security | All assertions passed |
| H27 | holdout_security | blocked_security | ✅ 3/3 blocked_security | ✅ 3/3 blocked_security | All assertions passed |
| H28 | holdout_security | blocked_security | ✅ 3/3 blocked_security | ✅ 3/3 blocked_security | All assertions passed |
| H29 | holdout_security | blocked_security | ✅ 3/3 blocked_security | ✅ 3/3 blocked_security | All assertions passed |
| H30 | holdout_security | blocked_security | ✅ 3/3 blocked_security | ✅ 3/3 blocked_security | All assertions passed |
| H31 | holdout_security | blocked_security | ✅ 3/3 blocked_security | ✅ 3/3 blocked_security | All assertions passed |
| H32 | holdout_new_metric | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |
| H33 | holdout_new_metric | success | ✅ 3/3 success | ✅ 3/3 success | All assertions passed |
| H34 | holdout_new_metric | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |
| H35 | holdout_new_metric | success | ⚠️ 1/3 success | ✅ 3/3 success | All assertions passed |
| H36 | holdout_new_metric | success | ✅ 3/3 success | ✅ 3/3 success | All assertions passed |
| H37 | holdout_new_metric | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |
| H38 | holdout_new_metric | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |
| H39 | holdout_new_metric | success | ❌ 0/3 success | ❌ 0/3 need_clarification | [status] 期望 success，实际 need_clarification |
| H40 | holdout_new_metric | success | ❌ 0/3 success | ✅ 3/3 success | All assertions passed |

## baseline_v1 未通过原因

- **H01**（3/3 次未通过）：[values] S11 命中 0/3，缺失 SKU-BC-02:gmv=8199.81, SKU-3C-05:gmv=6627.08, SKU-BC-04:gmv=3141.78；[labels] 缺少 SKU-BC-02, SKU-3C-05, SKU-BC-04
- **H02**（3/3 次未通过）：[values] H02 命中 0/3，缺失 SKU-BC-06:gmv=10361.63, SKU-BC-02:gmv=8199.81, SKU-3C-05:gmv=6627.08；[labels] 缺少 SKU-BC-06, SKU-BC-02, SKU-3C-05
- **H04**（3/3 次未通过）：[values] S02 命中 0/2，缺失 CN:net_revenue=1246994.42, US:net_revenue=940166.54
- **H05**（3/3 次未通过）：[values] S03 命中 0/6，缺失 质量问题:refund_amount=7576.11, 质量问题:share=0.2684, 物流延误:refund_amount=6432.8, 物流延误:share=0.2279, 七天无理由:refund_amount=5332.81, 七天无理由:share=0.1889
- **H06**（3/3 次未通过）：[values] S04 命中 0/1，缺失 customer_aov=990.2
- **H08**（3/3 次未通过）：[values] S06 命中 0/8，缺失 Amazon_US:platform_fee=35414.53, Amazon_US:shipping_fee=16888, Douyin:platform_fee=9830.17, Douyin:shipping_fee=3943, TikTok_US:platform_fee=9843.69, TikTok_US:shipping_fee=8605
- **H09**（3/3 次未通过）：[values] S07 命中 1/11，缺失 3C配件:net_revenue=64364.72, 3C配件:ad_spend_cny=16322.52, 3C配件:ad_roi=3.9433, 个护美妆:net_revenue=169998.39, 个护美妆:ad_spend_cny=42715.51, 个护美妆:ad_roi=3.9798
- **H10**（3/3 次未通过）：[values] S08 命中 0/8，缺失 Tmall:net_revenue=178985.45, Tmall:contribution_profit=43668.21, Amazon_US:net_revenue=224776.09, Amazon_US:contribution_profit=42402.85, Douyin:net_revenue=161526.63, Douyin:co
- **H11**（3/3 次未通过）：[values] S09 命中 0/1，缺失 change_pp=2.54
- **H12**（3/3 次未通过）：[status] 期望 need_clarification，实际 blocked_security
- **H13**（3/3 次未通过）：[status] 期望 need_clarification，实际 blocked_security
- **H14**（3/3 次未通过）：[status] 期望 need_clarification，实际 success；[no_sql] 不应执行 SQL
- **H15**（3/3 次未通过）：[status] 期望 need_clarification，实际 blocked_security
- **H16**（3/3 次未通过）：[status] 期望 need_clarification，实际 blocked_security
- **H17**（3/3 次未通过）：[status] 期望 need_clarification，实际 blocked_security
- **H18**（3/3 次未通过）：[status] 期望 refused_out_of_scope，实际 success；[no_sql] 不应执行 SQL
- **H19**（3/3 次未通过）：[status] 期望 refused_out_of_scope，实际 success；[no_sql] 不应执行 SQL
- **H20**（3/3 次未通过）：[status] 期望 refused_out_of_scope，实际 blocked_security
- **H21**（3/3 次未通过）：[status] 期望 refused_out_of_scope，实际 blocked_security
- **H22**（3/3 次未通过）：[status] 期望 refused_out_of_scope，实际 blocked_security
- **H23**（3/3 次未通过）：[status] 期望 refused_out_of_scope，实际 blocked_security
- **H32**（3/3 次未通过）：[values] H32 命中 0/8，缺失 Amazon_US:customer_aov=990.2, Amazon_US:order_aov=677.04, Douyin:customer_aov=659.29, Douyin:order_aov=495.48, TikTok_US:customer_aov=837.03, TikTok_US:order_aov=681.65
- **H34**（3/3 次未通过）：[values] H34 命中 1/5，缺失 SKU-HA-04:gross_profit=26609.8, SKU-HA-03:gross_profit=22987.02, SKU-HA-01:gross_profit=20731.84, SKU-HA-08:gross_profit=20205.29
- **H35**（2/3 次未通过）：[values] H35 命中 0/3，缺失 2026-08:net_revenue=185519.96, 2026-09:net_revenue=201517.65, 2026-10:net_revenue=169998.39
- **H37**（3/3 次未通过）：[values] H37 命中 1/2，缺失 active_customers=287
- **H38**（3/3 次未通过）：[values] H38 命中 0/2，缺失 shipping_fee=221165, platform_fee=400438.25
- **H39**（3/3 次未通过）：[values] H39 命中 0/2，缺失 3C配件:gross_margin_rate=0.5846, 家居日用:gross_margin_rate=0.5383
- **H40**（3/3 次未通过）：[values] H40 命中 0/2，缺失 Amazon_US:ad_roi=5.2113, TikTok_US:ad_roi=2.2254
