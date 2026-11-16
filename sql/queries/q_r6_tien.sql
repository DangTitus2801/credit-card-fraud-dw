-- R6. S4 lưu tiền bằng cents (integer) → numeric(14,2) USD. Trước: file s4_billing/statements_YYYYMM.csv
SELECT s.source_row_id, s.purchase_amount, s.closing_balance, s.credit_limit, s.min_payment_due
FROM dw.fact_statement_monthly s ORDER BY s.statement_date_key, s.source_row_id LIMIT 5;
