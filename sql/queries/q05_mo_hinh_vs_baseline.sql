-- Q5. Precision/recall theo tháng của từng mô hình so với baseline r1; chỉ kết luận trên tháng mature
SELECT pm.month_key, m.model_name || ' ' || m.model_version AS model, pm.is_mature,
       pm.n_scored, pm.n_alerts, pm.alert_rate, pm.tp, pm.fp, pm.fn, pm.precision, pm.recall,
       pm.recall_amount, pm.median_lead_days, pm.as_of_date
FROM mart.mart_model_performance_monthly pm
JOIN dw.dim_model m USING (model_key)
ORDER BY pm.month_key, m.model_key;
