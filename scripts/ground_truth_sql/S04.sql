-- id: S04
-- description: Amazon_US 10 月客单价 customer_aov = 净销售额 / 有效下单客户数
-- time_basis: order_date
WITH g AS (
    SELECT
        SUM(oi.qty * oi.unit_price_cny - oi.discount_cny) AS gmv,
        COUNT(DISTINCT o.customer_id)                     AS active_customers
    FROM orders AS o
    JOIN order_items AS oi ON oi.order_id = o.order_id
    WHERE o.order_status = 'completed'
      AND o.channel = 'Amazon_US'
      AND o.order_date BETWEEN '2026-10-01' AND '2026-10-31'
),
rf AS (
    SELECT SUM(r.refund_amount_cny) AS approved_refund
    FROM refunds AS r
    JOIN orders AS o ON o.order_id = r.order_id
    WHERE r.refund_status = 'approved'
      AND o.order_status = 'completed'
      AND o.channel = 'Amazon_US'
      AND o.order_date BETWEEN '2026-10-01' AND '2026-10-31'
)
SELECT
    ROUND(g.gmv, 2)                                   AS gmv,
    ROUND(COALESCE(rf.approved_refund, 0), 2)         AS approved_refund,
    ROUND(g.gmv - COALESCE(rf.approved_refund, 0), 2) AS net_revenue,
    g.active_customers,
    ROUND((g.gmv - COALESCE(rf.approved_refund, 0)) * 1.0 / NULLIF(g.active_customers, 0), 2) AS customer_aov
FROM g CROSS JOIN rf;
