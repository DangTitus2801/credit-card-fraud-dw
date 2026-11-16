"""Nạp fact: fact_card_transaction → fact_statement_monthly → fact_payment → fact_fraud_case.

Fact giao dịch và sao kê chỉ INSERT … ON CONFLICT DO NOTHING nên chạy lại batch không nhân đôi dữ liệu.
fact_fraud_case là accumulating snapshot: INSERT khi OPENED, UPDATE khi RESOLVED, mọi UPDATE ghi audit.case_update_log.
"""
import json
from datetime import date, datetime

from ccdw.db import fetch_dicts

DQ08_MAX_RETRY = 7


def load_transactions(cur, batch_id: int, batch_start: datetime) -> dict:
    # tra khóa dimension theo phiên bản có hiệu lực tại thời điểm giao dịch, không dùng is_current
    cur.execute("""
        CREATE TEMP TABLE tmp_fact ON COMMIT DROP AS
        SELECT t.trans_num, t.txn_ts,
               to_char(t.txn_ts, 'YYYYMMDD')::int AS date_key,
               extract(hour FROM t.txn_ts)::smallint AS time_key,
               coalesce(cu.customer_key, -1) AS customer_key,
               coalesce(c.card_key, -1) AS card_key, c.card_id,
               m.merchant_key, t.category_key, t.amount_usd, t.distance_km,
               date_part('year', age(t.txn_ts::date, cu.date_of_birth))::smallint AS customer_age,
               t.is_online, t.source_row_id
        FROM tmp_s1 t
        LEFT JOIN dw.dim_card c ON c.card_token = t.card_token
                               AND t.txn_ts >= c.valid_from AND t.txn_ts < c.valid_to
        LEFT JOIN dw.dim_customer cu ON cu.customer_id = c.customer_id
                                    AND t.txn_ts >= cu.valid_from AND t.txn_ts < cu.valid_to
        JOIN dw.dim_merchant m ON m.merchant_code = t.merchant_code""")
    # giao dịch trước đó của cùng card_id đã có trong kho trước batch
    cur.execute("""
        CREATE TEMP TABLE tmp_prev ON COMMIT DROP AS
        SELECT k.card_id, max(p.prev_ts) AS prev_ts
        FROM (SELECT card_id, card_key FROM dw.dim_card
              WHERE card_id IN (SELECT DISTINCT card_id FROM tmp_fact)) k
        CROSS JOIN LATERAL (SELECT max(f.txn_ts) AS prev_ts FROM dw.fact_card_transaction f
                            WHERE f.card_key = k.card_key AND f.txn_ts < %s) p
        GROUP BY k.card_id""", (batch_start,))
    cur.execute("SELECT count(*) FROM tmp_fact")
    n_in = cur.fetchone()[0]
    cur.execute("""SELECT count(*) FROM tmp_fact t
                   WHERE EXISTS (SELECT 1 FROM dw.fact_card_transaction f
                                 WHERE f.trans_num = t.trans_num AND f.txn_ts = t.txn_ts)""")
    n_existing = cur.fetchone()[0]
    cur.execute("""
        INSERT INTO dw.fact_card_transaction (trans_num, txn_ts, date_key, time_key, customer_key, card_key,
            merchant_key, category_key, amount_usd, distance_km, customer_age, secs_since_prev_txn, is_online,
            source_system, source_row_id, batch_id)
        SELECT f.trans_num, f.txn_ts, f.date_key, f.time_key, f.customer_key, f.card_key, f.merchant_key,
               f.category_key, f.amount_usd, f.distance_km, f.customer_age,
               extract(epoch FROM f.txn_ts - coalesce(
                   max(f.txn_ts) OVER (PARTITION BY f.card_id ORDER BY f.txn_ts
                                       RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW EXCLUDE GROUP),
                   p.prev_ts))::int,
               f.is_online, 's1', f.source_row_id, %s
        FROM tmp_fact f
        LEFT JOIN tmp_prev p ON p.card_id = f.card_id
        ORDER BY f.txn_ts
        ON CONFLICT (trans_num, txn_ts) DO NOTHING""", (batch_id,))
    n_new = cur.rowcount
    return {"in": n_in, "inserted": n_new, "existing": n_existing}


