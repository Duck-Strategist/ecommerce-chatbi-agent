-- id: S08
-- description: 2026年10月各渠道经营贡献利润及明细（净销售额、成本、平台费、运费、广告费；按利润降序）
-- time_basis: order_date（销售、退款、费用）/ spend_date（广告）
WITH items AS (
    SELECT
        o.channel,
        SUM(oi.qty * oi.unit_price_cny - oi.discount_cny) AS gmv,
        SUM(oi.qty * oi.unit_cost_cny)                    AS cogs
    FROM orders AS o
    JOIN order_items AS oi ON oi.order_id = o.order_id
    WHERE o.order_status = 'completed'
      AND o.order_date BETWEEN '2026-10-01' AND '2026-10-31'
    GROUP BY o.channel
),
rf AS (
    SELECT o.channel, SUM(r.refund_amount_cny) AS approved_refund
    FROM refunds AS r
    JOIN orders AS o ON o.order_id = r.order_id
    WHERE r.refund_status = 'approved'
      AND o.order_status = 'completed'
      AND o.order_date BETWEEN '2026-10-01' AND '2026-10-31'
    GROUP BY o.channel
),
fees AS (
    SELECT channel, SUM(platform_fee_cny) AS platform_fee, SUM(shipping_fee_cny) AS shipping_fee
    FROM orders
    WHERE order_status = 'completed'
      AND order_date BETWEEN '2026-10-01' AND '2026-10-31'
    GROUP BY channel
),
ads AS (
    SELECT channel, SUM(ad_spend_cny) AS ad_spend
    FROM ad_spend
    WHERE spend_date BETWEEN '2026-10-01' AND '2026-10-31'
    GROUP BY channel
),
m AS (
    SELECT
        i.channel,
        i.gmv - COALESCE(rf.approved_refund, 0) AS net_revenue,
        i.cogs,
        f.platform_fee,
        f.shipping_fee,
        COALESCE(a.ad_spend, 0)                 AS ad_spend
    FROM items AS i
    LEFT JOIN rf ON rf.channel = i.channel
    LEFT JOIN fees AS f ON f.channel = i.channel
    LEFT JOIN ads AS a ON a.channel = i.channel
)
SELECT
    channel,
    ROUND(net_revenue, 2)  AS net_revenue,
    ROUND(cogs, 2)         AS cogs,
    ROUND(platform_fee, 2) AS platform_fee,
    ROUND(shipping_fee, 2) AS shipping_fee,
    ROUND(ad_spend, 2)     AS ad_spend,
    ROUND(net_revenue - cogs - platform_fee - shipping_fee - ad_spend, 2) AS contribution_profit
FROM m
ORDER BY contribution_profit DESC;
