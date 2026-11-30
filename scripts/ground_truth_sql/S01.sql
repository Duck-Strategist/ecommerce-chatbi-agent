-- id: S01
-- description: 2026年10月各渠道 GMV 与已完成订单量（completed，按 GMV 降序）
-- time_basis: order_date
SELECT
    o.channel,
    ROUND(SUM(oi.qty * oi.unit_price_cny - oi.discount_cny), 2) AS gmv,
    COUNT(DISTINCT o.order_id)                                   AS order_count
FROM orders AS o
JOIN order_items AS oi ON oi.order_id = o.order_id
WHERE o.order_status = 'completed'
  AND o.order_date BETWEEN '2026-10-01' AND '2026-10-31'
GROUP BY o.channel
ORDER BY gmv DESC;
