"""Luật chất lượng dữ liệu S1 (DQ01, DQ02, DQ03, DQ05, DQ06, DQ10) trên stg.s1_transactions và DQ09 cho S3.

Reject (ghi audit.dq_reject rồi xóa khỏi stg):
- DQ01: trans_num rỗng; trùng trong batch (giữ dòng có (source_file, source_row_no) nhỏ nhất); hoặc đã có trong
  dw.fact_card_transaction từ một dòng nguồn khác (batch trước). Chạy lại đúng batch cũ không bị coi là trùng.
- DQ02: amt không phải số, ≤ 0 sau khi làm tròn 2 chữ số, hoặc ≥ 1.000.000.000 (tránh tràn numeric(14,2)).
- DQ03: trans_date_trans_time không đọc được hoặc ngoài khoảng dữ liệu.
- DQ06: category không thuộc 14 mã của dim_category.
- DQ10: cc_num không phải 11–19 chữ số; unix_time không phải số nguyên; dob không phải ngày yyyy-mm-dd hợp lệ;
  city_pop không phải số nguyên – chặn trước các phép ép kiểu ở bước conform.
Cảnh báo (ghi audit.dq_warning, giữ dòng): DQ02 amt > 50.000; DQ03 unix_time lệch R1; DQ05 tọa độ ngoài miền.
Payload không chứa số thẻ đầy đủ: cc_num được thay bằng pan_masked (chỉ giữ 4 số cuối).
"""
from ccdw.config import DATA_END, DATA_START

NUM = r"'^-?[0-9]+(\.[0-9]+)?$'"
AMT_MAX = 1_000_000_000          # amount_usd là numeric(14,2)

# (mã, mô tả, điều kiện SQL); DQ01 trùng trong batch/đã có trong kho xử lý riêng trong validate_s1
REJECT_RULES = [
    ("DQ01", "trans_num rỗng",
     "coalesce(trim(trans_num), '') = ''"),
    ("DQ02", "amt không phải số, ≤ 0 sau khi làm tròn 2 chữ số hoặc ≥ 1.000.000.000",
     f"(CASE WHEN amt ~ {NUM} THEN round(amt::numeric, 2) <= 0 OR amt::numeric >= {AMT_MAX} ELSE true END)"),
    ("DQ03", "trans_date_trans_time không đọc được hoặc ngoài khoảng dữ liệu",
     f"(stg.try_ts(trans_date_trans_time) IS NULL OR stg.try_ts(trans_date_trans_time) < '{DATA_START}' "
     f"OR stg.try_ts(trans_date_trans_time) >= date '{DATA_END}' + 1)"),
    ("DQ06", "category không thuộc 14 mã của dim_category",
     "category IS NULL OR category NOT IN (SELECT category_code FROM dw.dim_category WHERE category_key > 0)"),
    ("DQ10", "cc_num/unix_time/dob/city_pop rỗng hoặc sai định dạng",
     "(coalesce(cc_num, '') !~ '^[0-9]{11,19}$' OR coalesce(unix_time, '') !~ '^[0-9]{1,12}$' "
     "OR stg.try_ts(coalesce(dob, '') || ' 00:00:00') IS NULL OR coalesce(city_pop, '') !~ '^[0-9]{1,9}$')"),
]

# trans_num đã nạp vào kho từ một dòng nguồn khác (chạy lại đúng batch cũ thì source_row_id trùng → không tính)
IN_DW = ("EXISTS (SELECT 1 FROM dw.fact_card_transaction f WHERE f.trans_num = s.trans_num "
         "AND f.source_row_id IS DISTINCT FROM s.source_file || ':' || s.source_row_no)")
DQ01_DESC = ("CASE WHEN coalesce(trim(s.trans_num), '') = '' THEN 'trans_num rỗng' "
             f"WHEN {IN_DW} THEN 'trans_num đã có trong kho (nạp ở batch trước)' "
             "ELSE 'trans_num trùng trong batch' END")

# Luật cảnh báo: ghi audit.dq_warning, không loại dòng
WARN_RULES = [
    ("DQ02", "amt > 50.000 USD", f"CASE WHEN s.amt ~ {NUM} THEN s.amt::numeric > 50000 ELSE false END"),
    ("DQ03", "R1: unix_time + 7 năm lệch trans_date_trans_time",
     "(to_timestamp(s.unix_time::bigint) AT TIME ZONE 'UTC') + interval '7 years' "
     "<> s.trans_date_trans_time::timestamp"),
    ("DQ05", "tọa độ chủ thẻ/merchant ngoài miền hợp lệ → distance_km = NULL",
     f"NOT CASE WHEN s.lat ~ {NUM} AND s.long ~ {NUM} AND s.merch_lat ~ {NUM} AND s.merch_long ~ {NUM} "
     "THEN s.lat::numeric BETWEEN -90 AND 90 AND s.merch_lat::numeric BETWEEN -90 AND 90 "
     "AND s.long::numeric BETWEEN -180 AND 180 AND s.merch_long::numeric BETWEEN -180 AND 180 "
     "ELSE false END"),
]

