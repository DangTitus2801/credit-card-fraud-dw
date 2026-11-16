-- Q6. Thời gian chạy theo loại batch và số dòng lỗi theo luật
SELECT batch_type, count(*) AS n_batch,
       round(sum(extract(epoch FROM finished_at - started_at))::numeric / 60, 1) AS minutes,
       round(avg(extract(epoch FROM finished_at - started_at))::numeric, 2) AS avg_seconds,
       sum(rows_rejected) AS rows_rejected
FROM audit.etl_batch_log WHERE status = 'SUCCESS'
GROUP BY 1 ORDER BY 1;

SELECT 'reject' AS kind, rule_code, rule_desc, status, count(*) FROM audit.dq_reject GROUP BY 1, 2, 3, 4
UNION ALL
SELECT 'warning', rule_code, rule_desc, NULL, count(*) FROM audit.dq_warning GROUP BY 1, 2, 3, 4
ORDER BY 1, 2;
