-- Phần nâng cấp: bảng phụ và hàm tính feature point-in-time cho mô hình gian lận

CREATE TABLE ml.card_merchant_first_seen (
    card_id       varchar(10) NOT NULL,
    merchant_key  integer NOT NULL,
    first_ts      timestamp NOT NULL,
    PRIMARY KEY (card_id, merchant_key)
);
COMMENT ON TABLE ml.card_merchant_first_seen IS 'Lần đầu một thẻ giao dịch với một merchant – cập nhật cuối bước 7 của batch';

-- Một dòng cho mỗi giao dịch có txn_ts ∈ [p_from, p_to).
-- Mọi cửa sổ PARTITION BY card_id (khóa bền), ORDER BY txn_ts và chỉ dùng giao dịch có thời điểm NHỎ HƠN hẳn
-- giao dịch đang xét (không nhìn trước tương lai). Thay vì EXCLUDE GROUP (buộc Postgres tính lại cả khung cho
-- từng dòng), khung tính gồm cả các dòng cùng thời điểm rồi trừ đi phần "cùng thời điểm" (khung CURRENT ROW):
-- count/sum trượt được theo thời gian nên chi phí tuyến tính theo số dòng.
CREATE FUNCTION ml.compute_features(p_from timestamp, p_to timestamp)
RETURNS TABLE (
    trans_num            varchar,
    txn_ts               timestamp,
    card_id              varchar,
    date_key             integer,
    time_key             smallint,
    card_key             integer,
    customer_key         integer,
    merchant_key         integer,
    category_key         smallint,
    amount_usd           numeric,
    log_amount           double precision,
    amt_ratio_30d        double precision,
    txn_cnt_1h           integer,
    txn_cnt_24h          integer,
    amt_sum_24h          numeric,
    secs_since_prev_txn  integer,
    hour                 integer,
    is_night             boolean,
    day_of_week          integer,
    category_code        varchar,
    is_online            boolean,
    distance_km          double precision,
    customer_age         integer,
    is_new_merchant      boolean,
    util_last_statement  double precision,
    has_statement        boolean,
    credit_limit         numeric,
    card_tier            varchar,
    amt_z_30d            double precision,
    amt_max_24h          double precision,
    night_cnt_24h        integer,
    hi_amt_cnt_24h       integer
)
LANGUAGE sql STABLE
AS $fn$
WITH base AS (
    SELECT f.trans_num AS b_trans_num, f.txn_ts AS b_ts, c.card_id AS b_card_id,
           f.date_key AS b_date_key, f.time_key AS b_time_key, f.card_key AS b_card_key,
           f.customer_key AS b_customer_key, f.merchant_key AS b_merchant_key,
           f.category_key AS b_category_key, f.amount_usd AS b_amt,
           f.secs_since_prev_txn AS b_secs, f.is_online AS b_online, f.distance_km AS b_dist,
           f.customer_age AS b_age, c.credit_limit AS b_limit, c.card_tier AS b_tier, bt.is_night AS b_night
    FROM dw.fact_card_transaction f
    JOIN dw.dim_card c ON c.card_key = f.card_key
    JOIN dw.dim_time bt ON bt.time_key = f.time_key
    WHERE f.txn_ts >= p_from - interval '30 days' AND f.txn_ts < p_to
), wr AS (
    -- cửa sổ 30 ngày và lần đầu gặp merchant: cần toàn bộ dữ liệu đọc vào
    SELECT b.*,
           count(*)   OVER w30 - count(*)   OVER peer AS cnt_30d,
           sum(b_amt) OVER w30 - sum(b_amt) OVER peer AS sum_30d,
           sum(b_amt * b_amt) OVER w30 - sum(b_amt * b_amt) OVER peer AS sq_30d,
           -- giao dịch thuộc nhóm thời điểm sớm nhất của cặp thẻ–merchant trong cửa sổ đọc = chưa gặp trong cửa sổ
           b_ts = min(b_ts) OVER (PARTITION BY b_card_id, b_merchant_key) AS first_in_window
    FROM base b
    WINDOW peer AS (PARTITION BY b_card_id ORDER BY b_ts RANGE BETWEEN CURRENT ROW AND CURRENT ROW),
           w30 AS (PARTITION BY b_card_id ORDER BY b_ts RANGE BETWEEN INTERVAL '30 days' PRECEDING AND CURRENT ROW)
), ws AS (
    -- cửa sổ 1 giờ / 24 giờ chỉ cần dữ liệu từ p_from − 24 giờ, nên tính trên phần nhỏ đó
    SELECT b.b_trans_num AS s_trans_num, b.b_ts AS s_ts,
           count(*)   OVER w1h - count(*)   OVER peer AS cnt_1h,
           count(*)   OVER w24 - count(*)   OVER peer AS cnt_24h,
           sum(b_amt) OVER w24 - sum(b_amt) OVER peer AS sum_24h,
           count(*) FILTER (WHERE b_night) OVER w24 - count(*) FILTER (WHERE b_night) OVER peer AS night_24h,
           count(*) FILTER (WHERE b_amt >= 200) OVER w24 - count(*) FILTER (WHERE b_amt >= 200) OVER peer AS hi_24h,
           -- max không trừ được nên dùng EXCLUDE GROUP; khung 24 giờ chỉ vài dòng nên vẫn rẻ
           max(b_amt) OVER (PARTITION BY b_card_id ORDER BY b_ts
                            RANGE BETWEEN INTERVAL '24 hours' PRECEDING AND CURRENT ROW EXCLUDE GROUP) AS max_24h
    FROM base b
    WHERE b.b_ts >= p_from - interval '24 hours'
    WINDOW peer AS (PARTITION BY b_card_id ORDER BY b_ts RANGE BETWEEN CURRENT ROW AND CURRENT ROW),
           w1h AS (PARTITION BY b_card_id ORDER BY b_ts RANGE BETWEEN INTERVAL '1 hour' PRECEDING AND CURRENT ROW),
           w24 AS (PARTITION BY b_card_id ORDER BY b_ts RANGE BETWEEN INTERVAL '24 hours' PRECEDING AND CURRENT ROW)
), w AS (
    SELECT wr.*, ws.cnt_1h, ws.cnt_24h, ws.sum_24h, ws.night_24h, ws.hi_24h, ws.max_24h,
           sum_30d / nullif(cnt_30d, 0) AS avg_30d,
           -- phương sai mẫu của số tiền 30 ngày trước (cần ≥ 2 giao dịch)
           CASE WHEN cnt_30d > 1 THEN (sq_30d - sum_30d * sum_30d / cnt_30d) / (cnt_30d - 1) END AS var_30d
    FROM wr JOIN ws ON ws.s_trans_num = wr.b_trans_num AND ws.s_ts = wr.b_ts
    WHERE wr.b_ts >= p_from
), st AS (
    -- sao kê của từng card_id, áp dụng cho giao dịch có ngày > statement_date và ≤ sao kê kế tiếp
    SELECT sc.card_id AS s_card_id, sd.full_date AS s_date,
           lead(sd.full_date) OVER (PARTITION BY sc.card_id ORDER BY sd.full_date) AS s_next,
           s.utilization_ratio AS s_util
    FROM dw.fact_statement_monthly s
    JOIN dw.dim_card sc ON sc.card_key = s.card_key
    JOIN dw.dim_date sd ON sd.date_key = s.statement_date_key
    WHERE sd.full_date < p_to::date
)
SELECT w.b_trans_num, w.b_ts, w.b_card_id, w.b_date_key, w.b_time_key, w.b_card_key,
       w.b_customer_key, w.b_merchant_key, w.b_category_key,
       w.b_amt,
       ln(1 + w.b_amt::double precision),
       coalesce(w.b_amt::double precision / nullif(w.avg_30d, 0)::double precision, 1.0),
       w.cnt_1h::int,
       w.cnt_24h::int,
       coalesce(w.sum_24h, 0),
       coalesce(w.b_secs, 2592000),
       t.time_key::int,
       t.is_night,
       d.day_of_week::int,
       k.category_code,
       w.b_online,
       w.b_dist::double precision,
       w.b_age::int,
       (w.first_in_window AND NOT EXISTS (
            SELECT 1 FROM ml.card_merchant_first_seen fs
            WHERE fs.card_id = w.b_card_id AND fs.merchant_key = w.b_merchant_key
              AND fs.first_ts < w.b_ts)),
       CASE WHEN st.s_date IS NULL THEN NULL ELSE st.s_util::double precision END,
       st.s_date IS NOT NULL,
       w.b_limit,
       w.b_tier,
       CASE WHEN w.var_30d > 0 THEN ((w.b_amt - w.avg_30d) / sqrt(w.var_30d))::double precision ELSE 0.0 END,
       coalesce(w.max_24h, 0)::double precision,
       w.night_24h::int,
       w.hi_24h::int
FROM w
JOIN dw.dim_time t ON t.time_key = w.b_time_key
JOIN dw.dim_date d ON d.date_key = w.b_date_key
JOIN dw.dim_category k ON k.category_key = w.b_category_key
LEFT JOIN st ON st.s_card_id = w.b_card_id
            AND w.b_ts::date > st.s_date
            AND (st.s_next IS NULL OR w.b_ts::date <= st.s_next)
WHERE w.b_ts >= p_from
$fn$;
COMMENT ON FUNCTION ml.compute_features(timestamp, timestamp) IS
    'Feature point-in-time cho giao dịch có txn_ts ∈ [p_from, p_to); chỉ dùng dữ liệu có thời điểm nhỏ hơn hẳn';
