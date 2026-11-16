-- R1. txn_ts lấy từ trans_date_trans_time; unix_time lệch 7 năm chỉ dùng để kiểm tra (DQ03), không vào dw.
-- Trước: cột unix_time trong file S1 (xem docs/results/rules_before_after.md). Sau:
SELECT f.trans_num, f.txn_ts, f.date_key, f.time_key, f.source_row_id
FROM dw.fact_card_transaction f WHERE f.date_key = 20200315 ORDER BY f.txn_ts LIMIT 5;
-- Không có cột unix_time trong dw:
SELECT count(*) AS n_unix_cols FROM information_schema.columns WHERE table_schema = 'dw' AND column_name = 'unix_time';
