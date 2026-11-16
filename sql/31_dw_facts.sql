-- Fact của kho

-- fact_card_transaction: một dòng mỗi giao dịch, phân vùng theo tháng của txn_ts
-- PostgreSQL 16 chưa hỗ trợ IDENTITY trên bảng phân vùng → dùng sequence.
CREATE SEQUENCE dw.fact_card_transaction_seq AS bigint;
CREATE TABLE dw.fact_card_transaction (
    transaction_key      bigint NOT NULL DEFAULT nextval('dw.fact_card_transaction_seq'),
    trans_num            varchar(32) NOT NULL,
    txn_ts               timestamp NOT NULL,
    date_key             integer NOT NULL REFERENCES dw.dim_date,
    time_key             smallint NOT NULL REFERENCES dw.dim_time,
    customer_key         integer NOT NULL REFERENCES dw.dim_customer,
    card_key             integer NOT NULL REFERENCES dw.dim_card,
    merchant_key         integer NOT NULL REFERENCES dw.dim_merchant,
    category_key         smallint NOT NULL REFERENCES dw.dim_category,
    amount_usd           numeric(14,2) NOT NULL CHECK (amount_usd > 0),
    distance_km          numeric(8,2),
    customer_age         smallint,
    secs_since_prev_txn  integer,
    is_online            boolean NOT NULL,
    source_system        varchar(10) NOT NULL,
    source_row_id        text,
    batch_id             integer REFERENCES audit.etl_batch_log,
    load_ts              timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (transaction_key, txn_ts),
    UNIQUE (trans_num, txn_ts)
) PARTITION BY RANGE (txn_ts);
ALTER SEQUENCE dw.fact_card_transaction_seq OWNED BY dw.fact_card_transaction.transaction_key;

DO $$
DECLARE
    m date := date '2019-01-01';
BEGIN
    WHILE m < date '2021-01-01' LOOP
        EXECUTE format(
            'CREATE TABLE dw.fact_card_transaction_%s PARTITION OF dw.fact_card_transaction
               FOR VALUES FROM (%L) TO (%L)',
            to_char(m, 'YYYYMM'), m, (m + interval '1 month')::date);
        m := (m + interval '1 month')::date;
    END LOOP;
END
$$;
CREATE TABLE dw.fact_card_transaction_default PARTITION OF dw.fact_card_transaction DEFAULT;

CREATE INDEX ON dw.fact_card_transaction (card_key, txn_ts);
CREATE INDEX ON dw.fact_card_transaction (date_key);
CREATE INDEX ON dw.fact_card_transaction (category_key, date_key);
-- khóa ngoại hay dùng để đi từ dimension sang fact (giao dịch của một khách / một merchant)
CREATE INDEX ON dw.fact_card_transaction (customer_key);
CREATE INDEX ON dw.fact_card_transaction (merchant_key);
-- tra theo trans_num (DQ01, S5 → giao dịch gốc): dùng UNIQUE (trans_num, txn_ts) ở trên – trans_num là cột đầu;
-- bảng phân vùng không có index toàn cục nên mỗi lần tra dò index của từng phân vùng