def load_credit_monthly(cur, batch_id: int) -> int:
    cur.execute("""
        INSERT INTO dw.customer_credit_monthly (customer_id, month_key, credit_score, annual_income, batch_id)
        SELECT customer_id, to_char(as_of_month, 'YYYYMM')::int, credit_score, annual_income, %s
        FROM stg.s2_customer_credit_profile
        ON CONFLICT (customer_id, month_key) DO NOTHING""", (batch_id,))
    return cur.rowcount


AGE_BAND = """CASE WHEN {a} <= 25 THEN '18-25' WHEN {a} <= 35 THEN '26-35' WHEN {a} <= 50 THEN '36-50'
                   WHEN {a} <= 65 THEN '51-65' ELSE '65+' END"""
INCOME_BAND = """CASE WHEN {i} < 30000 THEN '<30K' WHEN {i} < 50000 THEN '30-50K' WHEN {i} < 80000 THEN '50-80K'
                      WHEN {i} < 120000 THEN '80-120K' ELSE '>120K' END"""
SCORE_BAND = """CASE WHEN {s} >= 750 THEN 'A' WHEN {s} >= 700 THEN 'B' WHEN {s} >= 650 THEN 'C'
                     WHEN {s} >= 600 THEN 'D' ELSE 'E' END"""


def load_statements(cur, batch_id: int) -> dict:
    cur.execute("""
        CREATE TEMP TABLE tmp_st ON COMMIT DROP AS
        SELECT s.statement_id, s.card_id, s.statement_date::date AS statement_date, s.due_date::date AS due_date,
               s.statement_date::date + time '23:59:59' AS st_ts,
               s.opening_balance_cents::bigint / 100.0 AS opening_balance,
               s.purchases_cents::bigint / 100.0 AS purchase_amount,
               s.payments_cents::bigint / 100.0 AS payment_amount,
               s.interest_cents::bigint / 100.0 AS interest_amount,
               s.fees_cents::bigint / 100.0 AS fee_amount,
               s.closing_balance_cents::bigint / 100.0 AS closing_balance,
               s.min_payment_cents::bigint / 100.0 AS min_payment_due,
               s.credit_limit_cents::bigint / 100.0 AS credit_limit,
               s.days_past_due::smallint AS days_past_due,
               s.source_file || ':' || s.source_row_no AS source_row_id
        FROM stg.s4_statements s""")
    cur.execute("""SELECT count(*) FROM tmp_st s
                   WHERE EXISTS (SELECT 1 FROM dw.fact_statement_monthly f WHERE f.statement_id = s.statement_id)""")
    n_existing = cur.fetchone()[0]
    cur.execute(f"""
        INSERT INTO dw.fact_statement_monthly (statement_id, statement_date_key, due_date_key, card_key, customer_key,
            profile_key, opening_balance, purchase_amount, payment_amount, interest_amount, fee_amount,
            closing_balance, credit_limit, available_credit, utilization_ratio, min_payment_due, days_past_due,
            dpd_bucket, source_system, source_row_id, batch_id)
        SELECT s.statement_id, to_char(s.statement_date, 'YYYYMMDD')::int, to_char(s.due_date, 'YYYYMMDD')::int,
               coalesce(c.card_key, -1), coalesce(cu.customer_key, -1), coalesce(p.profile_key, -1),
               s.opening_balance, s.purchase_amount, s.payment_amount, s.interest_amount, s.fee_amount,
               s.closing_balance, s.credit_limit, s.credit_limit - s.closing_balance,
               round(s.closing_balance / nullif(s.credit_limit, 0), 4), s.min_payment_due, s.days_past_due,
               CASE WHEN s.days_past_due = 0 THEN '0' WHEN s.days_past_due < 30 THEN '1-29'
                    WHEN s.days_past_due < 60 THEN '30-59' WHEN s.days_past_due < 90 THEN '60-89' ELSE '90+' END,
               's4', s.source_row_id, %s
        FROM tmp_st s
        LEFT JOIN dw.dim_card c ON c.card_id = s.card_id AND s.st_ts >= c.valid_from AND s.st_ts < c.valid_to
        LEFT JOIN dw.dim_customer cu ON cu.customer_id = c.customer_id
                                    AND s.st_ts >= cu.valid_from AND s.st_ts < cu.valid_to
        LEFT JOIN dw.customer_credit_monthly cm ON cm.customer_id = c.customer_id
                                               AND cm.month_key = to_char(s.statement_date, 'YYYYMM')::int
        -- thiếu hồ sơ tín dụng tháng hoặc ngày sinh → profile_key = -1 (không rơi vào nhánh ELSE của các band)
        LEFT JOIN dw.dim_customer_profile p
               ON cm.customer_id IS NOT NULL AND cu.date_of_birth IS NOT NULL
              AND p.age_band = {AGE_BAND.format(a="date_part('year', age(s.statement_date, cu.date_of_birth))")}
              AND p.income_band = {INCOME_BAND.format(i='cm.annual_income')}
              AND p.credit_score_band = {SCORE_BAND.format(s='cm.credit_score')}
        ON CONFLICT (statement_id) DO NOTHING""", (batch_id,))
    n = cur.rowcount
    cur.execute("SELECT count(*) FROM tmp_st")
    return {"in": cur.fetchone()[0], "inserted": n, "existing": n_existing}


