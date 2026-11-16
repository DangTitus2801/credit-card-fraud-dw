-- Tầng tổng hợp L1–L3. Tầng trên chỉ xây từ tầng dưới hoặc từ dw.

-- L1: thẻ × ngày
CREATE TABLE mart.agg_card_daily (
    card_id           varchar(10) NOT NULL,
    date_key          integer NOT NULL,
    txn_count         integer NOT NULL,
    amount_sum        numeric(14,2) NOT NULL,
    amount_max        numeric(14,2) NOT NULL,
    night_txn_count   integer NOT NULL,
    online_txn_count  integer NOT NULL,
    batch_id          integer,
    PRIMARY KEY (card_id, date_key)
);
CREATE INDEX ON mart.agg_card_daily (date_key);
COMMENT ON TABLE mart.agg_card_daily IS 'Mức hạt: một thẻ (card_id) × một ngày | Loại: L1, bảng cập nhật theo batch';
COMMENT ON COLUMN mart.agg_card_daily.card_id IS 'Mã thẻ (khóa bền) | dw.dim_card.card_id | -';
COMMENT ON COLUMN mart.agg_card_daily.date_key IS 'Ngày | dw.dim_date | -';
COMMENT ON COLUMN mart.agg_card_daily.txn_count IS 'Số giao dịch | dw.fact_card_transaction | count';
COMMENT ON COLUMN mart.agg_card_daily.amount_sum IS 'Tổng tiền (USD) | dw.fact_card_transaction.amount_usd | sum';
COMMENT ON COLUMN mart.agg_card_daily.amount_max IS 'Giao dịch lớn nhất | dw.fact_card_transaction.amount_usd | max';
COMMENT ON COLUMN mart.agg_card_daily.night_txn_count IS 'Số giao dịch ban đêm | dw.dim_time.is_night | count';
COMMENT ON COLUMN mart.agg_card_daily.online_txn_count IS 'Số giao dịch trực tuyến | dw.fact_card_transaction.is_online | count';
COMMENT ON COLUMN mart.agg_card_daily.batch_id IS 'Batch ghi | audit.etl_batch_log | -';

-- L1: ngày × ngành × bang khách hàng
CREATE TABLE mart.agg_category_daily (
    date_key        integer NOT NULL,
    category_key    smallint NOT NULL,
    customer_state  varchar(2) NOT NULL,
    txn_count       integer NOT NULL,
    amount_sum      numeric(14,2) NOT NULL,
    active_cards    integer NOT NULL,
    batch_id        integer,
    PRIMARY KEY (date_key, category_key, customer_state)
);
COMMENT ON TABLE mart.agg_category_daily IS 'Mức hạt: ngày × ngành × bang của khách tại thời điểm giao dịch | Loại: L1, bảng cập nhật theo batch';
COMMENT ON COLUMN mart.agg_category_daily.date_key IS 'Ngày | dw.dim_date | -';
COMMENT ON COLUMN mart.agg_category_daily.category_key IS 'Ngành hàng | dw.dim_category | -';
COMMENT ON COLUMN mart.agg_category_daily.customer_state IS 'Bang của khách (phiên bản trên fact) | dw.dim_customer.state | bang tại thời điểm giao dịch; ?? nếu không xác định';
COMMENT ON COLUMN mart.agg_category_daily.txn_count IS 'Số giao dịch | dw.fact_card_transaction | count';
COMMENT ON COLUMN mart.agg_category_daily.amount_sum IS 'Tổng tiền (USD) | dw.fact_card_transaction | sum';
COMMENT ON COLUMN mart.agg_category_daily.active_cards IS 'Số thẻ có giao dịch | dw.dim_card.card_id | count distinct – KHÔNG cộng được';
COMMENT ON COLUMN mart.agg_category_daily.batch_id IS 'Batch ghi | audit.etl_batch_log | -';