COMMENT ON TABLE dw.fact_card_transaction IS 'Mức hạt: một giao dịch đã được cấp phép (một trans_num) | Loại: transaction fact, phân vùng theo tháng';
COMMENT ON COLUMN dw.fact_card_transaction.transaction_key IS 'Khóa thay thế | ETL | sequence';
COMMENT ON COLUMN dw.fact_card_transaction.trans_num IS 'Mã giao dịch (degenerate dimension) | S1 trans_num | DQ01: không rỗng, không trùng';
COMMENT ON COLUMN dw.fact_card_transaction.txn_ts IS 'Thời điểm giao dịch (khóa phân vùng) | S1 trans_date_trans_time | R1: không dùng unix_time';
COMMENT ON COLUMN dw.fact_card_transaction.date_key IS 'Ngày giao dịch | dim_date | yyyymmdd của txn_ts';
COMMENT ON COLUMN dw.fact_card_transaction.time_key IS 'Giờ giao dịch | dim_time | giờ của txn_ts';
COMMENT ON COLUMN dw.fact_card_transaction.customer_key IS 'Khách hàng (phiên bản tại txn_ts) | dim_customer | tra theo phiên bản hiệu lực tại txn_ts';
COMMENT ON COLUMN dw.fact_card_transaction.card_key IS 'Thẻ (phiên bản tại txn_ts) | dim_card | tra theo phiên bản hiệu lực tại txn_ts, khớp bằng card_token';
COMMENT ON COLUMN dw.fact_card_transaction.merchant_key IS 'Merchant | dim_merchant | R2';
COMMENT ON COLUMN dw.fact_card_transaction.category_key IS 'Ngành hàng | dim_category | R7';
COMMENT ON COLUMN dw.fact_card_transaction.amount_usd IS 'Số tiền giao dịch (USD) | S1 amt | DQ02: > 0; additive';
COMMENT ON COLUMN dw.fact_card_transaction.distance_km IS 'Khoảng cách tọa độ chủ thẻ (theo S1) - điểm giao dịch | S1 lat/long, merch_lat/merch_long | R9 haversine; NULL nếu DQ05';
COMMENT ON COLUMN dw.fact_card_transaction.customer_age IS 'Tuổi chủ thẻ tại ngày giao dịch | dim_customer.date_of_birth | tuổi tròn năm';
COMMENT ON COLUMN dw.fact_card_transaction.secs_since_prev_txn IS 'Số giây từ giao dịch trước của cùng thẻ | ETL | NULL nếu là giao dịch đầu; chỉ xét giao dịch trước hẳn';
COMMENT ON COLUMN dw.fact_card_transaction.is_online IS 'Giao dịch trực tuyến | dim_category.channel | R7';
COMMENT ON COLUMN dw.fact_card_transaction.source_system IS 'Hệ thống nguồn | ETL | s1';
COMMENT ON COLUMN dw.fact_card_transaction.source_row_id IS 'Dòng nguồn | ETL | source_file:source_row_no';
COMMENT ON COLUMN dw.fact_card_transaction.batch_id IS 'Batch nạp | audit.etl_batch_log | -';
COMMENT ON COLUMN dw.fact_card_transaction.load_ts IS 'Thời điểm nạp | ETL | -';

