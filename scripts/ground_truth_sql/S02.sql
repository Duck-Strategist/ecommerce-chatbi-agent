-- id: S02
-- description: 2026年Q3（7-9月）国内(CN)与美国跨境(US)市场净销售额（GMV 与有效退款分别 CTE 聚合后相减）
-- time_basis: order_date
WITH g AS (
    SELECT o.market, SUM(oi.qty * oi.unit_price_cny - oi.discount_cny) AS gmv
    FROM orders AS o
    JOIN order_items AS oi ON oi.order_id = o.order_id
    WHERE o.order_status = 'completed'
      AND o.order_date BETWEEN '2026-07-01' AND '2026-09-30'
    GROUP BY o.market
),
rf AS (
    SELECT o.market, SUM(r.refund_amount_cny) AS approved_refund
    FROM refunds AS r
    JOIN orders AS o ON o.order_id = r.order_id
    WHERE r.refund_status = 'approved'
      AND o.order_status = 'completed'
      AND o.order_date BETWEEN '2026-07-01' AND '2026-09-30'
    GROUP BY o.market
)
SELECT
    g.market,
    ROUND(g.gmv, 2)                                   AS gmv,
    ROUND(COALESCE(rf.approved_refund, 0), 2)         AS approved_refund,
    ROUND(g.gmv - COALESCE(rf.approved_refund, 0), 2) AS net_revenue
FROM g
LEFT JOIN rf ON rf.market = g.market
ORDER BY g.market;