-- L2: tháng × ngành × bang
CREATE MATERIALIZED VIEW mart.agg_portfolio_monthly AS
WITH l1 AS (
    SELECT d.month_key, a.category_key, a.customer_state,
           sum(a.txn_count)::bigint AS txn_count, sum(a.amount_sum) AS amount_sum
    FROM mart.agg_category_daily a
    JOIN dw.dim_date d ON d.date_key = a.date_key
    GROUP BY 1, 2, 3
), ac AS (
    -- đếm thẻ phân biệt qua DISTINCT rồi GROUP BY (băm được) thay vì count(DISTINCT) (phải sắp xếp card_id)
    SELECT month_key, category_key, customer_state, count(*)::int AS active_cards
    -- bang không xác định ghi '??' giống L1 (aggregate.update_l1) để khớp khóa khi nối với l1
    FROM (SELECT DISTINCT d.month_key, f.category_key, coalesce(cu.state, '??') AS customer_state, c.card_id
          FROM dw.fact_card_transaction f
          JOIN dw.dim_date d ON d.date_key = f.date_key
          JOIN dw.dim_card c ON c.card_key = f.card_key
          JOIN dw.dim_customer cu ON cu.customer_key = f.customer_key) x
    GROUP BY 1, 2, 3
)
SELECT l1.month_key, l1.category_key, l1.customer_state, l1.txn_count, l1.amount_sum,
       coalesce(ac.active_cards, 0) AS active_cards
FROM l1
LEFT JOIN ac USING (month_key, category_key, customer_state);
CREATE UNIQUE INDEX ON mart.agg_portfolio_monthly (month_key, category_key, customer_state);
COMMENT ON MATERIALIZED VIEW mart.agg_portfolio_monthly IS 'Mức hạt: tháng × ngành × bang | Loại: L2, materialized view';
COMMENT ON COLUMN mart.agg_portfolio_monthly.month_key IS 'Tháng yyyymm | dw.dim_date | -';
COMMENT ON COLUMN mart.agg_portfolio_monthly.category_key IS 'Ngành hàng | dw.dim_category | -';
COMMENT ON COLUMN mart.agg_portfolio_monthly.customer_state IS 'Bang của khách tại thời điểm giao dịch | mart.agg_category_daily | ?? nếu không xác định';
COMMENT ON COLUMN mart.agg_portfolio_monthly.txn_count IS 'Số giao dịch | mart.agg_category_daily | sum từ L1';
COMMENT ON COLUMN mart.agg_portfolio_monthly.amount_sum IS 'Tổng tiền (USD) | mart.agg_category_daily | sum từ L1';
COMMENT ON COLUMN mart.agg_portfolio_monthly.active_cards IS 'Số thẻ hoạt động | dw.fact_card_transaction | count distinct card_id tính lại từ dw';

-- L2: rủi ro tín dụng tháng × hạng thẻ × hạng tín dụng
CREATE MATERIALIZED VIEW mart.mart_credit_risk_monthly AS
SELECT d.month_key,
       c.card_tier,
       p.credit_score_band,
       count(DISTINCT c.card_id)::int AS n_cards,
       sum(s.closing_balance) AS total_balance,
       sum(s.credit_limit) AS total_limit,
       round(sum(s.closing_balance) / nullif(sum(s.credit_limit), 0), 4) AS utilization,
       count(*) FILTER (WHERE s.days_past_due >= 30)::int AS n_dpd30,
       round(count(*) FILTER (WHERE s.days_past_due >= 30)::numeric / count(*), 4) AS dpd30_rate
FROM dw.fact_statement_monthly s
JOIN dw.dim_date d ON d.date_key = s.statement_date_key
JOIN dw.dim_card c ON c.card_key = s.card_key
JOIN dw.dim_customer_profile p ON p.profile_key = s.profile_key
GROUP BY 1, 2, 3;
CREATE UNIQUE INDEX ON mart.mart_credit_risk_monthly (month_key, card_tier, credit_score_band);
COMMENT ON MATERIALIZED VIEW mart.mart_credit_risk_monthly IS 'Mức hạt: tháng sao kê × hạng thẻ × hạng tín dụng | Loại: L2, materialized view';
COMMENT ON COLUMN mart.mart_credit_risk_monthly.month_key IS 'Tháng sao kê | dw.dim_date | -';
COMMENT ON COLUMN mart.mart_credit_risk_monthly.card_tier IS 'Hạng thẻ tại kỳ | dw.dim_card.card_tier | phiên bản tại statement_date';
COMMENT ON COLUMN mart.mart_credit_risk_monthly.credit_score_band IS 'Hạng tín dụng | dw.dim_customer_profile | -';
COMMENT ON COLUMN mart.mart_credit_risk_monthly.n_cards IS 'Số thẻ có sao kê | dw.fact_statement_monthly | count distinct card_id';
COMMENT ON COLUMN mart.mart_credit_risk_monthly.total_balance IS 'Tổng dư nợ cuối kỳ | dw.fact_statement_monthly.closing_balance | semi-additive: chỉ cộng trong cùng tháng';
COMMENT ON COLUMN mart.mart_credit_risk_monthly.total_limit IS 'Tổng hạn mức | dw.fact_statement_monthly.credit_limit | semi-additive';
COMMENT ON COLUMN mart.mart_credit_risk_monthly.utilization IS 'Tỷ lệ sử dụng hạn mức | Tính | total_balance / total_limit';
COMMENT ON COLUMN mart.mart_credit_risk_monthly.n_dpd30 IS 'Số thẻ quá hạn ≥ 30 ngày | dw.fact_statement_monthly.days_past_due | -';
COMMENT ON COLUMN mart.mart_credit_risk_monthly.dpd30_rate IS 'Tỷ lệ quá hạn 30+ | Tính | n_dpd30 / số sao kê';

