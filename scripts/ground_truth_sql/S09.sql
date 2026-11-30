-- id: S09
-- description: Douyin 渠道 9 月与 10 月毛利率及环比变化（百分点 pp，非增长率）
-- time_basis: order_date
WITH items AS (
    SELECT
        strftime('%Y-%m', o.order_date)                   AS month,
        SUM(oi.qty * oi.unit_price_cny - oi.discount_cny) AS gmv,
        SUM(oi.qty * oi.unit_cost_cny)                    AS cogs
    FROM orders AS o
    JOIN order_items AS oi ON oi.order_id = o.order_id
    WHERE o.order_status = 'completed'
      AND o.channel = 'Douyin'
      AND o.order_date BETWEEN '2026-09-01' AND '2026-10-31'
    GROUP BY month
),
rf AS (
    SELECT strftime('%Y-%m', o.order_date) AS month, SUM(r.refund_amount_cny) AS approved_refund
    FROM refunds AS r
    JOIN orders AS o ON o.order_id = r.order_id
    WHERE r.refund_status = 'approved'
      AND o.order_status = 'completed'
      AND o.channel = 'Douyin'
      AND o.order_date BETWEEN '2026-09-01' AND '2026-10-31'
    GROUP BY month
),
rate AS (
    SELECT
        i.month,
        (i.gmv - COALESCE(rf.approved_refund, 0) - i.cogs) * 1.0
            / NULLIF(i.gmv - COALESCE(rf.approved_refund, 0), 0) AS gross_margin_rate
    FROM items AS i
    LEFT JOIN rf ON rf.month = i.month
)
SELECT
    ROUND(MAX(CASE WHEN month = '2026-09' THEN gross_margin_rate END), 4) AS sep_gross_margin_rate,
    ROUND(MAX(CASE WHEN month = '2026-10' THEN gross_margin_rate END), 4) AS oct_gross_margin_rate,
    ROUND((MAX(CASE WHEN month = '2026-10' THEN gross_margin_rate END)
         - MAX(CASE WHEN month = '2026-09' THEN gross_margin_rate END)) * 100, 2) AS change_pp
FROM rate;
