-- id: H37
-- description: 留出集：Tmall 渠道 10 月有效下单客户数与已完成订单量（问法为中文简称“天猫”）
-- time_basis: order_date
SELECT
    COUNT(DISTINCT customer_id) AS active_customers,
    COUNT(DISTINCT order_id)    AS order_count
FROM orders
WHERE order_status = 'completed'
  AND channel = 'Tmall'
  AND order_date BETWEEN '2026-10-01' AND '2026-10-31';
