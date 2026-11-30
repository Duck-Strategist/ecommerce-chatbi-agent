-- id: CORE_TOTALS
-- description: 全量核心量（completed 订单 GMV、订单级费用、有效退款、广告费），用于 Python 双算核验
-- time_basis: order_date
SELECT
    (SELECT ROUND(SUM(oi.qty * oi.unit_price_cny - oi.discount_cny), 2)
       FROM orders AS o JOIN order_items AS oi ON oi.order_id = o.order_id
      WHERE o.order_status = 'completed')                                                  AS gmv,
    (SELECT ROUND(SUM(platform_fee_cny), 2) FROM orders WHERE order_status = 'completed') AS platform_fee,
    (SELECT ROUND(SUM(shipping_fee_cny), 2) FROM orders WHERE order_status = 'completed') AS shipping_fee,
    (SELECT ROUND(SUM(r.refund_amount_cny), 2)
       FROM refunds AS r JOIN orders AS o ON o.order_id = r.order_id
      WHERE r.refund_status = 'approved' AND o.order_status = 'completed')                 AS approved_refund,
    (SELECT ROUND(SUM(ad_spend_cny), 2) FROM ad_spend)                                     AS ad_spend;
