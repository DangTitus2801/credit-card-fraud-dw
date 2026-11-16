"""Đánh giá mô hình theo tháng khi nhãn đến muộn → mart.mart_model_performance_monthly.

Đánh giá cũng point-in-time: chỉ dùng hồ sơ CONFIRMED có resolved_date ≤ as_of_date.
"""
from datetime import date

from ccdw.config import LABEL_MATURITY_DAYS

SQL_EVAL = """
WITH s AS (
    SELECT fs.model_key, d.month_key, fs.trans_num, fs.alert_flag
    FROM dw.fact_fraud_score fs
    JOIN dw.dim_date d ON d.date_key = fs.date_key
), k AS (
    SELECT DISTINCT ON (c.trans_num) c.trans_num, c.disputed_amount, c.report_lag_days
    FROM dw.fact_fraud_case c
    JOIN dw.dim_date r ON r.date_key = c.resolved_date_key
    WHERE c.is_confirmed AND r.full_date <= %(asof)s
    ORDER BY c.trans_num, c.case_id
), j AS (
    SELECT s.model_key, s.month_key, s.alert_flag, k.trans_num IS NOT NULL AS is_fraud_known,
           k.disputed_amount, k.report_lag_days
    FROM s LEFT JOIN k ON k.trans_num = s.trans_num
)
INSERT INTO mart.mart_model_performance_monthly
SELECT model_key, month_key,
       count(*) AS n_scored,
       count(*) FILTER (WHERE alert_flag) AS n_alerts,
       round(count(*) FILTER (WHERE alert_flag)::numeric / count(*), 5) AS alert_rate,
       count(*) FILTER (WHERE is_fraud_known) AS n_fraud_known,
       count(*) FILTER (WHERE alert_flag AND is_fraud_known) AS tp,
       count(*) FILTER (WHERE alert_flag AND NOT is_fraud_known) AS fp,
       count(*) FILTER (WHERE NOT alert_flag AND is_fraud_known) AS fn,
       round(count(*) FILTER (WHERE alert_flag AND is_fraud_known)::numeric
             / nullif(count(*) FILTER (WHERE alert_flag), 0), 5) AS precision,
       round(count(*) FILTER (WHERE alert_flag AND is_fraud_known)::numeric
             / nullif(count(*) FILTER (WHERE is_fraud_known), 0), 5) AS recall,
       coalesce(sum(disputed_amount) FILTER (WHERE is_fraud_known), 0) AS fraud_amount_known,
       coalesce(sum(disputed_amount) FILTER (WHERE alert_flag AND is_fraud_known), 0) AS fraud_amount_caught,
       round(sum(disputed_amount) FILTER (WHERE alert_flag AND is_fraud_known)
             / nullif(sum(disputed_amount) FILTER (WHERE is_fraud_known), 0), 5) AS recall_amount,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY report_lag_days)
           FILTER (WHERE alert_flag AND is_fraud_known) AS median_lead_days,
       ((to_date(month_key::text, 'YYYYMM') + interval '1 month - 1 day')::date
           + %(maturity)s <= %(asof)s) AS is_mature,
       %(asof)s AS as_of_date
FROM j
GROUP BY model_key, month_key
"""


def refresh_model_performance(cur, as_of: date) -> int:
    cur.execute("DELETE FROM mart.mart_model_performance_monthly")
    cur.execute(SQL_EVAL, {"asof": as_of, "maturity": LABEL_MATURITY_DAYS})
    return cur.rowcount


def update_rule_alert_rate(cur) -> None:
    """Ghi tỷ lệ alert thực tế của r1 vào train_metrics sau khi chấm xong."""
    cur.execute("""
        UPDATE dw.dim_model m
        SET train_metrics = coalesce(m.train_metrics, '{}'::jsonb)
                            || jsonb_build_object('scored_alert_rate', x.rate, 'scored_n', x.n)
        FROM (SELECT model_key, round(avg(alert_flag::int), 5) AS rate, count(*) AS n
              FROM dw.fact_fraud_score GROUP BY model_key) x
        WHERE m.model_key = x.model_key AND m.model_name = 'rule_baseline'""")
