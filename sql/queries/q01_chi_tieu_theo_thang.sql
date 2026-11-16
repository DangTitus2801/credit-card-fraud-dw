-- Q1. Chi tiêu, số giao dịch, số thẻ hoạt động theo tháng × kênh (L2 + đếm khóa nghiệp vụ trên dw)
-- Số thẻ hoạt động KHÔNG cộng được qua ngành/bang → tính lại COUNT(DISTINCT card_id).
WITH spend AS (
    SELECT p.month_key, k.channel_vi, sum(p.txn_count) AS txn_count, sum(p.amount_sum) AS amount_sum
    FROM mart.agg_portfolio_monthly p
    JOIN dw.dim_category k ON k.category_key = p.category_key
    GROUP BY 1, 2
), act AS (
    SELECT d.month_key, k.channel_vi, count(DISTINCT c.card_id) AS active_cards
    FROM dw.fact_card_transaction f
    JOIN dw.dim_date d ON d.date_key = f.date_key
    JOIN dw.dim_card c ON c.card_key = f.card_key
    JOIN dw.dim_category k ON k.category_key = f.category_key
    GROUP BY 1, 2
)
SELECT s.month_key, s.channel_vi, s.txn_count, s.amount_sum, a.active_cards,
       round(s.amount_sum / s.txn_count, 2) AS avg_txn
FROM spend s JOIN act a USING (month_key, channel_vi)
ORDER BY 1, 2;
