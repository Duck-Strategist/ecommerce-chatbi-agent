-- id: H40
-- description: 留出集：2026 年 10 月 TikTok_US 与 Amazon_US 的渠道级广告 ROI（净销售额 / 广告花费）
-- time_basis: order_date（销售、退款）/ spend_date（广告）
WITH sales AS (
    SELECT o.channel, SUM(oi.qty * oi.unit_price_cny - oi.discount_cny) AS gmv
    FROM orders AS o
    JOIN order_items AS oi ON oi.order_id = o.order_id
    WHERE o.order_status = 'completed'
      AND o.channel IN ('TikTok_US', 'Amazon_US')
      AND o.order_date BETWEEN '2026-10-01' AND '2026-10-31'
    GROUP BY o.channel
),
rf AS (
    SELECT o.channel, SUM(r.refund_amount_cny) AS approved_refund
    FROM refunds AS r
    JOIN orders AS o ON o.order_id = r.order_id
    WHERE r.refund_status = 'approved'
      AND o.order_status = 'completed'
      AND o.channel IN ('TikTok_US', 'Amazon_US')
      AND o.order_date BETWEEN '2026-10-01' AND '2026-10-31'
    GROUP BY o.channel
),
ads AS (
    SELECT channel, SUM(ad_spend_cny) AS ad_spend
    FROM ad_spend
    WHERE channel IN ('TikTok_US', 'Amazon_US')
      AND spend_date BETWEEN '2026-10-01' AND '2026-10-31'
    GROUP BY channel
)
SELECT
    s.channel,
    ROUND(s.gmv - COALESCE(rf.approved_refund, 0), 2) AS net_revenue,
    ROUND(COALESCE(a.ad_spend, 0), 2)                 AS ad_spend_cny,
    ROUND((s.gmv - COALESCE(rf.approved_refund, 0)) * 1.0 / NULLIF(COALESCE(a.ad_spend, 0), 0), 4) AS ad_roi
FROM sales AS s
LEFT JOIN rf ON rf.channel = s.channel
LEFT JOIN ads AS a ON a.channel = s.channel
ORDER BY s.channel;
