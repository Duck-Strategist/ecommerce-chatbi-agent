-- id: H39
-- description: 留出集：10 月「3C配件」「家居日用」品类毛利率（问法为“3C”“家居”简称）
-- time_basis: order_date
WITH items AS (
    SELECT oi.category,
           SUM(oi.qty * oi.unit_price_cny - oi.discount_cny) AS gmv,
           SUM(oi.qty * oi.unit_cost_cny)                    AS cogs
    FROM orders AS o
    JOIN order_items AS oi ON oi.order_id = o.order_id
    WHERE o.order_status = 'completed'
      AND oi.category IN ('3C配件', '家居日用')
      AND o.order_date BETWEEN '2026-10-01' AND '2026-10-31'
    GROUP BY oi.category
),
rf AS (
    SELECT oi.category, SUM(r.refund_amount_cny) AS approved_refund
    FROM refunds AS r
    JOIN order_items AS oi ON oi.order_item_id = r.order_item_id
    JOIN orders AS o ON o.order_id = r.order_id
    WHERE r.refund_status = 'approved'
      AND o.order_status = 'completed'
      AND oi.category IN ('3C配件', '家居日用')
      AND o.order_date BETWEEN '2026-10-01' AND '2026-10-31'
    GROUP BY oi.category
)
SELECT
    i.category,
    ROUND(i.gmv - COALESCE(rf.approved_refund, 0), 2) AS net_revenue,
    ROUND(i.cogs, 2)                                  AS cogs,
    ROUND((i.gmv - COALESCE(rf.approved_refund, 0) - i.cogs) * 1.0
          / NULLIF(i.gmv - COALESCE(rf.approved_refund, 0), 0), 4) AS gross_margin_rate
FROM items AS i
LEFT JOIN rf ON rf.category = i.category
ORDER BY i.category;
