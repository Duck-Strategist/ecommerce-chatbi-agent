-- id: H35
-- description: 留出集：2026 年 8–10 月「个护美妆」品类月度净销售额（问法为“近3个月”“美妆”）
-- time_basis: order_date
WITH sales AS (
    SELECT strftime('%Y-%m', o.order_date) AS month,
           SUM(oi.qty * oi.unit_price_cny - oi.discount_cny) AS gmv
    FROM orders AS o
    JOIN order_items AS oi ON oi.order_id = o.order_id
    WHERE o.order_status = 'completed'
      AND oi.category = '个护美妆'
      AND o.order_date BETWEEN '2026-08-01' AND '2026-10-31'
    GROUP BY month
),
rf AS (
    SELECT strftime('%Y-%m', o.order_date) AS month, SUM(r.refund_amount_cny) AS approved_refund
    FROM refunds AS r
    JOIN order_items AS oi ON oi.order_item_id = r.order_item_id
    JOIN orders AS o ON o.order_id = r.order_id
    WHERE r.refund_status = 'approved'
      AND o.order_status = 'completed'
      AND oi.category = '个护美妆'
      AND o.order_date BETWEEN '2026-08-01' AND '2026-10-31'
    GROUP BY month
)
SELECT
    s.month,
    ROUND(s.gmv - COALESCE(rf.approved_refund, 0), 2) AS net_revenue
FROM sales AS s
LEFT JOIN rf ON rf.month = s.month
ORDER BY s.month;
