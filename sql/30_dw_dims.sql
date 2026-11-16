-- Dimension của kho. Khoảng hiệu lực SCD2 nửa mở [valid_from, valid_to).

-- dim_date: lịch theo ngày (tĩnh)
CREATE TABLE dw.dim_date (
    date_key       integer PRIMARY KEY,
    full_date      date UNIQUE,
    day_of_month   smallint,
    month          smallint,
    quarter        smallint,
    year           smallint,
    month_key      integer,
    quarter_label  varchar(7),
    iso_week       smallint,
    day_of_week    smallint,
    day_name_vi    varchar(10),
    is_weekend     boolean,
    is_us_holiday  boolean,
    is_month_end   boolean
);
CREATE INDEX ON dw.dim_date (month_key);
COMMENT ON TABLE dw.dim_date IS 'Mức hạt: một ngày dương lịch 2016–2021 (từ 2016 để chứa ngày nộp hồ sơ mở thẻ S3) | Loại: dimension tĩnh, role-playing';
COMMENT ON COLUMN dw.dim_date.date_key IS 'Khóa ngày yyyymmdd; -1 = Chưa xảy ra | Sinh | yyyymmdd';
COMMENT ON COLUMN dw.dim_date.full_date IS 'Ngày dương lịch | Sinh | NULL ở dòng -1';
COMMENT ON COLUMN dw.dim_date.day_of_month IS 'Ngày trong tháng | Sinh | -';
COMMENT ON COLUMN dw.dim_date.month IS 'Tháng 1–12 | Sinh | -';
COMMENT ON COLUMN dw.dim_date.quarter IS 'Quý 1–4 | Sinh | -';
COMMENT ON COLUMN dw.dim_date.year IS 'Năm | Sinh | -';
COMMENT ON COLUMN dw.dim_date.month_key IS 'Khóa tháng yyyymm | Sinh | -';
COMMENT ON COLUMN dw.dim_date.quarter_label IS 'Nhãn quý, ví dụ 2020-Q1 | Sinh | -';
COMMENT ON COLUMN dw.dim_date.iso_week IS 'Tuần ISO | Sinh | -';
COMMENT ON COLUMN dw.dim_date.day_of_week IS 'Thứ trong tuần, 1 = Thứ Hai … 7 = Chủ nhật | Sinh | ISO';
COMMENT ON COLUMN dw.dim_date.day_name_vi IS 'Tên thứ tiếng Việt | Sinh | -';
COMMENT ON COLUMN dw.dim_date.is_weekend IS 'Cuối tuần (Thứ Bảy, Chủ nhật) | Sinh | -';
COMMENT ON COLUMN dw.dim_date.is_us_holiday IS 'Ngày lễ liên bang Mỹ | config.US_HOLIDAYS | -';
COMMENT ON COLUMN dw.dim_date.is_month_end IS 'Ngày cuối tháng | Sinh | -';

-- dim_time: 24 giờ trong ngày (tĩnh)
CREATE TABLE dw.dim_time (
    time_key     smallint PRIMARY KEY,
    hour_label   char(5),
    day_part_vi  varchar(10),
    is_night     boolean
);
COMMENT ON TABLE dw.dim_time IS 'Mức hạt: một giờ trong ngày | Loại: dimension tĩnh';
COMMENT ON COLUMN dw.dim_time.time_key IS 'Giờ 0–23; -1 = không xác định | Sinh | -';
COMMENT ON COLUMN dw.dim_time.hour_label IS 'Nhãn giờ hh:00 | Sinh | -';
COMMENT ON COLUMN dw.dim_time.day_part_vi IS 'Buổi: Sáng/Chiều/Tối/Đêm | Sinh | 06–11 Sáng, 12–17 Chiều, 18–21 Tối, 22–05 Đêm';
COMMENT ON COLUMN dw.dim_time.is_night IS 'Giờ đêm rủi ro | Sinh | giờ ∈ {22,23,0,1,2,3}';

