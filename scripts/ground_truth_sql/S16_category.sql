-- id: S16_category
-- description: TikTok_US 9 月 vs 10 月按品类下钻（GMV、有效退款、金额退款率、广告费）
-- time_basis: order_date（销售与退款）/ spend_date（广告）
WITH sales AS (
    SELECT strftime('%Y-%m', o.order_date) AS month, oi.category,
           SUM(oi.qty * oi.unit_price_cny - oi.discount_cny) AS gmv
    FROM orders AS o
    JOIN order_items AS oi ON oi.order_id = o.order_id
    WHERE o.order_status = 'completed'
      AND o.channel = 'TikTok_US'
      AND o.order_date BETWEEN '2026-09-01' AND '2026-10-31'
    GROUP BY month, oi.category
),
rf AS (
    SELECT strftime('%Y-%m', o.order_date) AS month, oi.category, SUM(r.refund_amount_cny) AS approved_refund
    FROM refunds AS r
    JOIN order_items AS oi ON oi.order_item_id = r.order_item_id
    JOIN orders AS o ON o.order_id = r.order_id
    WHERE r.refund_status = 'approved'
      AND o.order_status = 'completed'
      AND o.channel = 'TikTok_US'
      AND o.order_date BETWEEN '2026-09-01' AND '2026-10-31'
    GROUP BY month, oi.category
),
ads AS (
    SELECT strftime('%Y-%m', spend_date) AS month, category, SUM(ad_spend_cny) AS ad_spend
    FROM ad_spend
    WHERE channel = 'TikTok_US'
      AND spend_date BETWEEN '2026-09-01' AND '2026-10-31'
    GROUP BY month, category
)
SELECT
    s.month,
    s.category,
    ROUND(s.gmv, 2)                           AS gmv,
    ROUND(COALESCE(rf.approved_refund, 0), 2) AS approved_refund,
    ROUND(COALESCE(rf.approved_refund, 0) * 1.0 / NULLIF(s.gmv, 0), 4) AS refund_rate,
    ROUND(COALESCE(a.ad_spend, 0), 2)         AS ad_spend_cny
FROM sales AS s
LEFT JOIN rf ON rf.month = s.month AND rf.category = s.category
LEFT JOIN ads AS a ON a.month = s.month AND a.category = s.category
ORDER BY s.month, s.category;
