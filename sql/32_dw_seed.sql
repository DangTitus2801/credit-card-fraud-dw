-- Dữ liệu tĩnh: dim_date, dim_time, dim_category, dim_customer_profile, dòng -1, rule_baseline r1
-- (is_us_holiday được cập nhật bởi init-db từ config.US_HOLIDAYS)

INSERT INTO dw.dim_date
SELECT to_char(d, 'YYYYMMDD')::int,
       d::date,
       extract(day FROM d)::smallint,
       extract(month FROM d)::smallint,
       extract(quarter FROM d)::smallint,
       extract(year FROM d)::smallint,
       to_char(d, 'YYYYMM')::int,
       to_char(d, 'YYYY') || '-Q' || extract(quarter FROM d),
       extract(week FROM d)::smallint,
       extract(isodow FROM d)::smallint,
       (ARRAY['Thứ Hai','Thứ Ba','Thứ Tư','Thứ Năm','Thứ Sáu','Thứ Bảy','Chủ nhật'])[extract(isodow FROM d)::int],
       extract(isodow FROM d) IN (6, 7),
       false,
       d::date = (date_trunc('month', d) + interval '1 month - 1 day')::date
FROM generate_series(timestamp '2016-01-01', timestamp '2021-12-31', interval '1 day') AS d;
INSERT INTO dw.dim_date (date_key, full_date, day_name_vi, quarter_label, is_weekend, is_us_holiday, is_month_end)
VALUES (-1, NULL, 'Chưa có', 'N/A', false, false, false);

INSERT INTO dw.dim_time
SELECT h, lpad(h::text, 2, '0') || ':00',
       CASE WHEN h BETWEEN 6 AND 11 THEN 'Sáng'
            WHEN h BETWEEN 12 AND 17 THEN 'Chiều'
            WHEN h BETWEEN 18 AND 21 THEN 'Tối'
            ELSE 'Đêm' END,
       h IN (22, 23, 0, 1, 2, 3)
FROM generate_series(0, 23) AS h;
INSERT INTO dw.dim_time VALUES (-1, 'N/A', 'Không rõ', false);

INSERT INTO dw.dim_category VALUES
 (1,  'entertainment',  'Giải trí',             'CARD_PRESENT', 'Tại điểm bán'),
 (2,  'food_dining',    'Ăn uống',              'CARD_PRESENT', 'Tại điểm bán'),
 (3,  'gas_transport',  'Xăng dầu & di chuyển', 'CARD_PRESENT', 'Tại điểm bán'),
 (4,  'grocery_net',    'Thực phẩm',            'ONLINE',       'Trực tuyến'),
 (5,  'grocery_pos',    'Thực phẩm',            'CARD_PRESENT', 'Tại điểm bán'),
 (6,  'health_fitness', 'Sức khỏe & thể thao',  'CARD_PRESENT', 'Tại điểm bán'),
 (7,  'home',           'Nhà cửa',              'CARD_PRESENT', 'Tại điểm bán'),
 (8,  'kids_pets',      'Trẻ em & thú cưng',    'CARD_PRESENT', 'Tại điểm bán'),
 (9,  'misc_net',       'Khác',                 'ONLINE',       'Trực tuyến'),
 (10, 'misc_pos',       'Khác',                 'CARD_PRESENT', 'Tại điểm bán'),
 (11, 'personal_care',  'Chăm sóc cá nhân',     'CARD_PRESENT', 'Tại điểm bán'),
 (12, 'shopping_net',   'Mua sắm',              'ONLINE',       'Trực tuyến'),
 (13, 'shopping_pos',   'Mua sắm',              'CARD_PRESENT', 'Tại điểm bán'),
 (14, 'travel',         'Du lịch',              'CARD_PRESENT', 'Tại điểm bán'),
 (-1, 'unknown',        'Không xác định',       'UNKNOWN',      'Không rõ');

INSERT INTO dw.dim_customer_profile
SELECT row_number() OVER (ORDER BY a.o, i.o, c.o)::smallint, a.v, i.v, c.v
FROM (VALUES (1,'18-25'),(2,'26-35'),(3,'36-50'),(4,'51-65'),(5,'65+')) AS a(o, v)
CROSS JOIN (VALUES (1,'<30K'),(2,'30-50K'),(3,'50-80K'),(4,'80-120K'),(5,'>120K')) AS i(o, v)
CROSS JOIN (VALUES (1,'A'),(2,'B'),(3,'C'),(4,'D'),(5,'E')) AS c(o, v);
INSERT INTO dw.dim_customer_profile VALUES (-1, 'N/A', 'N/A', '?');

INSERT INTO dw.dim_customer (customer_key, customer_id, full_name, gender, is_inferred,
                             valid_from, valid_to, is_current, version, source_system)
OVERRIDING SYSTEM VALUE
VALUES (-1, 'UNKNOWN', 'Không xác định', 'U', false, '1900-01-01', '9999-12-31', true, 1, 'seed');

INSERT INTO dw.dim_card (card_key, card_id, card_token, pan_masked, brand, card_tier, customer_id,
                         valid_from, valid_to, is_current, version, source_system)
OVERRIDING SYSTEM VALUE
VALUES (-1, 'UNKNOWN', repeat('0', 64), 'N/A', 'Other', 'Unknown', 'UNKNOWN',
        '1900-01-01', '9999-12-31', true, 1, 'seed');

INSERT INTO dw.dim_merchant (merchant_key, merchant_code, merchant_name, merchant_name_raw, source_system)
OVERRIDING SYSTEM VALUE
VALUES (-1, 'UNKNOWN', 'Không xác định', NULL, 'seed');

-- Đăng ký baseline quy tắc r1 ngay khi init-db
INSERT INTO dw.dim_model (model_name, model_version, algorithm, threshold, feature_list,
                          train_metrics, valid_from, valid_to, is_current, version)
VALUES ('rule_baseline', 'r1', 'RuleSet', 0.5,
        ARRAY['amt_ratio_30d', 'amount_usd', 'is_night', 'txn_cnt_1h', 'is_online'],
        '{}'::jsonb, '2020-01-01', '9999-12-31', true, 1);