PAYLOAD = ("(to_jsonb(s) - 'cc_num' - 'batch_id' - 'source_file' - 'dq_code') || jsonb_build_object('pan_masked', "
           "CASE WHEN length(s.cc_num) > 4 THEN repeat('*', length(s.cc_num) - 4) || right(s.cc_num, 4) "
           "ELSE '***' END)")


def validate_s1(cur, batch_id: int) -> tuple[int, int]:
    """Chạy các luật reject rồi cảnh báo của S1; trả (số dòng reject, số cảnh báo)."""
    cur.execute("UPDATE stg.s1_transactions SET dq_code = NULL")
    # DQ01 – rỗng
    cur.execute(f"UPDATE stg.s1_transactions SET dq_code = 'DQ01' WHERE {REJECT_RULES[0][2]}")
    # DQ01 – trùng trong batch: giữ dòng có (source_file, source_row_no) nhỏ nhất
    cur.execute("""
        UPDATE stg.s1_transactions s SET dq_code = 'DQ01'
        FROM (SELECT source_file, source_row_no,
                     row_number() OVER (PARTITION BY trans_num ORDER BY source_file, source_row_no) AS rn
              FROM stg.s1_transactions WHERE dq_code IS NULL) d
        WHERE d.rn > 1 AND s.source_file = d.source_file AND s.source_row_no = d.source_row_no""")
    # DQ01 – đã có trong kho từ batch trước
    cur.execute(f"UPDATE stg.s1_transactions s SET dq_code = 'DQ01' WHERE s.dq_code IS NULL AND {IN_DW}")
    for code, _, cond in REJECT_RULES[1:]:
        cur.execute(f"UPDATE stg.s1_transactions SET dq_code = '{code}' WHERE dq_code IS NULL AND ({cond})")

    descs = {c: d for c, d, _ in REJECT_RULES[1:]}
    cur.execute(f"""
        INSERT INTO audit.dq_reject (batch_id, source_system, source_file, source_row_no, rule_code, rule_desc, payload)
        SELECT %s, 's1', s.source_file, s.source_row_no, s.dq_code,
               CASE s.dq_code WHEN 'DQ01' THEN {DQ01_DESC}
                    {' '.join(f"WHEN '{c}' THEN '{d}'" for c, d in descs.items())} END,
               {PAYLOAD}
        FROM stg.s1_transactions s WHERE s.dq_code IS NOT NULL
        ON CONFLICT DO NOTHING""", (batch_id,))
    cur.execute("SELECT count(*) FROM stg.s1_transactions WHERE dq_code IS NOT NULL")
    n_reject = cur.fetchone()[0]
    cur.execute("DELETE FROM stg.s1_transactions WHERE dq_code IS NOT NULL")

    n_warn = 0
    for code, desc, cond in WARN_RULES:
        cur.execute(f"""
            INSERT INTO audit.dq_warning (batch_id, source_system, source_file, source_row_no, rule_code, rule_desc,
                                          payload)
            SELECT %s, 's1', s.source_file, s.source_row_no, %s, %s, {PAYLOAD}
            FROM stg.s1_transactions s WHERE {cond}
            ON CONFLICT DO NOTHING""", (batch_id, code, desc))
        n_warn += cur.rowcount
    return n_reject, n_warn


DMY_FIELDS = ["submitted_date", "decision_date", "issued_date", "activated_date", "date_of_birth"]
DQ09_COND = " OR ".join(
    ["coalesce(trim(application_no), '') = ''", "stg.try_date_dmy(submitted_date) IS NULL",
     "coalesce(decision, '') NOT IN ('', 'APPROVED', 'REJECTED')",
     f"coalesce(requested_limit, '') !~ {NUM}", f"(coalesce(approved_limit, '') <> '' AND approved_limit !~ {NUM})"]
    + [f"(coalesce({c}, '') <> '' AND stg.try_date_dmy({c}) IS NULL)" for c in DMY_FIELDS[1:]])


def validate_s3(cur, batch_id: int) -> int:
    """DQ09: hồ sơ S3 thiếu mã, ngày sai định dạng dd/mm/yyyy, quyết định hoặc số tiền không hợp lệ → reject."""
    cur.execute(f"UPDATE stg.s3_applications SET dq_code = 'DQ09' WHERE {DQ09_COND}")
    cur.execute("""
        INSERT INTO audit.dq_reject (batch_id, source_system, source_file, source_row_no, rule_code, rule_desc, payload)
        SELECT %s, 's3', s.source_file, s.source_row_no, 'DQ09',
               'hồ sơ S3: thiếu mã, ngày sai định dạng dd/mm/yyyy, quyết định hoặc số tiền không hợp lệ',
               to_jsonb(s) - 'batch_id' - 'source_file' - 'dq_code'
        FROM stg.s3_applications s WHERE s.dq_code IS NOT NULL
        ON CONFLICT DO NOTHING""", (batch_id,))
    cur.execute("DELETE FROM stg.s3_applications WHERE dq_code IS NOT NULL")
    return cur.rowcount