-- L2: vintage – chất lượng tín dụng theo lứa phát hành thẻ (quý) × số tháng kể từ phát hành (MOB)
CREATE MATERIALIZED VIEW mart.mart_vintage AS
WITH s AS (
    SELECT c.card_id, sd.full_date AS statement_date, s.days_past_due, s.closing_balance, s.credit_limit,
           first_value(c.issue_date) OVER (PARTITION BY c.card_id ORDER BY sd.full_date) AS issue_date
    FROM dw.fact_statement_monthly s
    JOIN dw.dim_card c ON c.card_key = s.card_key
    JOIN dw.dim_date sd ON sd.date_key = s.statement_date_key
), m AS (
    SELECT s.*,
           ((extract(year FROM statement_date) - extract(year FROM issue_date)) * 12
            + extract(month FROM statement_date) - extract(month FROM issue_date))::int AS mob,
           -- đã từng quá hạn 30+ ở một sao kê nào đó đến kỳ này (trong khoảng quan sát của kho)
           bool_or(days_past_due >= 30) OVER (PARTITION BY card_id ORDER BY statement_date) AS ever_dpd30
    FROM s
)
SELECT d.quarter_label AS cohort_quarter, d.year AS cohort_year, m.mob,
       count(*)::int AS n_cards,
       count(*) FILTER (WHERE m.days_past_due >= 30)::int AS n_dpd30,
       count(*) FILTER (WHERE m.ever_dpd30)::int AS n_ever_dpd30,
       sum(m.closing_balance) AS total_balance,
       sum(m.credit_limit) AS total_limit
FROM m JOIN dw.dim_date d ON d.full_date = m.issue_date
GROUP BY 1, 2, 3;
CREATE UNIQUE INDEX ON mart.mart_vintage (cohort_quarter, mob);
COMMENT ON MATERIALIZED VIEW mart.mart_vintage IS 'Mức hạt: lứa phát hành (quý) × số tháng kể từ phát hành | Loại: L2, materialized view';
COMMENT ON COLUMN mart.mart_vintage.cohort_quarter IS 'Lứa thẻ: quý phát hành | dw.dim_card.issue_date (= S3 issued_date) | yyyy-Qn';
COMMENT ON COLUMN mart.mart_vintage.cohort_year IS 'Năm phát hành | dw.dim_date | -';
COMMENT ON COLUMN mart.mart_vintage.mob IS 'Months on book: số tháng từ tháng phát hành đến tháng sao kê | Tính | 0 = tháng phát hành';
COMMENT ON COLUMN mart.mart_vintage.n_cards IS 'Số thẻ có sao kê ở MOB này | dw.fact_statement_monthly | count';
COMMENT ON COLUMN mart.mart_vintage.n_dpd30 IS 'Số thẻ quá hạn 30+ ở MOB này | fact_statement_monthly.days_past_due | days_past_due ≥ 30';
COMMENT ON COLUMN mart.mart_vintage.n_ever_dpd30 IS 'Số thẻ đã từng quá hạn 30+ đến MOB này | fact_statement_monthly | tích lũy trong khoảng quan sát (từ 2019)';
COMMENT ON COLUMN mart.mart_vintage.total_balance IS 'Tổng dư nợ cuối kỳ (USD) | fact_statement_monthly.closing_balance | sum';
COMMENT ON COLUMN mart.mart_vintage.total_limit IS 'Tổng hạn mức (USD) | fact_statement_monthly.credit_limit | sum';

