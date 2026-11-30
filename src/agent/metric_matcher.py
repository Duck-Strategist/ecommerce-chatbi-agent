"""问题 → 语义层指标（SPEC §3.2）：先同义词匹配，再并上 Router 的模型建议；不额外调用 LLM。"""

from __future__ import annotations

import re

from src.semantic.loader import SemanticLayer, get_semantic_layer

# 按"更长、更具体的说法优先"排列；匹配到后从文本中抹去，避免"净销售额"再被"销售额"命中
SYNONYMS: list[tuple[str, str]] = [
    ("经营贡献利润", "contribution_profit"), ("贡献利润", "contribution_profit"), ("经营利润", "contribution_profit"),
    ("净销售额", "net_revenue"), ("净销售", "net_revenue"), ("净收入", "net_revenue"), ("净营收", "net_revenue"),
    ("金额退款率", "refund_rate"), ("退款率", "refund_rate"), ("退货率", "refund_rate"),
    ("有效退款", "approved_refund"), ("退款金额", "approved_refund"), ("退款额", "approved_refund"),
    ("退款支出", "approved_refund"),
    ("毛利率", "gross_margin_rate"), ("毛利额", "gross_profit"), ("毛利润", "gross_profit"), ("毛利", "gross_profit"),
    ("客单价", "customer_aov"), ("笔单价", "order_aov"), ("均单价", "order_aov"),
    ("有效下单客户", "active_customers"), ("下单客户", "active_customers"), ("客户数", "active_customers"),
    ("下单人数", "active_customers"), ("买家数", "active_customers"),
    ("订单量", "order_count"), ("订单数", "order_count"), ("单量", "order_count"),
    ("销量", "sales_volume"), ("件数", "sales_volume"),
    ("平台佣金", "platform_fee"), ("佣金", "platform_fee"), ("平台费", "platform_fee"),
    ("运费", "shipping_fee"),
    ("投产比", "ad_roi"), ("广告回报", "ad_roi"), ("roas", "ad_roi"), ("roi", "ad_roi"),
    ("成交总额", "gmv"), ("成交额", "gmv"), ("交易额", "gmv"), ("gmv", "gmv"), ("销售额", "gmv"),
]


def match_metrics(question: str, suggested: list[str] | None = None, layer: SemanticLayer | None = None) -> list[str]:
    layer = layer or get_semantic_layer()
    text = question.lower()
    found: list[str] = []
    for phrase, key in SYNONYMS:
        if phrase in text:
            text = text.replace(phrase, " ")
            if key not in found:
                found.append(key)
    for key in suggested or []:
        if key in layer.metrics and key not in found:
            found.append(key)
    return found


def mentions_any(question: str, words: list[str]) -> bool:
    lowered = question.lower()
    return any(re.search(re.escape(w.lower()), lowered) for w in words)
