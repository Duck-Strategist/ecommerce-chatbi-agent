-- id: S06
-- description: 10 月各渠道平台佣金与运费总额（completed，orders 单表聚合，不 JOIN 明细）
-- time_basis: order_date
SELECT
    channel,
    ROUND(SUM(platform_fee_cny), 2) AS platform_fee,
    ROUND(SUM(shipping_fee_cny), 2) AS shipping_fee
FROM orders
WHERE order_status = 'completed'
  AND order_date BETWEEN '2026-10-01' AND '2026-10-31'
GROUP BY channel
ORDER BY channel;
