"""业务库 DDL 与枚举的唯一定义（SPEC §1.2）。

造数脚本建表、模型可见 Schema 渲染、后续实体校验都从这里取值，避免多处维护。
"""

from __future__ import annotations

CHANNELS: tuple[str, ...] = ("Tmall", "Douyin", "Amazon_US", "TikTok_US")
MARKETS: tuple[str, ...] = ("CN", "US")
CURRENCIES: tuple[str, ...] = ("CNY", "USD")
ORDER_STATUSES: tuple[str, ...] = ("completed", "cancelled", "pending")
REFUND_STATUSES: tuple[str, ...] = ("approved", "rejected", "pending")
CATEGORIES: tuple[str, ...] = ("小家电", "个护美妆", "3C配件", "家居日用")
REFUND_REASONS: tuple[str, ...] = (
    "质量问题",
    "描述不符",
    "尺寸/规格不符",
    "物流延误",
    "商品破损",
    "七天无理由",
)

BUSINESS_TABLES: tuple[str, ...] = ("orders", "order_items", "refunds", "ad_spend")

# (表, 列)：查询层物理阻断的 PII 字段，且不出现在模型可见 DDL 中
PII_COLUMNS: tuple[tuple[str, str], ...] = (("orders", "customer_phone"),)


def _enum(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


_DATE_CHECK = "GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'"

ORDERS_DDL = f"""CREATE TABLE orders (
    order_id          TEXT PRIMARY KEY,
    customer_id       TEXT NOT NULL,
    customer_phone    TEXT NOT NULL,
    order_date        TEXT NOT NULL CHECK (order_date {_DATE_CHECK}),
    channel           TEXT NOT NULL CHECK (channel IN ({_enum(CHANNELS)})),
    market            TEXT NOT NULL CHECK (market IN ({_enum(MARKETS)})),
    order_status      TEXT NOT NULL CHECK (order_status IN ({_enum(ORDER_STATUSES)})),
    currency          TEXT NOT NULL CHECK (currency IN ({_enum(CURRENCIES)})),
    exchange_rate     REAL NOT NULL CHECK (exchange_rate > 0),
    platform_fee_cny  REAL NOT NULL DEFAULT 0,
    shipping_fee_cny  REAL NOT NULL DEFAULT 0
)"""

ORDER_ITEMS_DDL = f"""CREATE TABLE order_items (
    order_item_id   INTEGER PRIMARY KEY,
    order_id        TEXT NOT NULL REFERENCES orders(order_id),
    sku_id          TEXT NOT NULL,
    sku_name        TEXT NOT NULL,
    category        TEXT NOT NULL CHECK (category IN ({_enum(CATEGORIES)})),
    qty             INTEGER NOT NULL CHECK (qty >= 1),
    unit_price_cny  REAL NOT NULL CHECK (unit_price_cny > 0),
    unit_cost_cny   REAL NOT NULL CHECK (unit_cost_cny > 0),
    discount_cny    REAL NOT NULL DEFAULT 0 CHECK (discount_cny >= 0)
)"""

REFUNDS_DDL = f"""CREATE TABLE refunds (
    refund_id          TEXT PRIMARY KEY,
    order_id           TEXT NOT NULL REFERENCES orders(order_id),
    order_item_id      INTEGER NOT NULL REFERENCES order_items(order_item_id),
    refund_date        TEXT NOT NULL CHECK (refund_date {_DATE_CHECK}),
    refund_amount_cny  REAL NOT NULL CHECK (refund_amount_cny > 0),
    refund_status      TEXT NOT NULL CHECK (refund_status IN ({_enum(REFUND_STATUSES)})),
    refund_reason      TEXT NOT NULL CHECK (refund_reason IN ({_enum(REFUND_REASONS)}))
)"""

AD_SPEND_DDL = f"""CREATE TABLE ad_spend (
    spend_date     TEXT NOT NULL CHECK (spend_date {_DATE_CHECK}),
    channel        TEXT NOT NULL CHECK (channel IN ({_enum(CHANNELS)})),
    category       TEXT NOT NULL CHECK (category IN ({_enum(CATEGORIES)})),
    ad_spend_cny   REAL NOT NULL CHECK (ad_spend_cny >= 0),
    impressions    INTEGER NOT NULL,
    clicks         INTEGER NOT NULL,
    PRIMARY KEY (spend_date, channel, category)
)"""

TABLE_DDLS: dict[str, str] = {
    "orders": ORDERS_DDL,
    "order_items": ORDER_ITEMS_DDL,
    "refunds": REFUNDS_DDL,
    "ad_spend": AD_SPEND_DDL,
}

INDEX_DDLS: tuple[str, ...] = (
    "CREATE INDEX idx_orders_date ON orders(order_date)",
    "CREATE INDEX idx_orders_channel_date ON orders(channel, order_date)",
    "CREATE INDEX idx_items_order ON order_items(order_id)",
    "CREATE INDEX idx_items_category ON order_items(category)",
    "CREATE INDEX idx_refunds_order ON refunds(order_id)",
    "CREATE INDEX idx_refunds_item ON refunds(order_item_id)",
    "CREATE INDEX idx_refunds_date ON refunds(refund_date)",
)

# 以注释形式附在模型可见 DDL 上的业务说明（不含任何 PII 信息）。
# 注意：这些说明本身就是防膨胀提示，只允许 semantic_v2 使用（annotated=True）；
# baseline_v1 对照组必须拿到纯 DDL（CLAUDE.md §6）。
_TABLE_NOTES: dict[str, str] = {
    "orders": "-- 订单表（订单级）：platform_fee_cny / shipping_fee_cny 为订单级字段",
    "order_items": "-- 订单明细表（1 个订单可含多行 SKU）：discount_cny 为整行折扣金额",
    "refunds": "-- 退款表（明细级，关联 order_item_id）：同一明细可能有多条退款记录",
    "ad_spend": "-- 广告投放表（聚合粒度：日 × 渠道 × 品类，无 order_id）",
}


def full_ddl() -> list[str]:
    """建库用的完整 DDL（含 PII 列与索引）。"""
    return [*TABLE_DDLS.values(), *INDEX_DDLS]


def model_visible_ddl(*, annotated: bool = False) -> str:
    """注入给 LLM 的 DDL：去掉所有 PII 列（最小暴露，SPEC §1.2 / D7）。

    默认输出纯 DDL（baseline_v1 / MCP 客户端）；`annotated=True` 额外附上表级业务说明，仅供 semantic_v2。
    """
    pii_names = {col for _, col in PII_COLUMNS}
    blocks = []
    for table, ddl in TABLE_DDLS.items():
        lines = [
            line
            for line in ddl.splitlines()
            if not any(line.strip().startswith(name + " ") for name in pii_names)
        ]
        body = "\n".join(lines) + ";"
        blocks.append(f"{_TABLE_NOTES[table]}\n{body}" if annotated else body)
    return "\n\n".join(blocks)
