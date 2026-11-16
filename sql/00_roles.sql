-- Tạo role ETL (ghi) và analyst (chỉ đọc). Tên role, mật khẩu lấy từ .env qua {{...}}.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{{ETL_USER}}') THEN
        CREATE ROLE {{ETL_USER}} LOGIN PASSWORD '{{ETL_PASSWORD}}';
    ELSE
        ALTER ROLE {{ETL_USER}} LOGIN PASSWORD '{{ETL_PASSWORD}}';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{{ANALYST_USER}}') THEN
        CREATE ROLE {{ANALYST_USER}} LOGIN PASSWORD '{{ANALYST_PASSWORD}}';
    ELSE
        ALTER ROLE {{ANALYST_USER}} LOGIN PASSWORD '{{ANALYST_PASSWORD}}';
    END IF;
END
$$;
