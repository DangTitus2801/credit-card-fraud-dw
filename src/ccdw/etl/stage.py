"""Stage: xóa sạch stg.* rồi nạp dữ liệu nguồn của batch vào bảng tạm (cột kiểu text)."""
from datetime import date

from ccdw.config import S3_FILE
from ccdw.db import copy_df, copy_file
from ccdw.etl import extract
from ccdw.generate.s1_auth import S1_COLUMNS

STG_TABLES = [
    "stg.s1_transactions", "stg.s2_customer", "stg.s2_customer_address_history", "stg.s2_customer_job_history",
    "stg.s2_customer_credit_profile", "stg.s2_card", "stg.s2_credit_limit_history",
    "stg.s4_statements", "stg.s4_payments", "stg.s5_dispute_events", "stg.s3_applications",
]
S4_ST_COLS = ["statement_id", "card_id", "statement_date", "period_start", "period_end", "due_date",
              "opening_balance_cents", "purchases_cents", "payments_cents", "interest_cents", "fees_cents",
              "closing_balance_cents", "min_payment_cents", "credit_limit_cents", "days_past_due", "source_row_no"]
S4_PAY_COLS = ["payment_id", "card_id", "payment_date", "amount_cents", "channel", "source_row_no"]
S3_COLS = ["application_no", "applicant_name", "gender", "date_of_birth", "submitted_date", "decision_date",
           "decision", "issued_date", "activated_date", "requested_limit", "approved_limit", "channel", "card_id",
           "source_row_no"]
S5_COLS = ["event_id", "case_id", "trans_num", "event_type", "event_date", "channel", "disputed_amount",
           "resolution", "chargeback_amount", "source_row_no"]


def truncate_stg(cur) -> None:
    cur.execute("TRUNCATE " + ", ".join(STG_TABLES))


def stage_s1(conn, batch_id: int, d_from: date, d_to: date) -> int:
    n = 0
    with conn.cursor() as cur:
        for p in extract.s1_files(d_from, d_to):
            copy_file(conn, p, "stg.s1_transactions", S1_COLUMNS + ["source_row_no"])
            cur.execute("UPDATE stg.s1_transactions SET source_file = %s, batch_id = %s WHERE source_file IS NULL",
                        (p.name, batch_id))
            n += cur.rowcount
    return n


def stage_s2(conn, batch_id: int, d_from: date, d_to: date) -> int:
    lo, hi = extract.s2_window(d_from, d_to)
    n = 0
    with conn.cursor() as cur:
        for (table, sql) in extract.S2_QUERIES.values():
            cur.execute(f"INSERT INTO {table} {sql}", {"lo": lo, "hi": hi, "batch": batch_id})
            n += cur.rowcount
    return n


def stage_s4(conn, batch_id: int, d_to: date) -> tuple[dict[str, int], str | None]:
    """Nạp file sao kê và thanh toán của tháng (nếu batch chứa ngày cuối tháng).

    Trả ({"statements": số dòng, "payments": số dòng}, tên file sao kê hoặc None).
    """
    counts = {"statements": 0, "payments": 0}
    ym = extract.s4_month(d_to)
    if ym is None:
        return counts, None
    st_name = None
    for kind, table, cols in [("statements", "stg.s4_statements", S4_ST_COLS),
                              ("payments", "stg.s4_payments", S4_PAY_COLS)]:
        got = extract.s4_frame(kind, ym)
        if got is None:
            continue
        df, name = got
        df["batch_id"], df["source_file"] = batch_id, name
        counts[kind] = copy_df(conn, df, table, cols + ["batch_id", "source_file"])
        if kind == "statements":
            st_name = name
    return counts, st_name


def stage_s5(conn, batch_id: int, d_from: date, d_to: date) -> int:
    df = extract.s5_frame(d_from, d_to).copy()
    if df.empty:
        return 0
    df["batch_id"], df["source_file"] = batch_id, "dispute_events.csv"
    return copy_df(conn, df, "stg.s5_dispute_events", S5_COLS + ["batch_id", "source_file"])


def stage_s3(conn, batch_id: int, d_from: date, d_to: date) -> int:
    df = extract.s3_frame(d_from, d_to)
    if df.empty:
        return 0
    df = df.assign(batch_id=batch_id, source_file=S3_FILE.name)
    return copy_df(conn, df, "stg.s3_applications", S3_COLS + ["batch_id", "source_file"])