-- L2: roll rate – chuyển nhóm quá hạn giữa hai kỳ sao kê liên tiếp của cùng thẻ
CREATE MATERIALIZED VIEW mart.mart_roll_rate_monthly AS
WITH s AS (
    SELECT c.card_id, s.statement_date_key / 100 AS month_key, s.dpd_bucket, s.closing_balance,
           lag(s.dpd_bucket) OVER (PARTITION BY c.card_id ORDER BY s.statement_date_key) AS prev_bucket
    FROM dw.fact_statement_monthly s
    JOIN dw.dim_card c ON c.card_key = s.card_key
)
SELECT month_key, prev_bucket AS from_bucket, dpd_bucket AS to_bucket,
       count(*)::int AS n_cards, sum(closing_balance) AS total_balance
FROM s WHERE prev_bucket IS NOT NULL
GROUP BY 1, 2, 3;
CREATE UNIQUE INDEX ON mart.mart_roll_rate_monthly (month_key, from_bucket, to_bucket);
COMMENT ON MATERIALIZED VIEW mart.mart_roll_rate_monthly IS 'Mức hạt: tháng sao kê × nhóm DPD kỳ trước × nhóm DPD kỳ này | Loại: L2, materialized view';
COMMENT ON COLUMN mart.mart_roll_rate_monthly.month_key IS 'Tháng sao kê kỳ này | dw.dim_date | yyyymm';
COMMENT ON COLUMN mart.mart_roll_rate_monthly.from_bucket IS 'Nhóm DPD ở sao kê kỳ trước | fact_statement_monthly.dpd_bucket | 0, 30-59, 60-89, 90+';
COMMENT ON COLUMN mart.mart_roll_rate_monthly.to_bucket IS 'Nhóm DPD ở sao kê kỳ này | fact_statement_monthly.dpd_bucket | -';
COMMENT ON COLUMN mart.mart_roll_rate_monthly.n_cards IS 'Số thẻ chuyển từ from_bucket sang to_bucket | Tính | count';
COMMENT ON COLUMN mart.mart_roll_rate_monthly.total_balance IS 'Dư nợ cuối kỳ của các thẻ đó (USD) | fact_statement_monthly.closing_balance | sum';

-- L2: gian lận tháng × ngành × giờ (drill-across: tổng hợp riêng rồi FULL OUTER JOIN)
CREATE MATERIALIZED VIEW mart.mart_fraud_monthly AS
WITH t AS (
    SELECT d.month_key, f.category_key, f.time_key,
           count(*)::int AS n_txn, sum(f.amount_usd) AS amount_sum
    FROM dw.fact_card_transaction f
    JOIN dw.dim_date d ON d.date_key = f.date_key
    GROUP BY 1, 2, 3
), c AS (
    SELECT d.month_key, k.category_key, k.txn_time_key AS time_key,
           count(*)::int AS n_fraud_confirmed,
           sum(k.disputed_amount) AS fraud_amount,
           sum(k.chargeback_amount) AS chargeback_amount
    FROM dw.fact_fraud_case k
    JOIN dw.dim_date d ON d.date_key = k.txn_date_key
    WHERE k.is_confirmed
    GROUP BY 1, 2, 3
)
SELECT coalesce(t.month_key, c.month_key) AS month_key,
       coalesce(t.category_key, c.category_key) AS category_key,
       coalesce(t.time_key, c.time_key) AS time_key,
       coalesce(t.n_txn, 0) AS n_txn,
       coalesce(t.amount_sum, 0) AS amount_sum,
       coalesce(c.n_fraud_confirmed, 0) AS n_fraud_confirmed,
       coalesce(c.fraud_amount, 0) AS fraud_amount,
       coalesce(c.chargeback_amount, 0) AS chargeback_amount
