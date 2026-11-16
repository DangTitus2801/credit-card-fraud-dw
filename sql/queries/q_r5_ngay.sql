-- R5. Ngày S3 dạng chuỗi dd/mm/yyyy → date_key yyyymmdd; R4. giới tính S3 1/0 → M/F. Trước: file s3_applications.xlsx
SELECT f.application_no, f.submitted_date_key, d.full_date AS ngay_nop, f.applicant_gender, f.applicant_age
FROM dw.fact_card_application f JOIN dw.dim_date d ON d.date_key = f.submitted_date_key
ORDER BY f.application_no LIMIT 5;
