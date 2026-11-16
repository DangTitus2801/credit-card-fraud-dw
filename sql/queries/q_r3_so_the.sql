-- R3. PAN → card_token (SHA-256 có salt) + pan_masked; không lưu số thẻ đầy đủ. Trước: cc_num trong file S1.
SELECT card_id, length(card_token) AS token_len, pan_masked, brand FROM dw.dim_card WHERE card_key > 0 ORDER BY card_key LIMIT 5;
-- Không cột nào trong dw/mart/ml/audit tên cc_num/pan:
SELECT table_schema, table_name, column_name FROM information_schema.columns
WHERE table_schema IN ('dw', 'mart', 'ml', 'audit') AND column_name IN ('cc_num', 'pan');