FROM t
FULL OUTER JOIN c ON c.month_key = t.month_key AND c.category_key = t.category_key AND c.time_key = t.time_key;
CREATE UNIQUE INDEX ON mart.mart_fraud_monthly (month_key, category_key, time_key);
COMMENT ON MATERIALIZED VIEW mart.mart_fraud_monthly IS 'Mức hạt: tháng giao dịch × ngành × giờ | Loại: L2, materialized view (drill-across 2 fact)';
COMMENT ON COLUMN mart.mart_fraud_monthly.month_key IS 'Tháng giao dịch | dw.dim_date | gian lận tính theo ngày giao dịch gốc';
COMMENT ON COLUMN mart.mart_fraud_monthly.category_key IS 'Ngành hàng | dw.dim_category | -';
COMMENT ON COLUMN mart.mart_fraud_monthly.time_key IS 'Giờ giao dịch | dw.dim_time | -';
COMMENT ON COLUMN mart.mart_fraud_monthly.n_txn IS 'Số giao dịch | dw.fact_card_transaction | count';
COMMENT ON COLUMN mart.mart_fraud_monthly.amount_sum IS 'Tổng tiền giao dịch | dw.fact_card_transaction | sum';
COMMENT ON COLUMN mart.mart_fraud_monthly.n_fraud_confirmed IS 'Số vụ gian lận đã kết luận | dw.fact_fraud_case | is_confirmed';
COMMENT ON COLUMN mart.mart_fraud_monthly.fraud_amount IS 'Giá trị gian lận đã kết luận | dw.fact_fraud_case.disputed_amount | sum';
COMMENT ON COLUMN mart.mart_fraud_monthly.chargeback_amount IS 'Số tiền hoàn trả được | dw.fact_fraud_case.chargeback_amount | sum';

-- L2: hiệu quả mô hình theo tháng (bảng thường, tính lại mỗi cuối tháng)
CREATE TABLE mart.mart_model_performance_monthly (
    model_key            smallint NOT NULL,
    month_key            integer NOT NULL,
    n_scored             integer NOT NULL,
    n_alerts             integer NOT NULL,
    alert_rate           numeric(8,5),
    n_fraud_known        integer NOT NULL,
    tp                   integer NOT NULL,
    fp                   integer NOT NULL,
    fn                   integer NOT NULL,
    precision            numeric(8,5),
    recall               numeric(8,5),
    fraud_amount_known   numeric(14,2),
    fraud_amount_caught  numeric(14,2),
    recall_amount        numeric(8,5),
    median_lead_days     numeric(6,1),
    is_mature            boolean NOT NULL,
    as_of_date           date NOT NULL,
    PRIMARY KEY (model_key, month_key)
);
COMMENT ON TABLE mart.mart_model_performance_monthly IS 'Mức hạt: một phiên bản mô hình × một tháng giao dịch | Loại: L2, bảng tính lại cuối tháng';
COMMENT ON COLUMN mart.mart_model_performance_monthly.model_key IS 'Phiên bản mô hình | dw.dim_model | -';
COMMENT ON COLUMN mart.mart_model_performance_monthly.month_key IS 'Tháng giao dịch | dw.dim_date | -';
COMMENT ON COLUMN mart.mart_model_performance_monthly.n_scored IS 'Số giao dịch được chấm | dw.fact_fraud_score | count';
COMMENT ON COLUMN mart.mart_model_performance_monthly.n_alerts IS 'Số cảnh báo | dw.fact_fraud_score.alert_flag | count';
COMMENT ON COLUMN mart.mart_model_performance_monthly.alert_rate IS 'Tỷ lệ cảnh báo | Tính | n_alerts / n_scored';
COMMENT ON COLUMN mart.mart_model_performance_monthly.n_fraud_known IS 'Số giao dịch gian lận đã kết luận tính đến as_of_date | dw.fact_fraud_case | resolved_date ≤ as_of_date';
COMMENT ON COLUMN mart.mart_model_performance_monthly.tp IS 'Cảnh báo đúng | Tính | alert ∧ confirmed';
COMMENT ON COLUMN mart.mart_model_performance_monthly.fp IS 'Cảnh báo sai | Tính | alert ∧ ¬confirmed';
COMMENT ON COLUMN mart.mart_model_performance_monthly.fn IS 'Bỏ sót | Tính | ¬alert ∧ confirmed';
COMMENT ON COLUMN mart.mart_model_performance_monthly.precision IS 'Độ chính xác | Tính | tp / (tp + fp)';
COMMENT ON COLUMN mart.mart_model_performance_monthly.recall IS 'Độ phủ | Tính | tp / (tp + fn)';
COMMENT ON COLUMN mart.mart_model_performance_monthly.fraud_amount_known IS 'Giá trị gian lận đã biết | dw.fact_fraud_case.disputed_amount | -';
COMMENT ON COLUMN mart.mart_model_performance_monthly.fraud_amount_caught IS 'Giá trị gian lận được cảnh báo | Tính | tp';
COMMENT ON COLUMN mart.mart_model_performance_monthly.recall_amount IS 'Độ phủ theo giá trị | Tính | caught / known';
COMMENT ON COLUMN mart.mart_model_performance_monthly.median_lead_days IS 'Trung vị số ngày phát hiện sớm hơn khiếu nại | dw.fact_fraud_case.report_lag_days | trên các vụ tp';
COMMENT ON COLUMN mart.mart_model_performance_monthly.is_mature IS 'Tháng đã đủ thời gian chờ nhãn | Tính | cuối tháng + 60 ngày ≤ as_of_date';
COMMENT ON COLUMN mart.mart_model_performance_monthly.as_of_date IS 'Ngày tham chiếu khi tính | ETL | ngày nghiệp vụ của batch';