def load_payments(cur, batch_id: int) -> dict:
    """Thanh toán S4 → fact_payment; gắn sao kê gần nhất trước ngày trả của cùng card_id (sao kê kỳ trước)."""
    cur.execute("""SELECT count(*) FROM stg.s4_payments s
                   WHERE EXISTS (SELECT 1 FROM dw.fact_payment f WHERE f.payment_id = s.payment_id)""")
    n_existing = cur.fetchone()[0]
    cur.execute("""
        INSERT INTO dw.fact_payment (payment_id, payment_date_key, card_key, customer_key, paid_statement_id,
            amount_usd, channel, days_before_due, is_min_met, is_full_payment, source_system, source_row_id,
            batch_id)
        SELECT p.payment_id, to_char(p.pay_date, 'YYYYMMDD')::int, coalesce(c.card_key, -1),
               coalesce(cu.customer_key, -1), st.statement_id, p.amount_usd, p.channel,
               dd.full_date - p.pay_date, p.amount_usd >= st.min_payment_due, p.amount_usd >= st.closing_balance,
               's4', p.source_file || ':' || p.source_row_no, %s
        FROM (SELECT payment_id, card_id, payment_date::date AS pay_date, payment_date::date + time '23:59:59' AS ts,
                     to_char(payment_date::date, 'YYYYMMDD')::int AS pay_key,
                     amount_cents::bigint / 100.0 AS amount_usd, nullif(channel, '') AS channel,
                     source_file, source_row_no
              FROM stg.s4_payments) p
        LEFT JOIN dw.dim_card c ON c.card_id = p.card_id AND p.ts >= c.valid_from AND p.ts < c.valid_to
        LEFT JOIN dw.dim_customer cu ON cu.customer_id = c.customer_id
                                    AND p.ts >= cu.valid_from AND p.ts < cu.valid_to
        -- date_key yyyymmdd tăng theo ngày → so sánh/sắp xếp thẳng trên statement_date_key, dùng được
        -- index (card_key, statement_date_key) thay vì nối dim_date rồi sắp theo full_date
        LEFT JOIN LATERAL (
            SELECT s.statement_id, s.due_date_key, s.min_payment_due, s.closing_balance
            FROM dw.fact_statement_monthly s
            JOIN dw.dim_card sc ON sc.card_key = s.card_key
            WHERE sc.card_id = p.card_id AND s.statement_date_key < p.pay_key
            ORDER BY s.statement_date_key DESC LIMIT 1) st ON true
        LEFT JOIN dw.dim_date dd ON dd.date_key = st.due_date_key
        ON CONFLICT (payment_id) DO NOTHING""", (batch_id,))
    n = cur.rowcount
    cur.execute("SELECT count(*) FROM stg.s4_payments")
    return {"in": cur.fetchone()[0], "inserted": n, "existing": n_existing}


