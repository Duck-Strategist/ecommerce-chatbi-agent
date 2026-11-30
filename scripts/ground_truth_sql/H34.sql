-- id: H34
-- description: 留出集：2026 年 10 月毛利额（净销售额 - 已售成本）排名前 5 的 SKU
-- time_basis: order_date
WITH items AS (
    SELECT oi.sku_id, oi.sku_name,
           SUM(oi.qty * oi.unit_price_cny - oi.discount_cny) AS gmv,
           SUM(oi.qty * oi.unit_cost_cny)                    AS cogs
    FROM orders AS o
    JOIN order_items AS oi ON oi.order_id = o.order_id
    WHERE o.order_status = 'completed'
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
      AND o.order_date BETWEEN '2026-10-01' AND '2026-10-31'
    GROUP BY oi.sku_id
)
SELECT
    i.sku_id,
    i.sku_name,
    ROUND(i.gmv - COALESCE(rf.approved_refund, 0), 2)          AS net_revenue,
    ROUND(i.cogs, 2)                                           AS cogs,
    ROUND(i.gmv - COALESCE(rf.approved_refund, 0) - i.cogs, 2) AS gross_profit
FROM items AS i
LEFT JOIN rf ON rf.sku_id = i.sku_id
ORDER BY gross_profit DESC
LIMIT 5;