-- L3: danh mục theo quý
CREATE MATERIALIZED VIEW mart.mart_portfolio_quarterly AS
WITH q AS (
    SELECT DISTINCT month_key, quarter_label FROM dw.dim_date WHERE date_key > 0
), act AS (
    SELECT quarter_label, count(*)::int AS active_cards
    FROM (SELECT DISTINCT d.quarter_label, a.card_id
          FROM mart.agg_card_daily a JOIN dw.dim_date d ON d.date_key = a.date_key) x
    GROUP BY 1
), pm AS (
    SELECT q.quarter_label, sum(p.txn_count)::bigint AS txn_count, sum(p.amount_sum) AS amount_sum
    FROM mart.agg_portfolio_monthly p JOIN q USING (month_key)
    GROUP BY 1
), cr AS (
    SELECT q.quarter_label, round(avg(m.util), 4) AS avg_utilization
    FROM (SELECT month_key, sum(total_balance) / nullif(sum(total_limit), 0) AS util
          FROM mart.mart_credit_risk_monthly GROUP BY 1) m
    JOIN q USING (month_key)
    GROUP BY 1
), fr AS (
    SELECT q.quarter_label, sum(f.fraud_amount) AS fraud_amount
    FROM mart.mart_fraud_monthly f JOIN q USING (month_key)
    GROUP BY 1
)
SELECT pm.quarter_label, coalesce(act.active_cards, 0) AS active_cards, pm.txn_count, pm.amount_sum,
       cr.avg_utilization, coalesce(fr.fraud_amount, 0) AS fraud_amount,
       round(coalesce(fr.fraud_amount, 0) / nullif(pm.amount_sum, 0) * 10000, 2) AS fraud_rate_bps
FROM pm
LEFT JOIN act USING (quarter_label)
LEFT JOIN cr USING (quarter_label)
LEFT JOIN fr USING (quarter_label);
CREATE UNIQUE INDEX ON mart.mart_portfolio_quarterly (quarter_label);
COMMENT ON MATERIALIZED VIEW mart.mart_portfolio_quarterly IS 'Mức hạt: một quý | Loại: L3, materialized view';
COMMENT ON COLUMN mart.mart_portfolio_quarterly.quarter_label IS 'Quý, ví dụ 2020-Q1 | dw.dim_date | -';
COMMENT ON COLUMN mart.mart_portfolio_quarterly.active_cards IS 'Số thẻ hoạt động trong quý | mart.agg_card_daily | count distinct card_id';
COMMENT ON COLUMN mart.mart_portfolio_quarterly.txn_count IS 'Số giao dịch | mart.agg_portfolio_monthly | sum';
COMMENT ON COLUMN mart.mart_portfolio_quarterly.amount_sum IS 'Tổng chi tiêu (USD) | mart.agg_portfolio_monthly | sum';
COMMENT ON COLUMN mart.mart_portfolio_quarterly.avg_utilization IS 'Tỷ lệ sử dụng hạn mức bình quân | mart.mart_credit_risk_monthly | trung bình các tháng (không cộng dư nợ theo thời gian)';
COMMENT ON COLUMN mart.mart_portfolio_quarterly.fraud_amount IS 'Giá trị gian lận đã kết luận | mart.mart_fraud_monthly | sum';
COMMENT ON COLUMN mart.mart_portfolio_quarterly.fraud_rate_bps IS 'Tỷ lệ gian lận theo giá trị (điểm cơ bản) | Tính | fraud_amount / amount_sum × 10000';
