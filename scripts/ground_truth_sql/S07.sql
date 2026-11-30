-- id: S07
-- description: 10 月各品类净销售额、广告花费与广告 ROI（三个 CTE 预聚合后 LEFT JOIN；无投流品类 ROI 为 NULL）
-- time_basis: order_date（销售与退款）/ spend_date（广告）
WITH sales AS (
    SELECT oi.category, SUM(oi.qty * oi.unit_price_cny - oi.discount_cny) AS gmv
    FROM orders AS o
    JOIN order_items AS oi ON oi.order_id = o.order_id
    WHERE o.order_status = 'completed'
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
      AND o.order_date BETWEEN '2026-10-01' AND '2026-10-31'
    GROUP BY oi.category
),
ads AS (
    SELECT category, SUM(ad_spend_cny) AS ad_spend
    FROM ad_spend
    WHERE spend_date BETWEEN '2026-10-01' AND '2026-10-31'
    GROUP BY category
)
SELECT
    s.category,
    ROUND(s.gmv - COALESCE(rf.approved_refund, 0), 2) AS net_revenue,
    ROUND(COALESCE(a.ad_spend, 0), 2)                 AS ad_spend_cny,
    ROUND((s.gmv - COALESCE(rf.approved_refund, 0)) * 1.0 / NULLIF(COALESCE(a.ad_spend, 0), 0), 4) AS ad_roi
FROM sales AS s
LEFT JOIN rf ON rf.category = s.category
LEFT JOIN ads AS a ON a.category = s.category
ORDER BY s.category;
