-- id: S03_refund_date
-- description: 10 月实际发生（按退款日）的有效退款中，金额前 3 的退款原因及占比（S03 的另一时间口径）
-- time_basis: refund_date
WITH base AS (
    SELECT refund_reason, refund_amount_cny
    FROM refunds
    WHERE refund_status = 'approved'
      AND refund_date BETWEEN '2026-10-01' AND '2026-10-31'
)
SELECT
    refund_reason,
    ROUND(SUM(refund_amount_cny), 2) AS refund_amount,
    ROUND(SUM(refund_amount_cny) * 1.0 / NULLIF((SELECT SUM(refund_amount_cny) FROM base), 0), 4) AS share
FROM base
GROUP BY refund_reason
ORDER BY refund_amount DESC
LIMIT 3;
