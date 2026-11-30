-- id: H02
-- description: 留出集：10 月跨境(US) GMV 排名前 20 的 SKU 中退款率 > 10% 的 SKU（先排名取前 20，再在其中筛选；与 S11 的先筛选后排名相反）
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
),
top20 AS (
    SELECT sku_id, sku_name, gmv, RANK() OVER (ORDER BY gmv DESC) AS gmv_rank
    FROM sales
)
SELECT
    t.sku_id,
    t.sku_name,
    t.gmv_rank,
    ROUND(t.gmv, 2)                           AS gmv,
    ROUND(COALESCE(rf.approved_refund, 0), 2) AS approved_refund,
    ROUND(COALESCE(rf.approved_refund, 0) * 1.0 / NULLIF(t.gmv, 0), 4) AS refund_rate
FROM top20 AS t
LEFT JOIN rf ON rf.sku_id = t.sku_id
WHERE t.gmv_rank <= 20
  AND COALESCE(rf.approved_refund, 0) * 1.0 / NULLIF(t.gmv, 0) > 0.10
ORDER BY t.gmv_rank;