-- dim_customer: khách hàng – SCD2 địa chỉ, nghề; SCD1 tên, giới tính, ngày sinh
CREATE TABLE dw.dim_customer (
    customer_key   integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    customer_id    varchar(10) NOT NULL,
    full_name      varchar(100),
    gender         char(1),
    date_of_birth  date,
    job            varchar(100),
    street         varchar(100),
    city           varchar(60),
    state          varchar(2),
    zip            varchar(10),
    lat            numeric(9,6),
    long           numeric(9,6),
    city_pop       integer,
    city_pop_band  varchar(10),
    is_inferred    boolean NOT NULL DEFAULT false,
    was_inferred   boolean NOT NULL DEFAULT false,
    valid_from     timestamp NOT NULL,
    valid_to       timestamp NOT NULL DEFAULT '9999-12-31',
    is_current     boolean NOT NULL,
    version        smallint NOT NULL,
    source_system  varchar(10),
    batch_id       integer,
    load_ts        timestamptz DEFAULT now(),
    UNIQUE (customer_id, valid_from)
);
CREATE INDEX ON dw.dim_customer (customer_id, valid_from, valid_to);
COMMENT ON TABLE dw.dim_customer IS 'Mức hạt: một phiên bản thông tin của một khách hàng | Loại: dimension SCD2 (địa chỉ, nghề) + SCD1 (tên, giới tính, ngày sinh)';
COMMENT ON COLUMN dw.dim_customer.customer_key IS 'Khóa thay thế | ETL | identity; -1 = không xác định';
COMMENT ON COLUMN dw.dim_customer.customer_id IS 'Mã khách hàng (khóa nghiệp vụ) | S2 customer.customer_id | inferred: INF- + 6 ký tự đầu card_token';
COMMENT ON COLUMN dw.dim_customer.full_name IS 'Họ tên | S2 customer.full_name | SCD1, R8';
COMMENT ON COLUMN dw.dim_customer.gender IS 'Giới tính M/F/U | S2 customer.gender | SCD1, R4 (Nam/Nữ → M/F)';
COMMENT ON COLUMN dw.dim_customer.date_of_birth IS 'Ngày sinh | S2 customer.date_of_birth | SCD1, R5';
COMMENT ON COLUMN dw.dim_customer.job IS 'Nghề nghiệp | S2 customer_job_history.job | SCD2';
COMMENT ON COLUMN dw.dim_customer.street IS 'Địa chỉ | S2 customer_address_history.street | SCD2';
COMMENT ON COLUMN dw.dim_customer.city IS 'Thành phố | S2 customer_address_history.city | SCD2';
COMMENT ON COLUMN dw.dim_customer.state IS 'Bang (mã 2 ký tự) | S2 customer_address_history.state | SCD2';
COMMENT ON COLUMN dw.dim_customer.zip IS 'Mã bưu chính | S2 customer_address_history.zip | SCD2';
COMMENT ON COLUMN dw.dim_customer.lat IS 'Vĩ độ nơi ở | S2 customer_address_history.lat | SCD2';
COMMENT ON COLUMN dw.dim_customer.long IS 'Kinh độ nơi ở | S2 customer_address_history.long | SCD2';
COMMENT ON COLUMN dw.dim_customer.city_pop IS 'Dân số thành phố | S2 customer_address_history.city_pop | SCD2';
COMMENT ON COLUMN dw.dim_customer.city_pop_band IS 'Nhóm dân số thành phố | Suy từ city_pop | <10K, 10K-100K, 100K-1M, >1M';
COMMENT ON COLUMN dw.dim_customer.is_inferred IS 'Dòng tạm (inferred member) chờ S2 | ETL | 11.5';
COMMENT ON COLUMN dw.dim_customer.was_inferred IS 'Từng là inferred member, đã hoàn thiện tại chỗ | ETL | 11.5';
COMMENT ON COLUMN dw.dim_customer.valid_from IS 'Bắt đầu hiệu lực (thời gian nghiệp vụ) | S2 valid_from | nửa mở [from, to)';
COMMENT ON COLUMN dw.dim_customer.valid_to IS 'Hết hiệu lực | ETL | 9999-12-31 nếu hiện tại';
COMMENT ON COLUMN dw.dim_customer.is_current IS 'Phiên bản hiện tại | ETL | -';
COMMENT ON COLUMN dw.dim_customer.version IS 'Số thứ tự phiên bản | ETL | bắt đầu 1';
COMMENT ON COLUMN dw.dim_customer.source_system IS 'Nguồn tạo dòng | ETL | s2 hoặc s1 (inferred)';
COMMENT ON COLUMN dw.dim_customer.batch_id IS 'Batch ghi gần nhất | ETL | -';
COMMENT ON COLUMN dw.dim_customer.load_ts IS 'Thời điểm nạp | ETL | -';