def dq07_reconcile(cur, batch_id: int) -> int:
    """DQ07: purchases của S4 ≠ tổng giao dịch thẻ-tháng trong kho (sai số > 0,01) → cảnh báo."""
    cur.execute("""
        WITH k AS (
            SELECT s.statement_id, s.card_id, s.statement_date, s.purchase_amount, s.source_row_id,
                   date_trunc('month', s.statement_date)::timestamp AS m_from,
                   (date_trunc('month', s.statement_date) + interval '1 month')::timestamp AS m_to
            FROM tmp_st s
        ), dw_sum AS (
            SELECT k.statement_id, coalesce(sum(f.amount_usd), 0) AS dw_amount
            FROM k
            LEFT JOIN dw.dim_card c ON c.card_id = k.card_id
            LEFT JOIN dw.fact_card_transaction f ON f.card_key = c.card_key
                                                AND f.txn_ts >= k.m_from AND f.txn_ts < k.m_to
            GROUP BY k.statement_id
        )
        INSERT INTO audit.dq_warning (batch_id, source_system, source_file, source_row_no, rule_code, rule_desc,
                                      payload)
        SELECT %s, 's4', split_part(k.source_row_id, ':', 1), split_part(k.source_row_id, ':', 2)::int, 'DQ07',
               'purchases S4 lệch tổng giao dịch trong kho',
               jsonb_build_object('statement_id', k.statement_id, 'card_id', k.card_id,
                                  'month_key', to_char(k.statement_date, 'YYYYMM')::int,
                                  's4_purchases', k.purchase_amount, 'dw_amount', d.dw_amount,
                                  'diff', k.purchase_amount - d.dw_amount)
        FROM k JOIN dw_sum d USING (statement_id)
        WHERE abs(k.purchase_amount - d.dw_amount) > 0.01
        ON CONFLICT DO NOTHING""", (batch_id,))
    return cur.rowcount


# ---------------- fact_fraud_case ----------------

def _txn_of(cur, trans_num: str):
    cur.execute("""SELECT trans_num, txn_ts, date_key, time_key, card_key, customer_key, merchant_key, category_key
                   FROM dw.fact_card_transaction WHERE trans_num = %s ORDER BY txn_ts LIMIT 1""", (trans_num,))
    return cur.fetchone()


def _open_case(cur, ev: dict, batch_id: int) -> bool:
    tx = _txn_of(cur, ev["trans_num"])
    if tx is None:
        return False
    _, txn_ts, date_key, time_key, card_key, customer_key, merchant_key, category_key = tx
    rep = date.fromisoformat(ev["event_date"])
    cur.execute("""
        INSERT INTO dw.fact_fraud_case (case_id, trans_num, txn_date_key, txn_time_key, reported_date_key,
            resolved_date_key, card_key, customer_key, merchant_key, category_key, disputed_amount, case_status,
            report_lag_days, channel, created_batch_id, updated_batch_id, updated_at)
        VALUES (%s, %s, %s, %s, %s, -1, %s, %s, %s, %s, %s, 'OPEN', %s, %s, %s, %s, now())
        ON CONFLICT (case_id) DO NOTHING""",
                (ev["case_id"], ev["trans_num"], date_key, time_key, int(rep.strftime("%Y%m%d")), card_key,
                 customer_key, merchant_key, category_key, ev["disputed_amount"] or None,
                 (rep - txn_ts.date()).days, ev["channel"] or None, batch_id, batch_id))
    return True


def _resolve_case(cur, ev: dict, batch_id: int) -> bool:
    cur.execute("""SELECT case_status, resolved_date_key, chargeback_amount, is_confirmed, reported_date_key
                   FROM dw.fact_fraud_case WHERE case_id = %s""", (ev["case_id"],))
    row = cur.fetchone()
    if row is None:
        return False
    status, old_res, old_cb, old_conf, rep_key = row
    if status != "OPEN":
        return True                                   # đã kết luận (chạy lại batch) – không đổi gì
    res = date.fromisoformat(ev["event_date"])
    rep = datetime.strptime(str(rep_key), "%Y%m%d").date()
    confirmed = ev["resolution"] == "CONFIRMED_FRAUD"
    new = {"case_status": "CONFIRMED" if confirmed else "REJECTED",
           "resolved_date_key": int(res.strftime("%Y%m%d")),
           "chargeback_amount": ev["chargeback_amount"] or "0",
           "is_confirmed": confirmed, "resolve_lag_days": (res - rep).days}
    cur.execute("""
        UPDATE dw.fact_fraud_case
        SET case_status = %(case_status)s, resolved_date_key = %(resolved_date_key)s,
            chargeback_amount = %(chargeback_amount)s, is_confirmed = %(is_confirmed)s,
            resolve_lag_days = %(resolve_lag_days)s, updated_batch_id = %(batch)s, updated_at = now()
        WHERE case_id = %(case_id)s""", {**new, "batch": batch_id, "case_id": ev["case_id"]})
    old = {"case_status": status, "resolved_date_key": old_res,
           "chargeback_amount": None if old_cb is None else str(old_cb), "is_confirmed": old_conf,
           "resolve_lag_days": None}
    cur.execute("""
        INSERT INTO audit.case_update_log (batch_id, case_id, changed_columns, old_values, new_values)
        VALUES (%s, %s, %s, %s, %s)""",
                (batch_id, ev["case_id"], list(new.keys()), json.dumps(old), json.dumps(new, default=str)))
    return True


