-- Vùng staging: cột nguồn kiểu text, TRUNCATE đầu mỗi batch. UNLOGGED để nạp nhanh.
CREATE UNLOGGED TABLE stg.s1_transactions (
    trans_date_trans_time text, cc_num text, merchant text, category text, amt text,
    first text, last text, gender text, street text, city text, state text, zip text,
    lat text, long text, city_pop text, job text, dob text, trans_num text, unix_time text,
    merch_lat text, merch_long text, source_row_no integer,
    batch_id integer, source_file text, dq_code varchar(5)
);

-- Đọc thời điểm an toàn: trả NULL thay vì lỗi (DQ03)
CREATE FUNCTION stg.try_ts(p text) RETURNS timestamp
LANGUAGE plpgsql IMMUTABLE AS $$
BEGIN
    IF p IS NULL OR p !~ '^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$' THEN
        RETURN NULL;
    END IF;
    RETURN p::timestamp;
EXCEPTION WHEN others THEN
    RETURN NULL;
END
$$;

-- S2 là nguồn SQL đã có kiểu → giữ kiểu gốc, thêm batch_id
CREATE UNLOGGED TABLE stg.s2_customer (LIKE src_core.customer, batch_id integer);
CREATE UNLOGGED TABLE stg.s2_customer_address_history (LIKE src_core.customer_address_history, batch_id integer);
CREATE UNLOGGED TABLE stg.s2_customer_job_history (LIKE src_core.customer_job_history, batch_id integer);
CREATE UNLOGGED TABLE stg.s2_customer_credit_profile (LIKE src_core.customer_credit_profile, batch_id integer);
CREATE UNLOGGED TABLE stg.s2_card (LIKE src_core.card, change_kind varchar(10), batch_id integer);
CREATE UNLOGGED TABLE stg.s2_credit_limit_history (LIKE src_core.credit_limit_history, batch_id integer);

CREATE UNLOGGED TABLE stg.s4_statements (
    statement_id text, card_id text, statement_date text, period_start text, period_end text,
    due_date text, opening_balance_cents text, purchases_cents text, payments_cents text,
    interest_cents text, fees_cents text, closing_balance_cents text, min_payment_cents text,
    credit_limit_cents text, days_past_due text,
    source_row_no integer, batch_id integer, source_file text
);

CREATE UNLOGGED TABLE stg.s4_payments (
    payment_id text, card_id text, payment_date text, amount_cents text, channel text,
    source_row_no integer, batch_id integer, source_file text
);

CREATE UNLOGGED TABLE stg.s5_dispute_events (
    event_id text, case_id text, trans_num text, event_type text, event_date text, channel text,
    disputed_amount text, resolution text, chargeback_amount text,
    source_row_no integer, batch_id integer, source_file text
);

CREATE UNLOGGED TABLE stg.s3_applications (
    application_no text, applicant_name text, gender text, date_of_birth text, submitted_date text,
    decision_date text, decision text, issued_date text, activated_date text, requested_limit text,
    approved_limit text, channel text, card_id text,
    source_row_no integer, batch_id integer, source_file text, dq_code varchar(5)
);

-- Đọc ngày dạng dd/mm/yyyy của S3 (R5): trả NULL nếu sai định dạng hoặc ngày không tồn tại (DQ09)
CREATE FUNCTION stg.try_date_dmy(p text) RETURNS date
LANGUAGE plpgsql IMMUTABLE AS $$
BEGIN
    IF p IS NULL OR p !~ '^\d{2}/\d{2}/\d{4}$' THEN
        RETURN NULL;
    END IF;
    RETURN make_date(substr(p, 7, 4)::int, substr(p, 4, 2)::int, substr(p, 1, 2)::int);
EXCEPTION WHEN others THEN
    RETURN NULL;
END
$$;
