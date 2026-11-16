-- Các schema theo tầng: nguồn S2, staging, audit, kho, mart, ML
CREATE SCHEMA src_core;
COMMENT ON SCHEMA src_core IS 'OLTP mô phỏng của core quản lý thẻ (S2), chuẩn 3NF';
CREATE SCHEMA stg;
COMMENT ON SCHEMA stg IS 'Vùng đệm: bản sao thô của batch hiện tại';
CREATE SCHEMA audit;
COMMENT ON SCHEMA audit IS 'Nhật ký batch, lỗi chất lượng, watermark, từ điển dữ liệu';
CREATE SCHEMA dw;
COMMENT ON SCHEMA dw IS 'Kho lõi: dimension và fact (Galaxy schema)';
CREATE SCHEMA mart;
COMMENT ON SCHEMA mart IS 'Tầng tổng hợp L1–L3 và mart mô hình';
CREATE SCHEMA ml;
COMMENT ON SCHEMA ml IS 'Hàm feature point-in-time và bảng phụ';
CREATE SCHEMA perf;
COMMENT ON SCHEMA perf IS 'Bản sao phục vụ thí nghiệm hiệu năng E1–E4';
