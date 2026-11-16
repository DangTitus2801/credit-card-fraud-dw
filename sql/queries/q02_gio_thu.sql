-- Q2. Giờ nào, thứ nào chi tiêu nhiều nhất (top 10 ô giờ × thứ)
SELECT d.day_name_vi, t.hour_label, count(*) AS txn_count, sum(f.amount_usd) AS amount_sum
FROM dw.fact_card_transaction f
JOIN dw.dim_date d ON d.date_key = f.date_key
JOIN dw.dim_time t ON t.time_key = f.time_key
GROUP BY d.day_of_week, d.day_name_vi, t.time_key, t.hour_label
ORDER BY amount_sum DESC
LIMIT 10;