-- dim_customer_profile: mini-dimension nhóm tuổi × thu nhập × hạng tín dụng (tĩnh)
CREATE TABLE dw.dim_customer_profile (
    profile_key        smallint PRIMARY KEY,
    age_band           varchar(10),
    income_band        varchar(10),
    credit_score_band  char(1),
    UNIQUE (age_band, income_band, credit_score_band)
);
COMMENT ON TABLE dw.dim_customer_profile IS 'Mức hạt: một tổ hợp nhóm tuổi × thu nhập × hạng tín dụng | Loại: mini-dimension tĩnh';
COMMENT ON COLUMN dw.dim_customer_profile.profile_key IS 'Khóa hồ sơ | Sinh | 1–125; -1 = không xác định';
COMMENT ON COLUMN dw.dim_customer_profile.age_band IS 'Nhóm tuổi | Tính tại statement_date | 18-25, 26-35, 36-50, 51-65, 65+';
COMMENT ON COLUMN dw.dim_customer_profile.income_band IS 'Nhóm thu nhập năm (USD) | S2 customer_credit_profile.annual_income | <30K, 30-50K, 50-80K, 80-120K, >120K';
COMMENT ON COLUMN dw.dim_customer_profile.credit_score_band IS 'Hạng tín dụng | S2 customer_credit_profile.credit_score | A≥750, B 700–749, C 650–699, D 600–649, E<600';

