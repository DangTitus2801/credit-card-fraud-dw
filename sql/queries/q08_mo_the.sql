-- Q8. Hồ sơ mở thẻ: tỷ lệ duyệt và thời gian xử lý theo kênh và năm nộp (accumulating snapshot, 4 vai trò dim_date)
SELECT d.year AS nam_nop, f.channel AS kenh, count(*) AS so_ho_so,
       round(avg((f.decision = 'APPROVED')::int), 3) AS ty_le_duyet,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY f.days_to_decision) AS trung_vi_ngay_quyet_dinh,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY f.days_to_activate) AS trung_vi_ngay_kich_hoat
FROM dw.fact_card_application f JOIN dw.dim_date d ON d.date_key = f.submitted_date_key
GROUP BY 1, 2 ORDER BY 1, 2;
-- Phễu theo trạng thái hiện tại
SELECT application_status, count(*) AS so_ho_so FROM dw.fact_card_application GROUP BY 1 ORDER BY 2 DESC;
