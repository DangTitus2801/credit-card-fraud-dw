-- R7. 14 mã ngành → nhóm ngành tiếng Việt + kênh (online/tại điểm bán)
SELECT k.category_code AS truoc, k.category_group_vi, k.channel_vi, count(f.trans_num) AS n_txn
FROM dw.dim_category k LEFT JOIN dw.fact_card_transaction f ON f.category_key = k.category_key
WHERE k.category_key > 0 GROUP BY 1, 2, 3 ORDER BY 2, 1;
