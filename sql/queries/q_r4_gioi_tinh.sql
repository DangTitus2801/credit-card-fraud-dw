-- R4. Giới tính: S2 'Nam/Nữ' (trước, src_core – cần quyền admin) → 'M/F' trong dim_customer (sau)
SELECT s.customer_id, s.gender AS truoc_s2, d.gender AS sau_dw
FROM src_core.customer s JOIN dw.dim_customer d ON d.customer_id = s.customer_id AND d.version = 1
ORDER BY s.customer_id LIMIT 6;
SELECT s.gender AS truoc, d.gender AS sau, count(*) FROM src_core.customer s
JOIN dw.dim_customer d ON d.customer_id = s.customer_id AND d.is_current GROUP BY 1, 2;
