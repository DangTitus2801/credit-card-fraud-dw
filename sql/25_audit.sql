-- Metadata vận hành: nhật ký batch, watermark, lỗi/cảnh báo chất lượng, log cập nhật hồ sơ gian lận
CREATE TABLE audit.etl_batch_log (
    batch_id            integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    batch_type          varchar(20) NOT NULL,
    business_date_from  date NOT NULL,
    business_date_to    date NOT NULL,
    status              varchar(10) NOT NULL,
    started_at          timestamptz NOT NULL DEFAULT now(),
    finished_at         timestamptz,
    rows_extracted      jsonb,
    rows_loaded         jsonb,
    rows_rejected       integer,
    step_secs           jsonb,
    error_message       text
);
-- chặn nạp lại batch đã thành công (trừ khi --force: batch cũ chuyển SUPERSEDED)
CREATE UNIQUE INDEX ux_batch_success ON audit.etl_batch_log (batch_type, business_date_from)
    WHERE status = 'SUCCESS';
COMMENT ON TABLE audit.etl_batch_log IS 'Mức hạt: một lần chạy batch | Loại: nhật ký vận hành';
COMMENT ON COLUMN audit.etl_batch_log.step_secs IS 'Thời gian từng bước của batch (giây), ví dụ {"stage": 0.12, "score": 0.6}';

CREATE TABLE audit.watermark (
    source_system  varchar(10) PRIMARY KEY,
    last_value     text,
    batch_id       integer,
    updated_at     timestamptz
);
COMMENT ON TABLE audit.watermark IS 'Mức hạt: một nguồn | Loại: mốc nạp tăng dần';

CREATE TABLE audit.dq_reject (
    reject_id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    batch_id       integer REFERENCES audit.etl_batch_log,
    source_system  varchar(10) NOT NULL,
    source_file    text,
    source_row_no  integer,
    rule_code      varchar(5) NOT NULL,
    rule_desc      text,
    payload        jsonb,
    status         varchar(10) NOT NULL DEFAULT 'REJECTED',
    retry_count    smallint NOT NULL DEFAULT 0,
    created_at     timestamptz NOT NULL DEFAULT now()
);
-- chạy lại batch không sinh lỗi trùng
CREATE UNIQUE INDEX ux_dq_reject ON audit.dq_reject (source_system, source_file, source_row_no, rule_code);
COMMENT ON TABLE audit.dq_reject IS 'Mức hạt: một dòng nguồn bị loại theo một luật | Loại: nhật ký chất lượng';

CREATE TABLE audit.dq_warning (
    warning_id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    batch_id       integer REFERENCES audit.etl_batch_log,
    source_system  varchar(10) NOT NULL,
    source_file    text,
    source_row_no  integer,
    rule_code      varchar(5) NOT NULL,
    rule_desc      text,
    payload        jsonb,
    created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX ux_dq_warning ON audit.dq_warning (source_system, source_file, source_row_no, rule_code);
COMMENT ON TABLE audit.dq_warning IS 'Mức hạt: một cảnh báo chất lượng (không loại dòng) | Loại: nhật ký chất lượng';

CREATE TABLE audit.case_update_log (
    log_id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    batch_id         integer REFERENCES audit.etl_batch_log,
    case_id          varchar(10) NOT NULL,
    changed_columns  text[] NOT NULL,
    old_values       jsonb,
    new_values       jsonb,
    changed_at       timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE audit.case_update_log IS 'Mức hạt: một lần cập nhật dòng fact_fraud_case | Loại: nhật ký thay đổi (ngoại lệ nonvolatile)';

-- Từ điển dữ liệu dựng từ COMMENT ON COLUMN theo dạng 'Ý nghĩa | Nguồn | Quy tắc'.
-- Đọc pg_catalog (không dùng information_schema.columns) để người xem thấy cả cột họ không có quyền SELECT,
-- ví dụ analyst vẫn đọc được mô tả của dim_card.card_token.
CREATE VIEW audit.v_data_dictionary AS
SELECT n.nspname::text AS schema_name,
       t.relname::text AS table_name,
       a.attname::text AS column_name,
       CASE WHEN ty.typcategory = 'A' THEN 'ARRAY' ELSE format_type(a.atttypid, NULL) END AS data_type,
       CASE WHEN a.attnotnull THEN 'NO' ELSE 'YES' END AS is_nullable,
       trim(split_part(d.description, ' | ', 1)) AS meaning,
       trim(split_part(d.description, ' | ', 2)) AS source,
       trim(split_part(d.description, ' | ', 3)) AS rule,
       a.attnum::int AS ordinal_position
FROM pg_catalog.pg_class t
JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace
JOIN pg_catalog.pg_attribute a ON a.attrelid = t.oid AND a.attnum > 0 AND NOT a.attisdropped
JOIN pg_catalog.pg_type ty ON ty.oid = a.atttypid
LEFT JOIN pg_catalog.pg_description d ON d.objoid = t.oid AND d.objsubid = a.attnum
WHERE n.nspname IN ('dw', 'mart') AND t.relkind IN ('r', 'p', 'v', 'f') AND NOT t.relispartition
UNION ALL
-- materialized view: giữ kiểu kèm độ dài như trước
SELECT n.nspname, t.relname, a.attname, format_type(a.atttypid, a.atttypmod),
       CASE WHEN a.attnotnull THEN 'NO' ELSE 'YES' END,
       trim(split_part(d.description, ' | ', 1)),
       trim(split_part(d.description, ' | ', 2)),
       trim(split_part(d.description, ' | ', 3)),
       a.attnum
FROM pg_catalog.pg_class t
JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace
JOIN pg_catalog.pg_attribute a ON a.attrelid = t.oid AND a.attnum > 0 AND NOT a.attisdropped
LEFT JOIN pg_catalog.pg_description d ON d.objoid = t.oid AND d.objsubid = a.attnum
WHERE t.relkind = 'm' AND n.nspname IN ('dw', 'mart');
