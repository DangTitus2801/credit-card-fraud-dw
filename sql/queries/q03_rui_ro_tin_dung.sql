-- Q3. Utilization và tỷ lệ DPD30 theo hạng thẻ × hạng tín dụng (mini-dimension gắn theo kỳ sao kê), năm 2020
SELECT card_tier, credit_score_band,
       round(sum(total_balance) / nullif(sum(total_limit), 0), 4) AS utilization,
       sum(n_dpd30) AS n_dpd30,
       round(sum(n_dpd30)::numeric / nullif(sum(n_cards), 0), 4) AS dpd30_rate
FROM mart.mart_credit_risk_monthly
WHERE month_key BETWEEN 202001 AND 202012
GROUP BY 1, 2
ORDER BY 1, 2;