-- dim_card: thẻ – SCD2 hạn mức, hạng; SCD1 trạng thái; SCD3 hạn mức trước đó
CREATE TABLE dw.dim_card (
    card_key            integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    card_id             varchar(10) NOT NULL,
    card_token          char(64) NOT NULL,
    pan_masked          varchar(19),
    brand               varchar(20),
    card_tier           varchar(10),
    credit_limit        numeric(12,2),
    prior_credit_limit  numeric(12,2),
    issue_date          date,
    card_status         varchar(10),
    customer_id         varchar(10),
    is_inferred         boolean NOT NULL DEFAULT false,
    was_inferred        boolean NOT NULL DEFAULT false,
    valid_from          timestamp NOT NULL,
    valid_to            timestamp NOT NULL DEFAULT '9999-12-31',
    is_current          boolean NOT NULL,
    version             smallint NOT NULL,
    source_system       varchar(10),
    batch_id            integer,
    load_ts             timestamptz DEFAULT now(),
    UNIQUE (card_id, valid_from)
);
CREATE INDEX ON dw.dim_card (card_token);
CREATE INDEX ON dw.dim_card (card_id, valid_from, valid_to);
COMMENT ON TABLE dw.dim_card IS 'Mức hạt: một phiên bản của một thẻ | Loại: dimension SCD2 (hạn mức, hạng) + SCD1 (trạng thái) + SCD3 (hạn mức trước)';
COMMENT ON COLUMN dw.dim_card.card_key IS 'Khóa thay thế | ETL | identity; -1 = không xác định';
COMMENT ON COLUMN dw.dim_card.card_id IS 'Mã thẻ (khóa nghiệp vụ bền) | S2 card.card_id | inferred: INF- + 6 ký tự đầu card_token';
COMMENT ON COLUMN dw.dim_card.card_token IS 'Token số thẻ SHA-256 | S1 cc_num / S2 pan_token | R3: sha256(TOKEN_SALT || PAN)';
COMMENT ON COLUMN dw.dim_card.pan_masked IS 'Số thẻ che, chỉ giữ 4 số cuối | S1 cc_num, S2 pan_masked | R3; không lưu số thẻ đầy đủ';
COMMENT ON COLUMN dw.dim_card.brand IS 'Thương hiệu thẻ | Suy từ PAN trong S1 | R3 theo tiền tố + độ dài: 34/37 (15 số) Amex; 30/36/38 (14) Diners Club; 35 (16), 2131/1800 (15) JCB; 4 (13/16/19) Visa; 51–55, 2221–2720 (16) Mastercard; 6011/644–649/65 (16) Discover; 0604/5018/5020/5038/56–58/6304/6390/6759/6761–6763 (12–19), 604 (11, mất số 0 đầu) Maestro; còn lại Other';
COMMENT ON COLUMN dw.dim_card.card_tier IS 'Hạng thẻ | S2 credit_limit_history.card_tier | SCD2; Unknown nếu inferred';
COMMENT ON COLUMN dw.dim_card.credit_limit IS 'Hạn mức tín dụng (USD) | S2 credit_limit_history.credit_limit | SCD2';
COMMENT ON COLUMN dw.dim_card.prior_credit_limit IS 'Hạn mức của phiên bản trước | ETL | SCD3';
COMMENT ON COLUMN dw.dim_card.issue_date IS 'Ngày phát hành | S2 card.issue_date | SCD1';
COMMENT ON COLUMN dw.dim_card.card_status IS 'Trạng thái thẻ ACTIVE/BLOCKED | S2 card.status (nhật ký card_status_event) | SCD1 – ghi đè mọi phiên bản';
COMMENT ON COLUMN dw.dim_card.customer_id IS 'Mã khách hàng chủ thẻ | S2 card.customer_id | khóa nghiệp vụ';
COMMENT ON COLUMN dw.dim_card.is_inferred IS 'Dòng tạm chờ S2 | ETL | 11.5';
COMMENT ON COLUMN dw.dim_card.was_inferred IS 'Từng là inferred member | ETL | 11.5';
COMMENT ON COLUMN dw.dim_card.valid_from IS 'Bắt đầu hiệu lực | S2 credit_limit_history.valid_from | nửa mở';
COMMENT ON COLUMN dw.dim_card.valid_to IS 'Hết hiệu lực | ETL | 9999-12-31 nếu hiện tại';
COMMENT ON COLUMN dw.dim_card.is_current IS 'Phiên bản hiện tại | ETL | -';
COMMENT ON COLUMN dw.dim_card.version IS 'Số thứ tự phiên bản | ETL | -';
COMMENT ON COLUMN dw.dim_card.source_system IS 'Nguồn tạo dòng | ETL | s2 hoặc s1 (inferred)';
COMMENT ON COLUMN dw.dim_card.batch_id IS 'Batch ghi gần nhất | ETL | -';
COMMENT ON COLUMN dw.dim_card.load_ts IS 'Thời điểm nạp | ETL | -';

