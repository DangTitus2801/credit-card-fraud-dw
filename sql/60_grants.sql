-- Phân quyền cho từng role trên từng schema

-- ETL: đọc nguồn S2
GRANT USAGE ON SCHEMA src_core TO {{ETL_USER}};
GRANT SELECT ON ALL TABLES IN SCHEMA src_core TO {{ETL_USER}};

-- ETL: toàn quyền dữ liệu trên stg, audit, mart, ml
GRANT USAGE, CREATE ON SCHEMA stg, audit, dw, mart, ml TO {{ETL_USER}};
GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES IN SCHEMA stg TO {{ETL_USER}};
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA audit TO {{ETL_USER}};
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA mart TO {{ETL_USER}};
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA ml TO {{ETL_USER}};
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA ml TO {{ETL_USER}};
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA audit, dw, mart, ml TO {{ETL_USER}};

-- ETL trên dw: chỉ SELECT, INSERT (dữ liệu kho không bị sửa/xóa)
GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA dw TO {{ETL_USER}};
-- ngoại lệ có chủ đích: accumulating snapshot và dimension (SCD1/SCD2/inferred member)
GRANT UPDATE ON dw.fact_fraud_case, dw.fact_card_application TO {{ETL_USER}};
GRANT UPDATE ON dw.dim_customer, dw.dim_card, dw.dim_merchant, dw.dim_model TO {{ETL_USER}};

-- ETL sở hữu materialized view để REFRESH
ALTER MATERIALIZED VIEW mart.agg_portfolio_monthly OWNER TO {{ETL_USER}};
ALTER MATERIALIZED VIEW mart.mart_credit_risk_monthly OWNER TO {{ETL_USER}};
ALTER MATERIALIZED VIEW mart.mart_fraud_monthly OWNER TO {{ETL_USER}};
ALTER MATERIALIZED VIEW mart.mart_portfolio_quarterly OWNER TO {{ETL_USER}};
ALTER MATERIALIZED VIEW mart.mart_vintage OWNER TO {{ETL_USER}};
ALTER MATERIALIZED VIEW mart.mart_roll_rate_monthly OWNER TO {{ETL_USER}};

-- Analyst: chỉ đọc dw, mart, audit
GRANT USAGE ON SCHEMA dw, mart, audit TO {{ANALYST_USER}};
GRANT SELECT ON ALL TABLES IN SCHEMA dw, mart, audit TO {{ANALYST_USER}};
-- Analyst không đọc được card_token (kết hợp với pan_masked có thể dò ngược ra số thẻ đầy đủ)
REVOKE SELECT ON dw.dim_card FROM {{ANALYST_USER}};
GRANT SELECT (card_key, card_id, pan_masked, brand, card_tier, credit_limit, prior_credit_limit, issue_date,
              card_status, customer_id, is_inferred, was_inferred, valid_from, valid_to, is_current, version,
              source_system, batch_id, load_ts)
    ON dw.dim_card TO {{ANALYST_USER}};
GRANT EXECUTE ON FUNCTION stg.try_ts(text), stg.try_date_dmy(text) TO {{ETL_USER}};
