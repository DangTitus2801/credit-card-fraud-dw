-- R2. Bỏ tiền tố fraud_ (nhãn rò rỉ): trước = merchant_name_raw, sau = merchant_name / merchant_code
SELECT merchant_name_raw AS truoc, merchant_name AS sau, merchant_code
FROM dw.dim_merchant WHERE merchant_key > 0 ORDER BY merchant_key LIMIT 5;
SELECT count(*) FILTER (WHERE merchant_name_raw LIKE 'fraud\_%') AS raw_co_tien_to,
       count(*) FILTER (WHERE merchant_name LIKE 'fraud\_%') AS sau_con_tien_to
FROM dw.dim_merchant;