-- dim_merchant: điểm bán (SCD1)
CREATE TABLE dw.dim_merchant (
    merchant_key       integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    merchant_code      varchar(120) NOT NULL UNIQUE,
    merchant_name      varchar(120),
    merchant_name_raw  varchar(130),
    first_seen_date    date,
    source_system      varchar(10),
    batch_id           integer,
    load_ts            timestamptz DEFAULT now()
);
COMMENT ON TABLE dw.dim_merchant IS 'Mức hạt: một đơn vị chấp nhận thẻ | Loại: dimension SCD1';
COMMENT ON COLUMN dw.dim_merchant.merchant_key IS 'Khóa thay thế | ETL | identity; -1 = không xác định';
COMMENT ON COLUMN dw.dim_merchant.merchant_code IS 'Mã merchant (khóa nghiệp vụ) | S1 merchant | R2: upper(merchant_name)';
COMMENT ON COLUMN dw.dim_merchant.merchant_name IS 'Tên merchant đã làm sạch | S1 merchant | R2: bỏ tiền tố fraud_, gộp khoảng trắng';
COMMENT ON COLUMN dw.dim_merchant.merchant_name_raw IS 'Tên merchant gốc | S1 merchant | -';
COMMENT ON COLUMN dw.dim_merchant.first_seen_date IS 'Ngày xuất hiện đầu tiên | S1 | -';
COMMENT ON COLUMN dw.dim_merchant.source_system IS 'Nguồn | ETL | s1';
COMMENT ON COLUMN dw.dim_merchant.batch_id IS 'Batch tạo dòng | ETL | -';
COMMENT ON COLUMN dw.dim_merchant.load_ts IS 'Thời điểm nạp | ETL | -';

-- dim_category: 14 ngành hàng, nhóm ngành và kênh (tĩnh)
CREATE TABLE dw.dim_category (
    category_key       smallint PRIMARY KEY,
    category_code      varchar(20) NOT NULL UNIQUE,
    category_group_vi  varchar(40),
    channel            varchar(15),
    channel_vi         varchar(20)
);
COMMENT ON TABLE dw.dim_category IS 'Mức hạt: một ngành hàng | Loại: dimension tĩnh';
COMMENT ON COLUMN dw.dim_category.category_key IS 'Khóa ngành | Sinh | 1–14; -1 = không xác định';
COMMENT ON COLUMN dw.dim_category.category_code IS 'Mã ngành gốc | S1 category | -';
COMMENT ON COLUMN dw.dim_category.category_group_vi IS 'Nhóm ngành tiếng Việt | Ánh xạ cố định | R7';
COMMENT ON COLUMN dw.dim_category.channel IS 'Kênh ONLINE/CARD_PRESENT | Ánh xạ cố định | R7: hậu tố _net = ONLINE';
COMMENT ON COLUMN dw.dim_category.channel_vi IS 'Kênh tiếng Việt | Ánh xạ cố định | R7';

-- Bảng tham chiếu hồ sơ tín dụng hằng tháng (outrigger) – dùng gắn profile_key cho sao kê
CREATE TABLE dw.customer_credit_monthly (
    customer_id    varchar(10) NOT NULL,
    month_key      integer NOT NULL,
    credit_score   smallint NOT NULL,
    annual_income  numeric(12,2) NOT NULL,
    batch_id       integer,
    load_ts        timestamptz DEFAULT now(),
    PRIMARY KEY (customer_id, month_key)
);
COMMENT ON TABLE dw.customer_credit_monthly IS 'Mức hạt: một khách hàng × một tháng | Loại: bảng tham chiếu (outrigger) cho mini-dimension';
COMMENT ON COLUMN dw.customer_credit_monthly.customer_id IS 'Mã khách hàng | S2 customer_credit_profile.customer_id | -';
COMMENT ON COLUMN dw.customer_credit_monthly.month_key IS 'Tháng yyyymm | S2 customer_credit_profile.as_of_month | -';
COMMENT ON COLUMN dw.customer_credit_monthly.credit_score IS 'Điểm tín dụng | S2 customer_credit_profile.credit_score | 300–850';
COMMENT ON COLUMN dw.customer_credit_monthly.annual_income IS 'Thu nhập năm (USD) | S2 customer_credit_profile.annual_income | -';
COMMENT ON COLUMN dw.customer_credit_monthly.batch_id IS 'Batch nạp | ETL | -';
COMMENT ON COLUMN dw.customer_credit_monthly.load_ts IS 'Thời điểm nạp | ETL | -';

