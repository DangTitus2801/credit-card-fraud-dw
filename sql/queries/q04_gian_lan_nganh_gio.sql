-- Q4. Tổn thất gian lận theo ngành × giờ; tỷ lệ theo số lượng và theo giá trị (drill-across 2 fact qua mart)
SELECT k.category_code, m.time_key AS hour,
       sum(m.n_fraud_confirmed) AS n_fraud, sum(m.fraud_amount) AS fraud_amount,
       round(sum(m.n_fraud_confirmed)::numeric / nullif(sum(m.n_txn), 0) * 10000, 1) AS fraud_rate_bps_count,
       round(sum(m.fraud_amount) / nullif(sum(m.amount_sum), 0) * 10000, 1) AS fraud_rate_bps_amount
FROM mart.mart_fraud_monthly m
JOIN dw.dim_category k ON k.category_key = m.category_key
GROUP BY 1, 2
ORDER BY fraud_amount DESC
LIMIT 15;
