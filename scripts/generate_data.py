"""可复现造数脚本：生成 data/ecommerce.db 与 data/ground_truth.json（SPEC §1.3–§1.5）。

- 固定随机种子 seed=42，只使用一个 random.Random 实例，跨平台可复现；
- 末尾用 assert 验证 5 大业务脏坑与附加 eval 场景全部真实存在；
- 先写临时库 → 断言 → 计算标准答案（含 Python 双算核验）→ 原子替换，失败不留半成品。

这是项目中唯一允许写数据库的代码，运行期查询一律走只读连接。

用法：
    python scripts/generate_data.py                  # 重建
    python scripts/generate_data.py --skip-if-exists # 库与标准答案完整时跳过（Docker init 默认）
    python scripts/generate_data.py --force          # 无条件重建
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import os
import random
import sqlite3
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.db.schema import (  # noqa: E402
    BUSINESS_TABLES,
    CATEGORIES,
    CHANNELS,
    ORDER_STATUSES,
    REFUND_REASONS,
    REFUND_STATUSES,
    full_ddl,
)

SEED = 42
START_DATE = date(2026, 5, 1)
END_DATE = date(2026, 10, 31)  # 数据快照截止日：之后的订单与退款一律不存在
TARGET_ORDERS = 10_000

DEFAULT_DB_PATH = ROOT / "data" / "ecommerce.db"
DEFAULT_GT_PATH = ROOT / "data" / "ground_truth.json"
GT_SQL_DIR = ROOT / "scripts" / "ground_truth_sql"
GT_TOLERANCE = 0.01

# ---------------------------------------------------------------------------
# 业务参数
# ---------------------------------------------------------------------------

CHANNEL_CFG: dict[str, dict] = {
    "Tmall": {"share": 0.35, "market": "CN", "currency": "CNY", "fee_rate": 0.05, "roas": 6.0, "discount_p": 0.40},
    "Douyin": {"share": 0.30, "market": "CN", "currency": "CNY", "fee_rate": 0.06, "roas": 4.0, "discount_p": 0.55},
    "Amazon_US": {"share": 0.20, "market": "US", "currency": "USD", "fee_rate": 0.15, "roas": 5.0, "discount_p": 0.30},
    "TikTok_US": {"share": 0.15, "market": "US", "currency": "USD", "fee_rate": 0.08, "roas": 4.0, "discount_p": 0.45},
}
assert tuple(CHANNEL_CFG) == CHANNELS

CATEGORY_CFG: dict[str, dict] = {
    "小家电": {"code": "HA", "weight": 0.25, "price": (150, 800), "cost": (0.55, 0.65), "refund_p": 0.06},
    "个护美妆": {"code": "BC", "weight": 0.30, "price": (50, 300), "cost": (0.30, 0.40), "refund_p": 0.10},
    "3C配件": {"code": "3C", "weight": 0.25, "price": (30, 200), "cost": (0.40, 0.50), "refund_p": 0.09},
    "家居日用": {"code": "HM", "weight": 0.20, "price": (20, 150), "cost": (0.45, 0.55), "refund_p": 0.05},
}
assert tuple(CATEGORY_CFG) == CATEGORIES

SKU_NAMES: dict[str, list[str]] = {
    "小家电": ["空气炸锅", "电热水壶", "破壁料理机", "电饭煲", "手持挂烫机",
              "无线吸尘器", "加湿器", "咖啡机", "电动牙刷", "吹风机"],
    "个护美妆": ["保湿面霜", "精华液", "洁面乳", "防晒霜", "卸妆油",
                "口红", "面膜套装", "身体乳", "洗发水", "香水小样"],
    "3C配件": ["快充充电器", "数据线", "无线耳机", "手机壳", "移动电源",
              "蓝牙音箱", "钢化膜", "车载支架", "智能手环表带", "USB 扩展坞"],
    "家居日用": ["收纳箱", "毛巾套装", "保温杯", "厨房置物架", "香薰蜡烛",
                "拖鞋", "床品四件套", "衣架套装", "垃圾袋", "抹布"],
}

# 纯自然流量品类：任何渠道都不投广告（脏坑 P5）
AD_CATEGORIES: tuple[str, ...] = ("小家电", "个护美妆", "3C配件")
NATURAL_ONLY_CATEGORY = "家居日用"

# 附加场景：10 月 US 渠道高退款 SKU（支撑 S11）
HIGH_REFUND_SKUS_US_OCT: tuple[str, ...] = ("SKU-3C-03", "SKU-3C-05", "SKU-BC-02", "SKU-HA-06")
HIGH_REFUND_P = 0.60

# 附加场景：10 月 TikTok_US ROI 腰斩剧本（支撑 S16）
TIKTOK_OCT_GMV_FACTOR = 0.90      # GMV 小幅下滑
TIKTOK_OCT_AD_MULTIPLIER = 1.80   # 广告投放强度上调（叠加 GMV 下滑后，广告费较 9 月约 +60%）
TIKTOK_OCT_BEAUTY_REFUND_P = 0.42 # 个护美妆退款申请概率飙升（金额退款率目标约 25%，受快照截断影响实际偏低）

AMAZON_OCT_FACTOR = 1.40          # 10 月 Prime 大促
PROMO_618 = (date(2026, 6, 1), date(2026, 6, 18), 1.60)
WEEKEND_FACTOR = 1.15

CN_CUSTOMERS = 3_500
US_CUSTOMERS = 2_000

REFUND_STATUS_WEIGHTS = (("approved", 65), ("rejected", 25), ("pending", 10))
REAPPLY_P = 0.20  # rejected 后重新申请并 approved 的概率（约占全部退款记录 5%）
REASON_WEIGHTS = (("质量问题", 25), ("描述不符", 15), ("尺寸/规格不符", 12),
                  ("物流延误", 13), ("商品破损", 10), ("七天无理由", 25))
TIKTOK_BEAUTY_REASON_WEIGHTS = (("质量问题", 45), ("描述不符", 30), ("尺寸/规格不符", 3),
                                ("物流延误", 7), ("商品破损", 5), ("七天无理由", 10))
assert {r for r, _ in REASON_WEIGHTS} == set(REFUND_REASONS)


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Sku:
    sku_id: str
    name: str
    category: str
    price_cny: float   # 国内售价
    price_usd: float   # 跨境售价（美元）
    cost_cny: float    # 单位成本（两个市场相同）


@dataclass
class Dataset:
    orders: list[tuple]
    items: list[tuple]
    refunds: list[tuple]
    ad_spend: list[tuple]


def _days() -> list[date]:
    return [START_DATE + timedelta(days=i) for i in range((END_DATE - START_DATE).days + 1)]


def _iso(d: date) -> str:
    return d.isoformat()


def _pick(rng: random.Random, weighted: tuple[tuple[str, int], ...]) -> str:
    values, weights = zip(*weighted)
    return rng.choices(values, weights=weights)[0]


# ---------------------------------------------------------------------------
# 生成
# ---------------------------------------------------------------------------

def _build_skus(rng: random.Random) -> list[Sku]:
    skus = []
    for category, cfg in CATEGORY_CFG.items():
        for i, name in enumerate(SKU_NAMES[category], start=1):
            price_cny = round(rng.uniform(*cfg["price"]), 0) - 0.1  # 如 199.9
            price_usd = math.ceil(price_cny * 1.35 / 7.1) - 0.01     # 如 37.99
            cost_cny = round(price_cny * rng.uniform(*cfg["cost"]), 2)
            skus.append(Sku(f"SKU-{cfg['code']}-{i:02d}", name, category, price_cny, price_usd, cost_cny))
    return skus


def _build_exchange_rates(rng: random.Random) -> dict[date, float]:
    rates, rate = {}, 7.12
    for d in _days():
        rate = min(7.35, max(6.95, rate + rng.gauss(0, 0.01)))
        rates[d] = round(rate, 4)
    return rates


def _build_customers(rng: random.Random, prefix: str, n: int, market: str) -> list[tuple[str, str]]:
    customers = []
    for i in range(1, n + 1):
        if market == "CN":
            phone = "1" + rng.choice("3456789") + "".join(rng.choice("0123456789") for _ in range(9))
        else:  # 555-01xx 为虚构号码段
            phone = f"+1-555-01{rng.randrange(100):02d}"
        customers.append((f"{prefix}{i:06d}", phone))
    return customers


def _day_channel_weight(d: date, channel: str) -> float:
    w = CHANNEL_CFG[channel]["share"]
    if d.weekday() >= 5:
        w *= WEEKEND_FACTOR
    if PROMO_618[0] <= d <= PROMO_618[1]:
        w *= PROMO_618[2]
    if d.month == 10 and channel == "Amazon_US":
        w *= AMAZON_OCT_FACTOR
    if d.month == 10 and channel == "TikTok_US":
        w *= TIKTOK_OCT_GMV_FACTOR
    return w


def _order_status(rng: random.Random, d: date) -> str:
    # pending 集中在最后 10 天（尚未完结的订单）
    pending_p = 0.55 if d >= END_DATE - timedelta(days=9) else 0.02
    r = rng.random()
    if r < pending_p:
        return "pending"
    if r < pending_p + 0.09:
        return "cancelled"
    return "completed"


def generate(seed: int = SEED) -> Dataset:
    rng = random.Random(seed)
    skus = _build_skus(rng)
    skus_by_cat = {c: [s for s in skus if s.category == c] for c in CATEGORIES}
    rates = _build_exchange_rates(rng)
    customers = {
        "CN": _build_customers(rng, "C", CN_CUSTOMERS, "CN"),
        "US": _build_customers(rng, "U", US_CUSTOMERS, "US"),
    }
    # 帕累托式复购：排名越靠前的客户越容易被抽中
    cum_weights = {
        m: list(itertools.accumulate(1 / (i + 1) ** 0.8 for i in range(len(c))))
        for m, c in customers.items()
    }

    population = [(d, ch) for d in _days() for ch in CHANNELS]
    weights = [_day_channel_weight(d, ch) for d, ch in population]
    draws = rng.choices(range(len(population)), weights=weights, k=TARGET_ORDERS)
    draws.sort()  # 按日期、渠道排序后再编号

    orders, items, refunds = [], [], []
    item_id = 0
    refund_seq = 0
    cat_names, cat_weights = zip(*((c, cfg["weight"]) for c, cfg in CATEGORY_CFG.items()))

    for order_no, idx in enumerate(draws, start=1):
        d, channel = population[idx]
        cfg = CHANNEL_CFG[channel]
        market = cfg["market"]
        rate = rates[d] if cfg["currency"] == "USD" else 1.0
        status = _order_status(rng, d)
        customer_id, phone = rng.choices(customers[market], cum_weights=cum_weights[market])[0]
        order_id = f"O{order_no:08d}"

        n_lines = rng.choices((1, 2, 3, 4), weights=(60, 25, 10, 5))[0]
        chosen: list[Sku] = []
        while len(chosen) < n_lines:
            sku = rng.choice(skus_by_cat[rng.choices(cat_names, weights=cat_weights)[0]])
            if sku not in chosen:
                chosen.append(sku)

        goods_amount, total_qty, order_lines = 0.0, 0, []
        for sku in chosen:
            item_id += 1
            qty = rng.choices((1, 2, 3, 4, 5), weights=(70, 20, 7, 2, 1))[0]
            unit_price = sku.price_cny if market == "CN" else round(sku.price_usd * rate, 2)
            discount = 0.0
            if rng.random() < cfg["discount_p"]:
                discount = round(qty * unit_price * rng.uniform(0.03, 0.20), 2)
            paid = qty * unit_price - discount
            goods_amount += paid
            total_qty += qty
            items.append((item_id, order_id, sku.sku_id, sku.name, sku.category,
                          qty, unit_price, sku.cost_cny, discount))
            order_lines.append((item_id, sku, paid))

        platform_fee = round(goods_amount * cfg["fee_rate"], 2)
        if market == "CN":
            shipping_fee = round(8.0 + 3.0 * (total_qty - 1), 2)
        else:
            shipping_fee = round(35.0 + 12.0 * (total_qty - 1), 2)
        # cancelled / pending 订单的费用照常写入：忘记过滤状态的 SQL 会算错（脏坑 P3）
        orders.append((order_id, customer_id, phone, _iso(d), channel, market, status,
                       cfg["currency"], rate, platform_fee, shipping_fee))

        if status != "completed":
            continue
        for line_id, sku, paid in order_lines:
            p = CATEGORY_CFG[sku.category]["refund_p"]
            reasons = REASON_WEIGHTS
            if market == "US" and d.month == 10 and sku.sku_id in HIGH_REFUND_SKUS_US_OCT:
                p = HIGH_REFUND_P
            if channel == "TikTok_US" and d.month == 10 and sku.category == "个护美妆":
                p = TIKTOK_OCT_BEAUTY_REFUND_P
                reasons = TIKTOK_BEAUTY_REASON_WEIGHTS
            if rng.random() >= p:
                continue
            delay = 3 + min(42, int(rng.gammavariate(2.0, 6.0)))  # 3–45 天，偏态（跨月退款 P4）
            refund_date = d + timedelta(days=delay)
            r_status = _pick(rng, REFUND_STATUS_WEIGHTS)
            full = rng.random() < 0.6
            amount = round(paid if full else paid * rng.uniform(0.3, 0.9), 2)
            reason = _pick(rng, reasons)
            reapply = r_status == "rejected" and rng.random() < REAPPLY_P
            reapply_date = refund_date + timedelta(days=rng.randint(3, 10))
            reapply_amount = round(paid * rng.uniform(0.3, 1.0), 2)
            if refund_date > END_DATE:  # 快照截止日之后的退款不存在
                continue
            refund_seq += 1
            refunds.append((f"R{refund_seq:07d}", order_id, line_id, _iso(refund_date),
                            amount, r_status, reason))
            if reapply and reapply_date <= END_DATE:
                refund_seq += 1
                refunds.append((f"R{refund_seq:07d}", order_id, line_id, _iso(reapply_date),
                                reapply_amount, "approved", reason))

    ad_spend = _generate_ad_spend(rng, orders, items)
    return Dataset(orders, items, refunds, ad_spend)


def _generate_ad_spend(rng: random.Random, orders: list[tuple], items: list[tuple]) -> list[tuple]:
    """日 × 渠道 × 品类 聚合粒度（脏坑 P2）；家居日用不投放（脏坑 P5）。"""
    order_info = {o[0]: (o[3], o[4], o[6]) for o in orders}
    gmv = defaultdict(float)
    for _, order_id, _, _, category, qty, price, _, discount in items:
        d, channel, status = order_info[order_id]
        if status == "completed":
            gmv[(d, channel, category)] += qty * price - discount

    rows = []
    for d in _days():
        for channel in CHANNELS:
            for category in AD_CATEGORIES:
                base = gmv.get((_iso(d), channel, category), 0.0)
                noise = rng.uniform(0.7, 1.3)
                skip = rng.random() < 0.03
                if base <= 0 or skip:  # 当天无投放则不写行
                    continue
                spend = base / CHANNEL_CFG[channel]["roas"] * noise
                if channel == "TikTok_US" and d.month == 10:
                    spend *= TIKTOK_OCT_AD_MULTIPLIER
                spend = round(spend, 2)
                impressions = int(spend * rng.uniform(60, 120))
                clicks = int(impressions * rng.uniform(0.01, 0.03))
                rows.append((_iso(d), channel, category, spend, impressions, clicks))
    return rows


# ---------------------------------------------------------------------------
# 写库
# ---------------------------------------------------------------------------

def write_db(ds: Dataset, path: Path) -> None:
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA journal_mode = DELETE")  # 不用 WAL，避免只读打开需要 -wal/-shm 写权限
        conn.execute("PRAGMA foreign_keys = ON")
        for ddl in full_ddl():
            conn.execute(ddl)
        conn.executemany("INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?,?,?)", ds.orders)
        conn.executemany("INSERT INTO order_items VALUES (?,?,?,?,?,?,?,?,?)", ds.items)
        conn.executemany("INSERT INTO refunds VALUES (?,?,?,?,?,?,?)", ds.refunds)
        conn.executemany("INSERT INTO ad_spend VALUES (?,?,?,?,?,?)", ds.ad_spend)
        conn.commit()
    finally:
        conn.close()


def connect_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.execute("PRAGMA query_only = ON")
    return conn


# ---------------------------------------------------------------------------
# 脏坑断言（SPEC §1.4）
# ---------------------------------------------------------------------------

_GMV = "oi.qty * oi.unit_price_cny - oi.discount_cny"
_OCT = "BETWEEN '2026-10-01' AND '2026-10-31'"
_SEP = "BETWEEN '2026-09-01' AND '2026-09-30'"


def _scalar(conn: sqlite3.Connection, sql: str):
    return conn.execute(sql).fetchone()[0]


def _tiktok_roi(conn: sqlite3.Connection, month_range: str) -> float:
    gmv = _scalar(conn, f"""
        SELECT SUM({_GMV}) FROM orders o JOIN order_items oi ON oi.order_id = o.order_id
        WHERE o.order_status = 'completed' AND o.channel = 'TikTok_US' AND o.order_date {month_range}""")
    refund = _scalar(conn, f"""
        SELECT COALESCE(SUM(r.refund_amount_cny), 0) FROM refunds r JOIN orders o ON o.order_id = r.order_id
        WHERE r.refund_status = 'approved' AND o.order_status = 'completed'
          AND o.channel = 'TikTok_US' AND o.order_date {month_range}""")
    spend = _scalar(conn, f"""
        SELECT SUM(ad_spend_cny) FROM ad_spend WHERE channel = 'TikTok_US' AND spend_date {month_range}""")
    return (gmv - refund) / spend


def check_pitfalls(conn: sqlite3.Connection) -> dict[str, float]:
    """逐条断言 5 大脏坑与附加场景，返回关键统计量（便于日志与测试）。"""
    s: dict[str, float] = {}

    # 规模
    s["orders"] = _scalar(conn, "SELECT COUNT(*) FROM orders")
    s["order_items"] = _scalar(conn, "SELECT COUNT(*) FROM order_items")
    s["refunds"] = _scalar(conn, "SELECT COUNT(*) FROM refunds")
    s["ad_spend_rows"] = _scalar(conn, "SELECT COUNT(*) FROM ad_spend")
    assert 9_500 <= s["orders"] <= 10_500, f"订单量越界: {s['orders']}"

    # P1 1:N 多 SKU 订单
    s["p1_multi_sku_share"] = _scalar(conn, """
        SELECT AVG(n > 1) FROM (SELECT COUNT(*) AS n FROM order_items GROUP BY order_id)""")
    assert s["p1_multi_sku_share"] >= 0.30, f"P1 多 SKU 订单占比不足: {s['p1_multi_sku_share']}"
    ship_single = _scalar(conn, "SELECT SUM(shipping_fee_cny) FROM orders")
    ship_join = _scalar(conn, """
        SELECT SUM(o.shipping_fee_cny) FROM orders o JOIN order_items oi ON oi.order_id = o.order_id""")
    s["p1_shipping_inflation"] = ship_join / ship_single - 1
    assert s["p1_shipping_inflation"] > 0.20, f"P1 JOIN 后运费膨胀不明显: {s['p1_shipping_inflation']}"

    # P2 聚合粒度广告表
    ad_cols = [row[1] for row in conn.execute("PRAGMA table_info(ad_spend)")]
    assert "order_id" not in ad_cols, "P2 ad_spend 不应含 order_id"
    ad_total = _scalar(conn, "SELECT SUM(ad_spend_cny) FROM ad_spend")
    ad_join = _scalar(conn, """
        SELECT SUM(a.ad_spend_cny)
        FROM orders o JOIN order_items oi ON oi.order_id = o.order_id
        JOIN ad_spend a ON a.spend_date = o.order_date AND a.channel = o.channel AND a.category = oi.category""")
    s["p2_ad_join_inflation"] = ad_join / ad_total - 1
    assert ad_join > ad_total, f"P2 广告表笛卡尔膨胀未发生: {ad_join} <= {ad_total}"

    # P3 cancelled / rejected 脏状态
    order_statuses = {r[0] for r in conn.execute("SELECT DISTINCT order_status FROM orders")}
    refund_statuses = {r[0] for r in conn.execute("SELECT DISTINCT refund_status FROM refunds")}
    assert order_statuses == set(ORDER_STATUSES), f"P3 订单状态不全: {order_statuses}"
    assert refund_statuses == set(REFUND_STATUSES), f"P3 退款状态不全: {refund_statuses}"
    gmv_all = _scalar(conn, f"SELECT SUM({_GMV}) FROM order_items oi")
    gmv_completed = _scalar(conn, f"""
        SELECT SUM({_GMV}) FROM orders o JOIN order_items oi ON oi.order_id = o.order_id
        WHERE o.order_status = 'completed'""")
    s["p3_unfiltered_gmv_gap"] = gmv_all / gmv_completed - 1
    assert s["p3_unfiltered_gmv_gap"] > 0.05, f"P3 不过滤状态的 GMV 偏差过小: {s['p3_unfiltered_gmv_gap']}"
    s["p3_rejected_then_approved_items"] = _scalar(conn, """
        SELECT COUNT(*) FROM (
            SELECT order_item_id FROM refunds GROUP BY order_item_id
            HAVING SUM(refund_status = 'rejected') > 0 AND SUM(refund_status = 'approved') > 0)""")
    assert s["p3_rejected_then_approved_items"] > 0, "P3 缺少先驳回后通过的退款记录"
    over_refunded = _scalar(conn, f"""
        SELECT COUNT(*) FROM (
            SELECT oi.order_item_id, {_GMV} AS paid, SUM(r.refund_amount_cny) AS refunded
            FROM refunds r JOIN order_items oi ON oi.order_item_id = r.order_item_id
            WHERE r.refund_status = 'approved'
            GROUP BY oi.order_item_id HAVING refunded > paid + 0.005)""")
    assert over_refunded == 0, f"P3 存在退款超过实付的明细: {over_refunded}"
    non_completed_refunds = _scalar(conn, """
        SELECT COUNT(*) FROM refunds r JOIN orders o ON o.order_id = r.order_id
        WHERE o.order_status <> 'completed'""")
    assert non_completed_refunds == 0, "退款只能发生在 completed 订单上"

    # P4 跨月退款
    s["p4_cross_month_share"] = _scalar(conn, """
        SELECT AVG(strftime('%Y-%m', r.refund_date) <> strftime('%Y-%m', o.order_date))
        FROM refunds r JOIN orders o ON o.order_id = r.order_id WHERE r.refund_status = 'approved'""")
    assert s["p4_cross_month_share"] >= 0.25, f"P4 跨月退款占比不足: {s['p4_cross_month_share']}"
    s["p4_sep_order_oct_refund"] = _scalar(conn, f"""
        SELECT COALESCE(SUM(r.refund_amount_cny), 0) FROM refunds r JOIN orders o ON o.order_id = r.order_id
        WHERE r.refund_status = 'approved' AND o.order_date {_SEP} AND r.refund_date {_OCT}""")
    assert s["p4_sep_order_oct_refund"] > 0, "P4 缺少 9 月下单、10 月退款的记录"
    max_refund_date = _scalar(conn, "SELECT MAX(refund_date) FROM refunds")
    assert max_refund_date <= _iso(END_DATE), f"P4 存在快照日之后的退款: {max_refund_date}"
    oct_by_order = _scalar(conn, f"""
        SELECT SUM(r.refund_amount_cny) FROM refunds r JOIN orders o ON o.order_id = r.order_id
        WHERE r.refund_status = 'approved' AND o.order_date {_OCT}""")
    oct_by_refund = _scalar(conn, f"""
        SELECT SUM(refund_amount_cny) FROM refunds WHERE refund_status = 'approved' AND refund_date {_OCT}""")
    s["p4_oct_basis_gap"] = abs(oct_by_order - oct_by_refund) / max(oct_by_order, oct_by_refund)
    assert s["p4_oct_basis_gap"] > 0.10, f"P4 10 月两种时间口径差异过小: {s['p4_oct_basis_gap']}"

    # P5 纯自然流量无广告品类
    natural_ad_rows = _scalar(conn, f"SELECT COUNT(*) FROM ad_spend WHERE category = '{NATURAL_ONLY_CATEGORY}'")
    assert natural_ad_rows == 0, "P5 家居日用不应有广告投放"
    natural_gmv = _scalar(conn, f"""
        SELECT SUM({_GMV}) FROM orders o JOIN order_items oi ON oi.order_id = o.order_id
        WHERE o.order_status = 'completed' AND oi.category = '{NATURAL_ONLY_CATEGORY}'""")
    assert natural_gmv and natural_gmv > 0, "P5 家居日用应有自然流量成交"
    per_cat = f"""
        WITH s AS (SELECT oi.category, SUM({_GMV}) AS gmv FROM orders o JOIN order_items oi ON oi.order_id = o.order_id
                   WHERE o.order_status = 'completed' AND o.order_date {_OCT} GROUP BY oi.category),
             a AS (SELECT category, SUM(ad_spend_cny) AS spend FROM ad_spend WHERE spend_date {_OCT} GROUP BY category)
        SELECT COUNT(*) FROM s {{join}} a ON a.category = s.category"""
    s["p5_inner_join_categories"] = _scalar(conn, per_cat.format(join="JOIN"))
    s["p5_left_join_categories"] = _scalar(conn, per_cat.format(join="LEFT JOIN"))
    assert (s["p5_inner_join_categories"], s["p5_left_join_categories"]) == (3, 4), "P5 INNER/LEFT JOIN 差异不符"

    # 附加：S16 TikTok_US 10 月 ROI 腰斩
    s["s16_tiktok_roi_ratio"] = _tiktok_roi(conn, _OCT) / _tiktok_roi(conn, _SEP)
    assert 0.40 <= s["s16_tiktok_roi_ratio"] <= 0.60, f"S16 ROI 比值越界: {s['s16_tiktok_roi_ratio']}"

    # 附加：S11 10 月 US 渠道退款率 > 15% 的 SKU ≥ 3 个
    s["s11_high_refund_skus"] = _scalar(conn, f"""
        WITH sales AS (SELECT oi.sku_id, SUM({_GMV}) AS gmv FROM orders o JOIN order_items oi ON oi.order_id = o.order_id
                       WHERE o.order_status = 'completed' AND o.market = 'US' AND o.order_date {_OCT} GROUP BY oi.sku_id),
             rf AS (SELECT oi.sku_id, SUM(r.refund_amount_cny) AS refund
                    FROM refunds r JOIN order_items oi ON oi.order_item_id = r.order_item_id
                    JOIN orders o ON o.order_id = r.order_id
                    WHERE r.refund_status = 'approved' AND o.market = 'US' AND o.order_date {_OCT} GROUP BY oi.sku_id)
        SELECT COUNT(*) FROM sales s JOIN rf ON rf.sku_id = s.sku_id WHERE rf.refund * 1.0 / NULLIF(s.gmv, 0) > 0.15""")
    assert s["s11_high_refund_skus"] >= 3, f"S11 高退款 SKU 不足: {s['s11_high_refund_skus']}"

    # 附加：S15 品类恰为 4 个合法值；S14 无 11 月及之后数据
    categories = {r[0] for r in conn.execute("SELECT DISTINCT category FROM order_items")}
    assert categories == set(CATEGORIES), f"S15 品类枚举不符: {categories}"
    assert _scalar(conn, "SELECT MIN(order_date) FROM orders") == _iso(START_DATE)
    assert _scalar(conn, "SELECT MAX(order_date) FROM orders") == _iso(END_DATE), "S14 数据应覆盖至 2026-10-31"
    assert _scalar(conn, "SELECT MAX(spend_date) FROM ad_spend") <= _iso(END_DATE)

    return s


# ---------------------------------------------------------------------------
# 标准答案（SPEC §1.5）
# ---------------------------------------------------------------------------

def _parse_sql_file(path: Path) -> dict:
    meta, body = {}, []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("-- ") and ":" in line and not body:
            key, value = line[3:].split(":", 1)
            meta[key.strip()] = value.strip()
        else:
            body.append(line)
    sql = "\n".join(body).strip()
    assert {"id", "description", "time_basis"} <= meta.keys(), f"{path.name} 缺少元数据头"
    return {**meta, "sql": sql}


def compute_ground_truth(conn: sqlite3.Connection, sql_dir: Path = GT_SQL_DIR) -> list[dict]:
    entries = []
    for path in sorted(sql_dir.glob("*.sql")):
        spec = _parse_sql_file(path)
        cur = conn.execute(spec["sql"])
        rows = [list(r) for r in cur.fetchall()]
        assert rows, f"{spec['id']} 标准 SQL 返回空结果"
        entries.append({
            "id": spec["id"],
            "description": spec["description"],
            "time_basis": spec["time_basis"],
            "sql": spec["sql"],
            "columns": [c[0] for c in cur.description],
            "rows": rows,
            "tolerance": GT_TOLERANCE,
        })
    return entries


def python_cross_check(ds: Dataset, gt: list[dict]) -> None:
    """不经 SQL，用内存数据独立重算核心量，与标准 SQL 结果比对（双算核验）。"""
    status = {o[0]: o[6] for o in ds.orders}
    order_date = {o[0]: o[3] for o in ds.orders}
    order_channel = {o[0]: o[4] for o in ds.orders}
    completed = {oid for oid, st in status.items() if st == "completed"}

    gmv = sum(q * p - disc for _, oid, _, _, _, q, p, _, disc in ds.items if oid in completed)
    platform_fee = sum(o[9] for o in ds.orders if o[0] in completed)
    shipping_fee = sum(o[10] for o in ds.orders if o[0] in completed)
    refund = sum(r[4] for r in ds.refunds if r[5] == "approved" and r[1] in completed)
    ad = sum(a[3] for a in ds.ad_spend)
    oct_gmv = defaultdict(float)
    for _, oid, _, _, _, q, p, _, disc in ds.items:
        if oid in completed and order_date[oid].startswith("2026-10"):
            oct_gmv[order_channel[oid]] += q * p - disc

    by_id = {e["id"]: e for e in gt}
    core = dict(zip(by_id["CORE_TOTALS"]["columns"], by_id["CORE_TOTALS"]["rows"][0]))
    expected = {"gmv": gmv, "platform_fee": platform_fee, "shipping_fee": shipping_fee,
                "approved_refund": refund, "ad_spend": ad}
    for key, value in expected.items():
        assert abs(core[key] - value) < GT_TOLERANCE, f"双算核验失败 {key}: SQL={core[key]} PY={value}"
    for channel, g, _ in by_id["S01"]["rows"]:
        assert abs(g - oct_gmv[channel]) < GT_TOLERANCE, f"双算核验失败 S01 {channel}"


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def existing_outputs_ok(db_path: Path, gt_path: Path) -> bool:
    """库可只读打开、4 张表齐全且有数据、标准答案为非空列表。"""
    if not (db_path.is_file() and gt_path.is_file()):
        return False
    try:
        conn = connect_ro(db_path)
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if not set(BUSINESS_TABLES) <= tables:
                return False
            if any(_scalar(conn, f"SELECT COUNT(*) FROM {t}") == 0 for t in BUSINESS_TABLES):
                return False
        finally:
            conn.close()
        gt = json.loads(gt_path.read_text(encoding="utf-8"))
        return isinstance(gt, list) and len(gt) > 0
    except (sqlite3.DatabaseError, ValueError, OSError):
        return False


def build(db_path: Path = DEFAULT_DB_PATH, gt_path: Path = DEFAULT_GT_PATH, seed: int = SEED) -> dict:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    gt_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_db = db_path.with_name(db_path.name + ".tmp")
    tmp_gt = gt_path.with_name(gt_path.name + ".tmp")

    ds = generate(seed)
    write_db(ds, tmp_db)
    try:
        conn = connect_ro(tmp_db)
        try:
            stats = check_pitfalls(conn)
            gt = compute_ground_truth(conn)
        finally:
            conn.close()
        python_cross_check(ds, gt)
    except BaseException:
        tmp_db.unlink(missing_ok=True)
        raise

    os.replace(tmp_db, db_path)
    tmp_gt.write_text(json.dumps(gt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_gt, gt_path)
    return stats


def run(db_path: Path, gt_path: Path, skip_if_exists: bool = False) -> str:
    if skip_if_exists and existing_outputs_ok(db_path, gt_path):
        return "skipped"
    build(db_path, gt_path)
    return "built"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--skip-if-exists", action="store_true", help="库与标准答案完整时跳过重建")
    group.add_argument("--force", action="store_true", help="无条件重建")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--ground-truth", type=Path, default=DEFAULT_GT_PATH)
    args = parser.parse_args(argv)

    result = run(args.db, args.ground_truth, skip_if_exists=args.skip_if_exists and not args.force)
    if result == "skipped":
        print(f"[generate_data] {args.db} 与 {args.ground_truth} 已存在且完整，跳过重建")
    else:
        print(f"[generate_data] 已生成 {args.db} 与 {args.ground_truth}（seed={SEED}），5 大脏坑断言全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
