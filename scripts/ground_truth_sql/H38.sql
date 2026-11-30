-- id: H38
-- description: 留出集：2026 年 5–10 月全平台累计运费总额与平台佣金总额（orders 单表聚合，防 1:N 膨胀）
-- time_basis: order_date
SELECT
    ROUND(SUM(shipping_fee_cny), 2) AS shipping_fee,
    ROUND(SUM(platform_fee_cny), 2) AS platform_fee
FROM orders
WHERE order_status = 'completed'
  AND order_date BETWEEN '2026-05-01' AND '2026-10-31';
