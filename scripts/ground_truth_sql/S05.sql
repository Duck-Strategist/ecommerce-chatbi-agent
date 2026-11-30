-- id: S05
-- description: 2026年5-10月「小家电」品类月度 GMV 趋势（按月正序）
-- time_basis: order_date
SELECT
    strftime('%Y-%m', o.order_date)                             AS month,
    ROUND(SUM(oi.qty * oi.unit_price_cny - oi.discount_cny), 2) AS gmv
FROM orders AS o
JOIN order_items AS oi ON oi.order_id = o.order_id
WHERE o.order_status = 'completed'
  AND oi.category = '小家电'
  AND o.order_date BETWEEN '2026-05-01' AND '2026-10-31'
GROUP BY month
ORDER BY month;
