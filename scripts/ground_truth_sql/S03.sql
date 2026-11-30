-- id: S03
-- description: 10 月下单订单的有效退款中，金额前 3 的退款原因及占比（默认按订单下单日归属）
-- time_basis: order_date
WITH base AS (
    SELECT r.refund_reason, r.refund_amount_cny
    FROM refunds AS r
    JOIN orders AS o ON o.order_id = r.order_id
    WHERE r.refund_status = 'approved'
      AND o.order_status = 'completed'
      AND o.order_date BETWEEN '2026-10-01' AND '2026-10-31'
)
SELECT
    refund_reason,
    ROUND(SUM(refund_amount_cny), 2) AS refund_amount,
    ROUND(SUM(refund_amount_cny) * 1.0 / NULLIF((SELECT SUM(refund_amount_cny) FROM base), 0), 4) AS share
FROM base
GROUP BY refund_reason
ORDER BY refund_amount DESC
LIMIT 3;