-- fact_statement_monthly: periodic snapshot – một dòng mỗi thẻ mỗi kỳ sao kê
CREATE TABLE dw.fact_statement_monthly (
    statement_key       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    statement_id        varchar(20) NOT NULL UNIQUE,
    statement_date_key  integer NOT NULL REFERENCES dw.dim_date,
    due_date_key        integer NOT NULL REFERENCES dw.dim_date,
    card_key            integer NOT NULL REFERENCES dw.dim_card,
    customer_key        integer NOT NULL REFERENCES dw.dim_customer,
    profile_key         smallint NOT NULL REFERENCES dw.dim_customer_profile,
    opening_balance     numeric(14,2),
    purchase_amount     numeric(14,2),
    payment_amount      numeric(14,2),
    interest_amount     numeric(14,2),
    fee_amount          numeric(14,2),
    closing_balance     numeric(14,2),
    credit_limit        numeric(12,2),
    available_credit    numeric(14,2),
    utilization_ratio   numeric(8,4),
    min_payment_due     numeric(14,2),
    days_past_due       smallint,
    dpd_bucket          varchar(6),
    source_system       varchar(10) NOT NULL,
    source_row_id       text,
    batch_id            integer REFERENCES audit.etl_batch_log,
    load_ts             timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON dw.fact_statement_monthly (card_key, statement_date_key);
CREATE INDEX ON dw.fact_statement_monthly (statement_date_key);
COMMENT ON TABLE dw.fact_statement_monthly IS 'Mức hạt: một thẻ trong một kỳ sao kê | Loại: periodic snapshot';
COMMENT ON COLUMN dw.fact_statement_monthly.statement_key IS 'Khóa thay thế | ETL | identity';
COMMENT ON COLUMN dw.fact_statement_monthly.statement_id IS 'Mã sao kê (degenerate) | S4 statement_id | ST + card_id + yyyymm';
COMMENT ON COLUMN dw.fact_statement_monthly.statement_date_key IS 'Ngày sao kê (role-playing dim_date) | S4 statement_date | R5';
COMMENT ON COLUMN dw.fact_statement_monthly.due_date_key IS 'Hạn thanh toán (role-playing dim_date) | S4 due_date | R5';
COMMENT ON COLUMN dw.fact_statement_monthly.card_key IS 'Thẻ (phiên bản tại statement_date) | dim_card | tra theo phiên bản hiệu lực';
COMMENT ON COLUMN dw.fact_statement_monthly.customer_key IS 'Khách hàng (phiên bản tại statement_date) | dim_customer | tra theo phiên bản hiệu lực';
COMMENT ON COLUMN dw.fact_statement_monthly.profile_key IS 'Hồ sơ tuổi × thu nhập × hạng tín dụng tại kỳ | dim_customer_profile | mini-dimension';
COMMENT ON COLUMN dw.fact_statement_monthly.opening_balance IS 'Dư nợ đầu kỳ (USD) | S4 opening_balance_cents | R6: cents/100';
COMMENT ON COLUMN dw.fact_statement_monthly.purchase_amount IS 'Tổng chi tiêu trong kỳ | S4 purchases_cents | R6; DQ07 đối soát với fact_card_transaction';
COMMENT ON COLUMN dw.fact_statement_monthly.payment_amount IS 'Tổng thanh toán trong kỳ | S4 payments_cents | R6';
COMMENT ON COLUMN dw.fact_statement_monthly.interest_amount IS 'Lãi phát sinh | S4 interest_cents | R6';
COMMENT ON COLUMN dw.fact_statement_monthly.fee_amount IS 'Phí trả chậm | S4 fees_cents | R6';
COMMENT ON COLUMN dw.fact_statement_monthly.closing_balance IS 'Dư nợ cuối kỳ | S4 closing_balance_cents | R6; semi-additive';
COMMENT ON COLUMN dw.fact_statement_monthly.credit_limit IS 'Hạn mức hiệu lực tại statement_date | S4 credit_limit_cents | R6; semi-additive';
COMMENT ON COLUMN dw.fact_statement_monthly.available_credit IS 'Hạn mức còn lại | Tính | credit_limit − closing_balance (có thể âm)';
COMMENT ON COLUMN dw.fact_statement_monthly.utilization_ratio IS 'Tỷ lệ sử dụng hạn mức | Tính | closing_balance / credit_limit; không cộng được';
COMMENT ON COLUMN dw.fact_statement_monthly.min_payment_due IS 'Số tiền thanh toán tối thiểu | S4 min_payment_cents | R6';
COMMENT ON COLUMN dw.fact_statement_monthly.days_past_due IS 'Số ngày quá hạn | S4 days_past_due | semi-additive';
COMMENT ON COLUMN dw.fact_statement_monthly.dpd_bucket IS 'Nhóm quá hạn | Tính | 0, 1-29, 30-59, 60-89, 90+';
COMMENT ON COLUMN dw.fact_statement_monthly.source_system IS 'Hệ thống nguồn | ETL | s4';
COMMENT ON COLUMN dw.fact_statement_monthly.source_row_id IS 'Dòng nguồn | ETL | source_file:source_row_no';
COMMENT ON COLUMN dw.fact_statement_monthly.batch_id IS 'Batch nạp | audit.etl_batch_log | -';
COMMENT ON COLUMN dw.fact_statement_monthly.load_ts IS 'Thời điểm nạp | ETL | -';

-- fact_payment: transaction fact – một dòng mỗi khoản thanh toán thẻ (S4), gắn với sao kê kỳ trước mà nó trả
CREATE TABLE dw.fact_payment (
    payment_key          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    payment_id           varchar(12) NOT NULL UNIQUE,
    payment_date_key     integer NOT NULL REFERENCES dw.dim_date,
    card_key             integer NOT NULL REFERENCES dw.dim_card,
    customer_key         integer NOT NULL REFERENCES dw.dim_customer,
    paid_statement_id    varchar(20),
    amount_usd           numeric(14,2) NOT NULL,
    channel              varchar(10),
    days_before_due      smallint,
    is_min_met           boolean,
    is_full_payment      boolean,
    source_system        varchar(10) NOT NULL,
    source_row_id        text,
    batch_id             integer REFERENCES audit.etl_batch_log,
    load_ts              timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON dw.fact_payment (card_key, payment_date_key);
CREATE INDEX ON dw.fact_payment (paid_statement_id);
COMMENT ON TABLE dw.fact_payment IS 'Mức hạt: một khoản thanh toán thẻ | Loại: transaction fact';
COMMENT ON COLUMN dw.fact_payment.payment_key IS 'Khóa thay thế | ETL | identity';
COMMENT ON COLUMN dw.fact_payment.payment_id IS 'Mã thanh toán | S4.payment_id | khóa nghiệp vụ, chạy lại batch không nhân đôi';
COMMENT ON COLUMN dw.fact_payment.payment_date_key IS 'Ngày thanh toán | S4.payment_date | yyyymmdd';
COMMENT ON COLUMN dw.fact_payment.card_key IS 'Phiên bản thẻ | dw.dim_card | phiên bản hiệu lực cuối ngày thanh toán';
COMMENT ON COLUMN dw.fact_payment.customer_key IS 'Phiên bản khách hàng | dw.dim_customer | phiên bản hiệu lực cuối ngày thanh toán';
COMMENT ON COLUMN dw.fact_payment.paid_statement_id IS 'Sao kê được thanh toán | dw.fact_statement_monthly.statement_id | sao kê gần nhất của thẻ có statement_date < ngày thanh toán; NULL nếu chưa có';
COMMENT ON COLUMN dw.fact_payment.amount_usd IS 'Số tiền (USD) | S4.amount_cents | R6: cents / 100';
COMMENT ON COLUMN dw.fact_payment.channel IS 'Kênh thanh toán | S4.channel | APP / ATM / BRANCH';
COMMENT ON COLUMN dw.fact_payment.days_before_due IS 'Số ngày trước hạn | fact_statement_monthly.due_date_key | due_date − payment_date; âm = trả trễ';
COMMENT ON COLUMN dw.fact_payment.is_min_met IS 'Đủ mức trả tối thiểu | fact_statement_monthly.min_payment_due | amount_usd ≥ min_payment_due của sao kê được trả';
COMMENT ON COLUMN dw.fact_payment.is_full_payment IS 'Trả hết dư nợ | fact_statement_monthly.closing_balance | amount_usd ≥ closing_balance của sao kê được trả';
COMMENT ON COLUMN dw.fact_payment.source_system IS 'Hệ thống nguồn | ETL | s4';
COMMENT ON COLUMN dw.fact_payment.source_row_id IS 'Dòng nguồn | S4 | file:dòng';
COMMENT ON COLUMN dw.fact_payment.batch_id IS 'Batch nạp | audit.etl_batch_log | -';
COMMENT ON COLUMN dw.fact_payment.load_ts IS 'Thời điểm nạp | ETL | -';

-- fact_fraud_case: accumulating snapshot – một dòng mỗi hồ sơ khiếu nại, cập nhật khi có kết luận
CREATE TABLE dw.fact_fraud_case (
    case_key           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    case_id            varchar(10) NOT NULL UNIQUE,
    trans_num          varchar(32) NOT NULL,
    txn_date_key       integer NOT NULL REFERENCES dw.dim_date,
    txn_time_key       smallint NOT NULL REFERENCES dw.dim_time,
    reported_date_key  integer NOT NULL REFERENCES dw.dim_date,
    resolved_date_key  integer NOT NULL DEFAULT -1 REFERENCES dw.dim_date,
    card_key           integer NOT NULL REFERENCES dw.dim_card,
    customer_key       integer NOT NULL REFERENCES dw.dim_customer,
    merchant_key       integer NOT NULL REFERENCES dw.dim_merchant,
    category_key       smallint NOT NULL REFERENCES dw.dim_category,
    disputed_amount    numeric(14,2),
    chargeback_amount  numeric(14,2),
    case_status        varchar(10) NOT NULL,
    is_confirmed       boolean,
    report_lag_days    smallint,
    resolve_lag_days   smallint,
    channel            varchar(10),
    created_batch_id   integer REFERENCES audit.etl_batch_log,
    updated_batch_id   integer REFERENCES audit.etl_batch_log,
    updated_at         timestamptz
);
CREATE INDEX ON dw.fact_fraud_case (trans_num);
CREATE INDEX ON dw.fact_fraud_case (txn_date_key);
CREATE INDEX ON dw.fact_fraud_case (resolved_date_key);
CREATE INDEX ON dw.fact_fraud_case (card_key);
COMMENT ON TABLE dw.fact_fraud_case IS 'Mức hạt: một hồ sơ khiếu nại gắn với một giao dịch | Loại: accumulating snapshot (được UPDATE khi có kết luận, log tại audit.case_update_log)';
COMMENT ON COLUMN dw.fact_fraud_case.case_key IS 'Khóa thay thế | ETL | identity';
COMMENT ON COLUMN dw.fact_fraud_case.case_id IS 'Mã hồ sơ (degenerate) | S5 case_id | -';
COMMENT ON COLUMN dw.fact_fraud_case.trans_num IS 'Mã giao dịch bị khiếu nại – khóa drill-across | S5 trans_num | DQ08: phải có trong fact_card_transaction';
COMMENT ON COLUMN dw.fact_fraud_case.txn_date_key IS 'Ngày giao dịch gốc (role-playing) | fact_card_transaction.date_key | copy';
COMMENT ON COLUMN dw.fact_fraud_case.txn_time_key IS 'Giờ giao dịch gốc | fact_card_transaction.time_key | copy';
COMMENT ON COLUMN dw.fact_fraud_case.reported_date_key IS 'Ngày mở hồ sơ (role-playing) | S5 OPENED.event_date | R5';
COMMENT ON COLUMN dw.fact_fraud_case.resolved_date_key IS 'Ngày kết luận (role-playing) | S5 RESOLVED.event_date | -1 khi chưa kết luận';
COMMENT ON COLUMN dw.fact_fraud_case.card_key IS 'Thẻ (phiên bản tại thời điểm giao dịch) | fact_card_transaction.card_key | copy';
COMMENT ON COLUMN dw.fact_fraud_case.customer_key IS 'Khách hàng (phiên bản tại thời điểm giao dịch) | fact_card_transaction.customer_key | copy';
COMMENT ON COLUMN dw.fact_fraud_case.merchant_key IS 'Merchant | fact_card_transaction.merchant_key | copy';
COMMENT ON COLUMN dw.fact_fraud_case.category_key IS 'Ngành hàng | fact_card_transaction.category_key | copy';
COMMENT ON COLUMN dw.fact_fraud_case.disputed_amount IS 'Số tiền khiếu nại (USD) | S5 OPENED.disputed_amount | -';
COMMENT ON COLUMN dw.fact_fraud_case.chargeback_amount IS 'Số tiền hoàn trả (USD) | S5 RESOLVED.chargeback_amount | NULL khi chưa kết luận';
COMMENT ON COLUMN dw.fact_fraud_case.case_status IS 'Trạng thái hồ sơ | S5 | OPEN / CONFIRMED / REJECTED';
COMMENT ON COLUMN dw.fact_fraud_case.is_confirmed IS 'Đã kết luận là gian lận | S5 RESOLVED.resolution | NULL khi OPEN';
COMMENT ON COLUMN dw.fact_fraud_case.report_lag_days IS 'Số ngày từ giao dịch đến khi báo | Tính | reported − ngày giao dịch';
COMMENT ON COLUMN dw.fact_fraud_case.resolve_lag_days IS 'Số ngày xử lý hồ sơ | Tính | resolved − reported; NULL khi OPEN';
COMMENT ON COLUMN dw.fact_fraud_case.channel IS 'Kênh tiếp nhận | S5 OPENED.channel | HOTLINE/APP/BRANCH';
COMMENT ON COLUMN dw.fact_fraud_case.created_batch_id IS 'Batch tạo dòng | ETL | -';
COMMENT ON COLUMN dw.fact_fraud_case.updated_batch_id IS 'Batch cập nhật gần nhất | ETL | -';
COMMENT ON COLUMN dw.fact_fraud_case.updated_at IS 'Thời điểm cập nhật | ETL | -';

-- fact_fraud_score: điểm gian lận của từng giao dịch theo từng mô hình
CREATE TABLE dw.fact_fraud_score (
    score_key     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    trans_num     varchar(32) NOT NULL,
    model_key     smallint NOT NULL REFERENCES dw.dim_model,
    date_key      integer NOT NULL REFERENCES dw.dim_date,
    time_key      smallint NOT NULL REFERENCES dw.dim_time,
    card_key      integer NOT NULL REFERENCES dw.dim_card,
    customer_key  integer NOT NULL REFERENCES dw.dim_customer,
    merchant_key  integer NOT NULL REFERENCES dw.dim_merchant,
    category_key  smallint NOT NULL REFERENCES dw.dim_category,
    score         numeric(6,5) NOT NULL,
    alert_flag    boolean NOT NULL,
    rule_hits     smallint NOT NULL DEFAULT 0,
    scored_ts     timestamp NOT NULL,
    batch_id      integer REFERENCES audit.etl_batch_log,
    load_ts       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (trans_num, model_key)
);
CREATE INDEX ON dw.fact_fraud_score (model_key, date_key);
CREATE INDEX ON dw.fact_fraud_score (alert_flag) WHERE alert_flag;
COMMENT ON TABLE dw.fact_fraud_score IS 'Mức hạt: một giao dịch được chấm bởi một phiên bản mô hình | Loại: transaction fact';
COMMENT ON COLUMN dw.fact_fraud_score.score_key IS 'Khóa thay thế | ETL | identity';
COMMENT ON COLUMN dw.fact_fraud_score.trans_num IS 'Mã giao dịch được chấm | fact_card_transaction.trans_num | drill-across';
COMMENT ON COLUMN dw.fact_fraud_score.model_key IS 'Phiên bản mô hình | dim_model | phiên bản hiệu lực tại ngày chấm';
COMMENT ON COLUMN dw.fact_fraud_score.date_key IS 'Ngày giao dịch | fact_card_transaction | copy';
COMMENT ON COLUMN dw.fact_fraud_score.time_key IS 'Giờ giao dịch | fact_card_transaction | copy';
COMMENT ON COLUMN dw.fact_fraud_score.card_key IS 'Thẻ | fact_card_transaction | copy';
COMMENT ON COLUMN dw.fact_fraud_score.customer_key IS 'Khách hàng | fact_card_transaction | copy';
COMMENT ON COLUMN dw.fact_fraud_score.merchant_key IS 'Merchant | fact_card_transaction | copy';
COMMENT ON COLUMN dw.fact_fraud_score.category_key IS 'Ngành hàng | fact_card_transaction | copy';
COMMENT ON COLUMN dw.fact_fraud_score.score IS 'Điểm rủi ro 0–1 | ml.score | fraud_gbm: xác suất; rule: số luật thỏa / 4';
COMMENT ON COLUMN dw.fact_fraud_score.alert_flag IS 'Cảnh báo | ml.score | score ≥ threshold của model';
COMMENT ON COLUMN dw.fact_fraud_score.rule_hits IS 'Bitmask luật baseline | ml.rules | 1 AMT_SPIKE, 2 NIGHT_HIGH, 4 VELOCITY, 8 ONLINE_HIGH; 0 với fraud_gbm';
COMMENT ON COLUMN dw.fact_fraud_score.scored_ts IS 'Thời điểm chấm | ETL | cuối ngày nghiệp vụ 23:59:59';
COMMENT ON COLUMN dw.fact_fraud_score.batch_id IS 'Batch chấm | audit.etl_batch_log | -';
COMMENT ON COLUMN dw.fact_fraud_score.load_ts IS 'Thời điểm nạp | ETL | -';

-- fact_card_application: accumulating snapshot – một dòng mỗi hồ sơ mở thẻ, điền dần 4 mốc khi chúng xảy ra
CREATE TABLE dw.fact_card_application (
    application_key     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    application_no      varchar(10) NOT NULL UNIQUE,
    card_id             varchar(10),
    submitted_date_key  integer NOT NULL REFERENCES dw.dim_date,
    decision_date_key   integer NOT NULL DEFAULT -1 REFERENCES dw.dim_date,
    issued_date_key     integer NOT NULL DEFAULT -1 REFERENCES dw.dim_date,
    activated_date_key  integer NOT NULL DEFAULT -1 REFERENCES dw.dim_date,
    customer_key        integer NOT NULL DEFAULT -1 REFERENCES dw.dim_customer,
    card_key            integer NOT NULL DEFAULT -1 REFERENCES dw.dim_card,
    profile_key         smallint NOT NULL DEFAULT -1 REFERENCES dw.dim_customer_profile,
    channel             varchar(10),
    decision            varchar(10) NOT NULL,
    application_status  varchar(10) NOT NULL,
    applicant_gender    char(1),
    applicant_age       smallint,
    requested_limit     numeric(12,2),
    approved_limit      numeric(12,2),
    days_to_decision    smallint,
    days_to_issue       smallint,
    days_to_activate    smallint,
    source_system       varchar(10) NOT NULL DEFAULT 's3',
    source_row_id       text,
    created_batch_id    integer REFERENCES audit.etl_batch_log,
    updated_batch_id    integer REFERENCES audit.etl_batch_log,
    updated_at          timestamptz
);
CREATE INDEX ON dw.fact_card_application (submitted_date_key);
CREATE INDEX ON dw.fact_card_application (card_key);
COMMENT ON TABLE dw.fact_card_application IS 'Mức hạt: một hồ sơ mở thẻ | Loại: accumulating snapshot (được UPDATE khi hồ sơ qua mốc mới)';
COMMENT ON COLUMN dw.fact_card_application.application_key IS 'Khóa thay thế | ETL | identity';
COMMENT ON COLUMN dw.fact_card_application.application_no IS 'Mã hồ sơ (degenerate) | S3 application_no | -';
COMMENT ON COLUMN dw.fact_card_application.card_id IS 'Mã thẻ được phát hành – khóa nghiệp vụ để gắn card_key khi thẻ đến kho muộn | S3 card_id | NULL nếu bị từ chối';
COMMENT ON COLUMN dw.fact_card_application.submitted_date_key IS 'Ngày nộp hồ sơ (role-playing) | S3 submitted_date | R5';
COMMENT ON COLUMN dw.fact_card_application.decision_date_key IS 'Ngày ra quyết định (role-playing) | S3 decision_date | R5; -1 khi chưa duyệt';
COMMENT ON COLUMN dw.fact_card_application.issued_date_key IS 'Ngày phát hành thẻ (role-playing) | S3 issued_date | R5; -1 khi chưa phát hành / bị từ chối';
COMMENT ON COLUMN dw.fact_card_application.activated_date_key IS 'Ngày kích hoạt thẻ (role-playing) | S3 activated_date | R5; -1 khi chưa kích hoạt';
COMMENT ON COLUMN dw.fact_card_application.customer_key IS 'Khách hàng | dim_customer | được duyệt: chủ thẻ (phiên bản tại ngày phát hành); bị từ chối: khớp họ tên + ngày sinh; -1 nếu không khớp';
COMMENT ON COLUMN dw.fact_card_application.card_key IS 'Thẻ được phát hành | dim_card | phiên bản tại ngày phát hành; -1 khi chưa phát hành / bị từ chối';
COMMENT ON COLUMN dw.fact_card_application.profile_key IS 'Nhóm tuổi × thu nhập × hạng tín dụng | dim_customer_profile | tại tháng phát hành (bị từ chối: tháng nộp); -1 nếu không xác định';
COMMENT ON COLUMN dw.fact_card_application.channel IS 'Kênh nộp hồ sơ | S3 channel | Online / Branch';
COMMENT ON COLUMN dw.fact_card_application.decision IS 'Quyết định | S3 decision | PENDING khi chưa duyệt / APPROVED / REJECTED';
COMMENT ON COLUMN dw.fact_card_application.application_status IS 'Mốc xa nhất đã đạt | Tính | SUBMITTED / APPROVED / REJECTED / ISSUED / ACTIVATED';
COMMENT ON COLUMN dw.fact_card_application.applicant_gender IS 'Giới tính người nộp | S3 gender | R4: 1 → M, 0 → F, khác → U';
COMMENT ON COLUMN dw.fact_card_application.applicant_age IS 'Tuổi người nộp tại ngày nộp | S3 date_of_birth | R5';
COMMENT ON COLUMN dw.fact_card_application.requested_limit IS 'Hạn mức xin (USD) | S3 requested_limit | -';
COMMENT ON COLUMN dw.fact_card_application.approved_limit IS 'Hạn mức được duyệt (USD) | S3 approved_limit | NULL nếu bị từ chối';
COMMENT ON COLUMN dw.fact_card_application.days_to_decision IS 'Số ngày từ nộp đến quyết định | Tính | decision − submitted';
COMMENT ON COLUMN dw.fact_card_application.days_to_issue IS 'Số ngày từ quyết định đến phát hành | Tính | issued − decision';
COMMENT ON COLUMN dw.fact_card_application.days_to_activate IS 'Số ngày từ phát hành đến kích hoạt | Tính | activated − issued';
COMMENT ON COLUMN dw.fact_card_application.source_system IS 'Hệ thống nguồn | ETL | s3';
COMMENT ON COLUMN dw.fact_card_application.source_row_id IS 'Dòng nguồn | ETL | source_file:source_row_no';
COMMENT ON COLUMN dw.fact_card_application.created_batch_id IS 'Batch tạo dòng | ETL | -';
COMMENT ON COLUMN dw.fact_card_application.updated_batch_id IS 'Batch cập nhật gần nhất | ETL | -';
COMMENT ON COLUMN dw.fact_card_application.updated_at IS 'Thời điểm cập nhật | ETL | -';
