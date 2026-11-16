-- R9. distance_km = haversine(tọa độ chủ thẻ S1, tọa độ merchant S1), lưu trên fact; dim_merchant không có tọa độ
SELECT trans_num, distance_km FROM dw.fact_card_transaction WHERE date_key = 20200315 ORDER BY txn_ts LIMIT 5;
SELECT min(distance_km), round(avg(distance_km), 2) AS avg_km, max(distance_km),
       count(*) FILTER (WHERE distance_km IS NULL) AS null_do_dq05
FROM dw.fact_card_transaction;
