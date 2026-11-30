-- id: S10
-- description: 9 月下单订单截至 10 月底累计的有效金额退款率（退款日可跨入 10 月，不锁死在 9 月）
-- time_basis: order_date（订单）+ refund_date <= 2026-10-31
WITH g AS (
    SELECT SUM(oi.qty * oi.unit_price_cny - oi.discount_cny) AS gmv
    FROM orders AS o
    JOIN order_items AS oi ON oi.order_id = o.order_id
    WHERE o.order_status = 'completed'
      AND o.order_date BETWEEN '2026-09-01' AND '2026-09-30'
),
rf AS (
    SELECT SUM(r.refund_amount_cny) AS approved_refund
    FROM refunds AS r
    JOIN orders AS o ON o.order_id = r.order_id
    WHERE r.refund_status = 'approved'
      AND o.order_status = 'completed'
      AND o.order_date BETWEEN '2026-09-01' AND '2026-09-30'
      AND r.refund_date <= '2026-10-31'
)
SELECT
    ROUND(g.gmv, 2)                           AS gmv,
    ROUND(COALESCE(rf.approved_refund, 0), 2) AS approved_refund,
    ROUND(COALESCE(rf.approved_refund, 0) * 1.0 / NULLIF(g.gmv, 0), 4) AS refund_rate
FROM g CROSS JOIN rf;