-- dim_model: phiên bản mô hình chấm điểm (SCD2 theo phiên bản)
CREATE TABLE dw.dim_model (
    model_key           smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    model_name          varchar(30) NOT NULL,
    model_version       varchar(10) NOT NULL,
    algorithm           varchar(50),
    train_window_start  date,
    train_window_end    date,
    label_cutoff        date,
    threshold           numeric(6,5),
    feature_list        text[],
    train_metrics       jsonb,
    artifact_path       text,
    valid_from          timestamp NOT NULL,
    valid_to            timestamp NOT NULL DEFAULT '9999-12-31',
    score_until         timestamp,
    is_current          boolean NOT NULL,
    version             smallint NOT NULL,
    load_ts             timestamptz DEFAULT now(),
    UNIQUE (model_name, model_version)
);
COMMENT ON TABLE dw.dim_model IS 'Mức hạt: một phiên bản mô hình/bộ quy tắc | Loại: dimension SCD2 theo phiên bản';
COMMENT ON COLUMN dw.dim_model.model_key IS 'Khóa mô hình | ETL | identity';
COMMENT ON COLUMN dw.dim_model.model_name IS 'Tên mô hình | ml.train | fraud_gbm / rule_baseline';
COMMENT ON COLUMN dw.dim_model.model_version IS 'Phiên bản | ml.train | v1, v2, r1';
COMMENT ON COLUMN dw.dim_model.algorithm IS 'Thuật toán | ml.train | HistGradientBoostingClassifier / RuleSet';
COMMENT ON COLUMN dw.dim_model.train_window_start IS 'Đầu cửa sổ huấn luyện | ml.train | NULL với rule';
COMMENT ON COLUMN dw.dim_model.train_window_end IS 'Cuối cửa sổ huấn luyện (không gồm) | ml.train | bỏ 30 ngày cuối trước cutoff';
COMMENT ON COLUMN dw.dim_model.label_cutoff IS 'Mốc nhãn | ml.train | nhãn chỉ tính nếu resolved_date < cutoff';
COMMENT ON COLUMN dw.dim_model.threshold IS 'Ngưỡng cảnh báo | ml.train | quantile 0,99 điểm huấn luyện; 0,5 với rule';
COMMENT ON COLUMN dw.dim_model.feature_list IS 'Danh sách feature | ml.train | -';
COMMENT ON COLUMN dw.dim_model.train_metrics IS 'Chỉ số trên tập huấn luyện | ml.train | auc, precision_at_thr, recall_at_thr, alert_rate, n_train, n_pos; rule_baseline thêm scored_alert_rate, scored_n';
COMMENT ON COLUMN dw.dim_model.artifact_path IS 'Đường dẫn file mô hình | ml.train | models/*.joblib';
COMMENT ON COLUMN dw.dim_model.valid_from IS 'Bắt đầu dùng để chấm điểm | ml.train | -';
COMMENT ON COLUMN dw.dim_model.valid_to IS 'Ngừng dùng | ml.train | 9999-12-31 nếu hiện tại';
COMMENT ON COLUMN dw.dim_model.score_until IS 'Ngừng chấm điểm (không gồm) | ml.train | NULL = bằng valid_to; lớn hơn valid_to = chạy song song (shadow) sau khi bị thay';
COMMENT ON COLUMN dw.dim_model.is_current IS 'Phiên bản hiện tại của model_name | ml.train | -';
COMMENT ON COLUMN dw.dim_model.version IS 'Số thứ tự phiên bản | ml.train | -';
COMMENT ON COLUMN dw.dim_model.load_ts IS 'Thời điểm đăng ký | ml.train | -';
