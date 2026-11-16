-- S2: CSDL OLTP mô phỏng của hệ thống core quản lý thẻ (khách hàng, thẻ, hạn mức, lịch sử thay đổi)
CREATE TABLE src_core.customer (
    customer_id     varchar(10) PRIMARY KEY,
    full_name       varchar(100) NOT NULL,
    gender          varchar(5)   NOT NULL,
    date_of_birth   date         NOT NULL,
    job             varchar(100),
    annual_income   numeric(12,2) NOT NULL,
    created_at      timestamp    NOT NULL,
    updated_at      timestamp    NOT NULL
);

CREATE TABLE src_core.customer_address_history (
    address_id   integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    customer_id  varchar(10) NOT NULL REFERENCES src_core.customer,
    street       varchar(100) NOT NULL,
    city         varchar(60)  NOT NULL,
    state        varchar(2)   NOT NULL,
    zip          varchar(10)  NOT NULL,
    lat          numeric(9,6),
    long         numeric(9,6),
    city_pop     integer,
    valid_from   timestamp NOT NULL,
    valid_to     timestamp,
    updated_at   timestamp NOT NULL
);

CREATE TABLE src_core.customer_job_history (
    job_hist_id  integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    customer_id  varchar(10) NOT NULL REFERENCES src_core.customer,
    job          varchar(100) NOT NULL,
    valid_from   timestamp NOT NULL,
    valid_to     timestamp,
    updated_at   timestamp NOT NULL
);

CREATE TABLE src_core.customer_credit_profile (
    customer_id    varchar(10) NOT NULL REFERENCES src_core.customer,
    as_of_month    date NOT NULL,
    credit_score   smallint NOT NULL,
    annual_income  numeric(12,2) NOT NULL,
    updated_at     timestamp NOT NULL,
    PRIMARY KEY (customer_id, as_of_month)
);

CREATE TABLE src_core.card (
    card_id       varchar(10) PRIMARY KEY,
    customer_id   varchar(10) NOT NULL UNIQUE REFERENCES src_core.customer,
    pan_token     char(64)    NOT NULL UNIQUE,
    pan_masked    varchar(19) NOT NULL,
    card_tier     varchar(10) NOT NULL,
    credit_limit  numeric(12,2) NOT NULL,
    issue_date    date        NOT NULL,
    status        varchar(10) NOT NULL,
    created_at    timestamp   NOT NULL,
    updated_at    timestamp   NOT NULL
);

-- Nhật ký đổi trạng thái thẻ của OLTP (nguồn CDC cho SCD1 card_status)
CREATE TABLE src_core.card_status_event (
    event_id    integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    card_id     varchar(10) NOT NULL REFERENCES src_core.card,
    status      varchar(10) NOT NULL,
    changed_at  timestamp   NOT NULL
);

CREATE TABLE src_core.credit_limit_history (
    limit_id       integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    card_id        varchar(10) NOT NULL REFERENCES src_core.card,
    credit_limit   numeric(12,2) NOT NULL,
    card_tier      varchar(10) NOT NULL,
    change_reason  varchar(20) NOT NULL,
    valid_from     timestamp NOT NULL,
    valid_to       timestamp,
    updated_at     timestamp NOT NULL
);

CREATE INDEX ON src_core.customer (created_at);
CREATE INDEX ON src_core.customer_address_history (updated_at);
CREATE INDEX ON src_core.customer_job_history (updated_at);
CREATE INDEX ON src_core.customer_credit_profile (updated_at);
CREATE INDEX ON src_core.card (created_at);
CREATE INDEX ON src_core.card_status_event (changed_at);
CREATE INDEX ON src_core.credit_limit_history (updated_at);
