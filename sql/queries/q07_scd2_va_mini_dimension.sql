-- Q7. SCD2: một khách chuyển nhà – các phiên bản và giao dịch trước/sau ngày chuyển gắn đúng phiên bản.
WITH mover AS (
    SELECT customer_id FROM dw.dim_customer WHERE version = 2 ORDER BY customer_id LIMIT 1
)
SELECT cu.customer_id, cu.version, cu.valid_from, cu.valid_to, cu.is_current, cu.city, cu.state, cu.job,
       count(f.trans_num) AS n_txn, min(f.txn_ts) AS first_txn, max(f.txn_ts) AS last_txn
FROM dw.dim_customer cu
LEFT JOIN dw.fact_card_transaction f ON f.customer_key = cu.customer_key
WHERE cu.customer_id IN (SELECT customer_id FROM mover)
GROUP BY 1, 2, 3, 4, 5, 6, 7, 8
ORDER BY cu.version;

-- Mini-dimension: profile_key của cùng một thẻ thay đổi theo kỳ sao kê khi điểm tín dụng/thu nhập đổi band.
SELECT c.card_id, s.statement_date_key, p.age_band, p.income_band, p.credit_score_band, s.utilization_ratio
FROM dw.fact_statement_monthly s
JOIN dw.dim_card c ON c.card_key = s.card_key
JOIN dw.dim_customer_profile p ON p.profile_key = s.profile_key
WHERE c.card_id = (SELECT c2.card_id FROM dw.fact_statement_monthly s2 JOIN dw.dim_card c2 ON c2.card_key = s2.card_key
                   GROUP BY 1 HAVING count(DISTINCT s2.profile_key) > 1 ORDER BY 1 LIMIT 1)
ORDER BY s.statement_date_key;