def _apply(cur, ev: dict, batch_id: int) -> bool:
    return _open_case(cur, ev, batch_id) if ev["event_type"] == "OPENED" else _resolve_case(cur, ev, batch_id)


def load_fraud_cases(conn, cur, batch_id: int) -> dict:
    stats = {"opened": 0, "resolved": 0, "pending_new": 0, "pending_resolved": 0, "pending_rejected": 0}
    # 1) thử lại các sự kiện DQ08 đang chờ (OPENED trước RESOLVED)
    pend = fetch_dicts(conn, """
        SELECT reject_id, payload, retry_count FROM audit.dq_reject
        WHERE rule_code = 'DQ08' AND status = 'PENDING'
        ORDER BY (payload->>'event_type') = 'RESOLVED', payload->>'event_date', reject_id""")
    for p in pend:
        if _apply(cur, p["payload"], batch_id):
            cur.execute("UPDATE audit.dq_reject SET status = 'RESOLVED' WHERE reject_id = %s", (p["reject_id"],))
            stats["pending_resolved"] += 1
        else:
            rc = p["retry_count"] + 1
            st = "REJECTED" if rc > DQ08_MAX_RETRY else "PENDING"
            cur.execute("UPDATE audit.dq_reject SET retry_count = %s, status = %s WHERE reject_id = %s",
                        (rc, st, p["reject_id"]))
            stats["pending_rejected"] += st == "REJECTED"
    # 2) sự kiện của batch
    events = fetch_dicts(conn, """
        SELECT event_id, case_id, trans_num, event_type, event_date, channel, disputed_amount, resolution,
               chargeback_amount, source_file, source_row_no
        FROM stg.s5_dispute_events
        ORDER BY event_date, (event_type = 'RESOLVED'), case_id""")
    for ev in events:
        if _apply(cur, ev, batch_id):
            stats["opened" if ev["event_type"] == "OPENED" else "resolved"] += 1
        else:
            payload = {k: v for k, v in ev.items() if k not in ("source_file", "source_row_no")}
            cur.execute("""
                INSERT INTO audit.dq_reject (batch_id, source_system, source_file, source_row_no, rule_code,
                                             rule_desc, payload, status)
                VALUES (%s, 's5', %s, %s, 'DQ08', 'trans_num/case chưa có trong kho – chờ thử lại', %s, 'PENDING')
                ON CONFLICT DO NOTHING""",
                        (batch_id, ev["source_file"], ev["source_row_no"], json.dumps(payload)))
            stats["pending_new"] += cur.rowcount
    # đối soát từ CSDL: mỗi sự kiện stg hoặc đã phản ánh trên fact_fraud_case, hoặc nằm trong dq_reject DQ08
    cur.execute("""
        SELECT count(*) FILTER (WHERE applied), count(*) FILTER (WHERE NOT applied AND deferred)
        FROM (SELECT EXISTS (SELECT 1 FROM dw.fact_fraud_case f
                             WHERE f.case_id = e.case_id AND (e.event_type = 'OPENED' OR f.case_status <> 'OPEN'))
                         AS applied,
                     EXISTS (SELECT 1 FROM audit.dq_reject r
                             WHERE r.source_system = 's5' AND r.rule_code = 'DQ08'
                               AND r.source_file = e.source_file AND r.source_row_no = e.source_row_no) AS deferred
              FROM stg.s5_dispute_events e) x""")
    stats["applied_db"], stats["deferred_db"] = cur.fetchone()
    return stats
