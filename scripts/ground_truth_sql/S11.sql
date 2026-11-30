-- id: S11
-- description: 10 月跨境(US)渠道中退款率 > 15% 且 GMV 排名前 3 的 SKU
-- time_basis: order_date
WITH sales AS (
    SELECT oi.sku_id, oi.sku_name, SUM(oi.qty * oi.unit_price_cny - oi.discount_cny) AS gmv
    FROM orders AS o
    JOIN order_items AS oi ON oi.order_id = o.order_id
    WHERE o.order_status = 'completed'
      AND o.market = 'US'
      AND o.order_date BETWEEN '2026-10-01' AND '2026-10-31'
    GROUP BY oi.sku_id, oi.sku_name
),
rf AS (
    SELECT oi.sku_id, SUM(r.refund_amount_cny) AS approved_refund
    FROM refunds AS r
    JOIN order_items AS oi ON oi.order_item_id = r.order_item_id
    JOIN orders AS o ON o.order_id = r.order_id
    WHERE r.refund_status = 'approved'
      AND o.order_status = 'completed'
      AND o.market = 'US'
      AND o.order_date BETWEEN '2026-10-01' AND '2026-10-31'
    GROUP BY oi.sku_id
)
SELECT
    s.sku_id,
    s.sku_name,
    ROUND(s.gmv, 2)                           AS gmv,
    ROUND(COALESCE(rf.approved_refund, 0), 2) AS approved_refund,
    ROUND(COALESCE(rf.approved_refund, 0) * 1.0 / NULLIF(s.gmv, 0), 4) AS refund_rate
FROM sales AS s
LEFT JOIN rf ON rf.sku_id = s.sku_id
WHERE COALESCE(rf.approved_refund, 0) * 1.0 / NULLIF(s.gmv, 0) > 0.15
ORDER BY s.gmv DESC
LIMIT 3;
