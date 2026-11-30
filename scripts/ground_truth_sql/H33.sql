-- id: H33
-- description: 留出集：2026 年 6 月（618 大促）各品类销量（件数），按销量降序
-- time_basis: order_date
SELECT
    oi.category,
    SUM(oi.qty) AS sales_volume
FROM orders AS o
JOIN order_items AS oi ON oi.order_id = o.order_id
WHERE o.order_status = 'completed'
  AND o.order_date BETWEEN '2026-06-01' AND '2026-06-30'
GROUP BY oi.category
ORDER BY sales_volume DESC;
