-- id: H32
-- description: 留出集：10 月各渠道客单价（净销售额/有效下单客户数）与笔单价（净销售额/已完成订单量）
-- time_basis: order_date
WITH items AS (
    SELECT o.channel,
           SUM(oi.qty * oi.unit_price_cny - oi.discount_cny) AS gmv
    FROM orders AS o
    JOIN order_items AS oi ON oi.order_id = o.order_id
    WHERE o.order_status = 'completed'
      AND o.order_date BETWEEN '2026-10-01' AND '2026-10-31'
    GROUP BY o.channel
),
cnt AS (
    SELECT channel, COUNT(DISTINCT customer_id) AS active_customers, COUNT(DISTINCT order_id) AS order_count
    FROM orders
    WHERE order_status = 'completed'
      AND order_date BETWEEN '2026-10-01' AND '2026-10-31'
    GROUP BY channel
),
rf AS (
    SELECT o.channel, SUM(r.refund_amount_cny) AS approved_refund
    FROM refunds AS r
    JOIN orders AS o ON o.order_id = r.order_id
    WHERE r.refund_status = 'approved'
      AND o.order_status = 'completed'
      AND o.order_date BETWEEN '2026-10-01' AND '2026-10-31'
    GROUP BY o.channel
)
SELECT
    i.channel,
    ROUND(i.gmv - COALESCE(rf.approved_refund, 0), 2) AS net_revenue,
    c.active_customers,
    c.order_count,
    ROUND((i.gmv - COALESCE(rf.approved_refund, 0)) * 1.0 / NULLIF(c.active_customers, 0), 2) AS customer_aov,
    ROUND((i.gmv - COALESCE(rf.approved_refund, 0)) * 1.0 / NULLIF(c.order_count, 0), 2)      AS order_aov
FROM items AS i
JOIN cnt AS c ON c.channel = i.channel
LEFT JOIN rf ON rf.channel = i.channel
ORDER BY i.channel;
