-- id: H36
-- description: 留出集：2026 年 10 月实际退款支出（按退款日 refund_date 统计的有效退款额）最高的渠道
-- time_basis: refund_date
SELECT
    o.channel,
    ROUND(SUM(r.refund_amount_cny), 2) AS approved_refund
FROM refunds AS r
JOIN orders AS o ON o.order_id = r.order_id
WHERE r.refund_status = 'approved'
  AND r.refund_date BETWEEN '2026-10-01' AND '2026-10-31'
GROUP BY o.channel
ORDER BY approved_refund DESC
LIMIT 1;
