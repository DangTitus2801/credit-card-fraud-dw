"""Điều phối batch: open → stage → validate → conform → dims → facts → score → aggregate → reconcile → close.

Mỗi batch là một transaction; dòng nhật ký RUNNING/FAILED ghi qua kết nối autocommit riêng
để vẫn còn khi transaction chính rollback, còn SUCCESS ghi trong chính transaction đó (cùng commit với dữ liệu).
Khóa advisory trên kết nối nhật ký chặn hai tiến trình chạy batch cùng lúc.
Thời gian từng bước ghi vào audit.etl_batch_log.step_secs.
"""
import json
import sys
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from datetime import time as dtime

from ccdw.config import DATA_END, DATA_START, DISPUTE_TAIL_END, HISTORY_END, SCORING_START, env
from ccdw.db import connect
from ccdw.etl import extract
from ccdw.etl.aggregate import refresh_mvs, update_l1
from ccdw.etl.conform import SQL_CONFORM_S1
from ccdw.etl.load_applications import load_applications
from ccdw.etl.load_dims import fill_brand, load_cards, load_customers, load_inferred_from_s1, load_merchants
from ccdw.etl.load_facts import (
    dq07_reconcile,
    load_credit_monthly,
    load_fraud_cases,
    load_payments,
    load_statements,
    load_transactions,
)
from ccdw.etl.stage import STG_TABLES, stage_s1, stage_s2, stage_s3, stage_s4, stage_s5, truncate_stg
from ccdw.etl.validate import validate_s1, validate_s3

# khóa advisory mức phiên dùng chung cho mọi lệnh ghi kho qua batch (run_batch, rebuild_marts)
ETL_LOCK_KEY = 20260101


class ReconcileError(RuntimeError):
    pass


class BatchLockedError(RuntimeError):
    pass


def _key(d: date) -> int:
    return int(d.strftime("%Y%m%d"))


class StepTimer:
    """Cộng dồn thời gian (giây) của từng bước có tên: `with steps("stage"): ...`."""

    def __init__(self):
        self.secs: dict[str, float] = {}

    @contextmanager
    def __call__(self, name: str):
        t = time.perf_counter()
        try:
            yield
        finally:
            self.secs[name] = round(self.secs.get(name, 0.0) + time.perf_counter() - t, 3)


# ---------------- nhật ký batch ----------------

def _acquire_lock(log) -> None:
    """Giữ khóa advisory trên kết nối nhật ký (tự nhả khi đóng kết nối); đang có batch khác → báo lỗi."""
    if not log.execute("SELECT pg_try_advisory_lock(%s)", (ETL_LOCK_KEY,)).fetchone()[0]:
        raise BatchLockedError("Đang có một batch ETL khác chạy trên CSDL này (khóa advisory "
                               f"{ETL_LOCK_KEY}) – đợi batch đó kết thúc rồi chạy lại")
    # đã giữ khóa nên dòng RUNNING còn lại là của tiến trình bị dừng đột ngột (kill, mất kết nối)
    n = log.execute("""UPDATE audit.etl_batch_log
                       SET status = 'FAILED', finished_at = now(),
                           error_message = coalesce(error_message,
                                                    'Tiến trình bị dừng đột ngột – phát hiện khi mở batch sau')
                       WHERE status = 'RUNNING'""").rowcount
    if n:
        print(f"[batch] {n} batch RUNNING còn sót từ lần chạy trước → FAILED", file=sys.stderr)


def _open_log(log, batch_type: str, d_from: date, d_to: date, force: bool) -> int | None:
    with log.cursor() as cur:
        cur.execute("""SELECT batch_id FROM audit.etl_batch_log
                       WHERE batch_type = %s AND business_date_from = %s AND status = 'SUCCESS'""",
                    (batch_type, d_from))
        if cur.fetchone() and not force:
            return None
        cur.execute("""INSERT INTO audit.etl_batch_log (batch_type, business_date_from, business_date_to, status)
                       VALUES (%s, %s, %s, 'RUNNING') RETURNING batch_id""", (batch_type, d_from, d_to))
        return cur.fetchone()[0]


def _mark_failed(log, batch_id: int, e: BaseException) -> None:
    """Ghi FAILED (kể cả khi bị ngắt bằng Ctrl-C) và dọn stg – stg có thể còn số thẻ của batch lỗi.

    Không dọn được stg thì ghi kèm vào error_message và in cảnh báo, không bỏ qua im lặng.
    """
    msg = f"{type(e).__name__}: {e}" if str(e) else f"{type(e).__name__}: bị ngắt giữa chừng"
    try:
        with connect("etl") as c2, c2.cursor() as cur2:
            cur2.execute("TRUNCATE " + ", ".join(STG_TABLES))
    except Exception as te:
        msg += f" | KHÔNG dọn được stg (có thể còn số thẻ, cần TRUNCATE thủ công): {type(te).__name__}: {te}"
        print(f"[batch {batch_id}] CẢNH BÁO: không TRUNCATE được stg – {type(te).__name__}: {te}", file=sys.stderr)
    log.execute("""UPDATE audit.etl_batch_log SET status = 'FAILED', finished_at = now(), error_message = %s
                   WHERE batch_id = %s""", (msg[:4000], batch_id))


def _fail(log, batch_id: int, e: BaseException) -> None:
    """Ghi FAILED; lỗi khi ghi nhật ký chỉ in ra để lỗi gốc vẫn được raise tiếp."""
    try:
        _mark_failed(log, batch_id, e)
    except Exception as le:
        print(f"[batch {batch_id}] CẢNH BÁO: không ghi được FAILED vào nhật ký: {type(le).__name__}: {le}",
              file=sys.stderr)


def _mark_success(cur, batch_type: str, d_from: date, batch_id: int, extracted: dict | None, loaded: dict,
                  rejected: int, steps: dict) -> None:
    """Ghi SUCCESS trong transaction của batch (commit cùng dữ liệu): batch thành công cũ cùng (loại, ngày)
    chuyển SUPERSEDED rồi batch này thành SUCCESS."""
    cur.execute("""UPDATE audit.etl_batch_log SET status = 'SUPERSEDED'
                   WHERE batch_type = %s AND business_date_from = %s AND status = 'SUCCESS'""",
                (batch_type, d_from))
    cur.execute("""UPDATE audit.etl_batch_log
                   SET status = 'SUCCESS', finished_at = clock_timestamp(), rows_extracted = %s, rows_loaded = %s,
                       rows_rejected = %s, step_secs = %s
                   WHERE batch_id = %s""",
                (None if extracted is None else json.dumps(extracted), json.dumps(loaded, default=str),
                 rejected, json.dumps(steps), batch_id))


def _record_steps(log, batch_id: int, steps: dict) -> None:
    """Sau commit: bổ sung thời gian commit và tổng; lỗi ở đây không làm hỏng batch đã commit."""
    try:
        log.execute("UPDATE audit.etl_batch_log SET step_secs = %s, finished_at = now() WHERE batch_id = %s",
                    (json.dumps(steps), batch_id))
    except Exception as e:
        print(f"[batch {batch_id}] CẢNH BÁO: không ghi được thời gian commit: {type(e).__name__}: {e}",
              file=sys.stderr)


def _upsert_watermark(cur, system: str, value: str, batch_id: int) -> None:
    # chỉ đổi khi mốc thật sự tăng: chạy lại batch cũ (--force) không lùi mốc, không đổi batch_id/updated_at
    # (giá trị ISO so sánh được theo chuỗi)
    cur.execute("""
        INSERT INTO audit.watermark (source_system, last_value, batch_id, updated_at)
        VALUES (%s, %s, %s, now())
        ON CONFLICT (source_system) DO UPDATE
        SET last_value = excluded.last_value, batch_id = excluded.batch_id, updated_at = excluded.updated_at
        WHERE excluded.last_value > audit.watermark.last_value""", (system, value, batch_id))


# ---------------- các bước của một batch ----------------

def _load_s1_side(conn, cur, batch_id: int, d_from: date, d_to: date, st_file: str | None, s4_counts: dict,
                  steps: StepTimer, loaded: dict) -> dict:
    """validate + conform + dimension + fact cho batch có S1; trả số đếm cần cho bước đối soát."""
    with steps("validate"):
        n_reject, n_warn = validate_s1(cur, batch_id)
        loaded["dq_warning"] = n_warn
        n_reject_s3 = validate_s3(cur, batch_id)
    with steps("conform"):
        cur.execute(SQL_CONFORM_S1)
        cur.execute("SELECT count(*) FROM tmp_s1")
        n_conformed = cur.fetchone()[0]

    with steps("dims"):
        loaded["dim_merchant"] = load_merchants(cur, batch_id)
        # batch chạy lại (cửa sổ S2 kết thúc trước watermark) không ghi đè SCD1 bằng giá trị cũ
        cur.execute("SELECT last_value FROM audit.watermark WHERE source_system = 's2'")
        wm = cur.fetchone()
        replay = wm is not None and wm[0] > extract.s2_window(d_from, d_to)[1]
        loaded["dim_customer"] = load_customers(conn, cur, batch_id, apply_scd1=not replay)
        loaded["dim_card"] = load_cards(conn, cur, batch_id, apply_scd1=not replay)
        loaded["inferred_cards"] = load_inferred_from_s1(cur, batch_id)
        fill_brand(cur, batch_id)

    with steps("fact_txn"):
        tx = load_transactions(cur, batch_id, datetime.combine(d_from, dtime()))
        loaded["fact_card_transaction"] = tx["inserted"]
    out = {"tx": tx, "n_conformed": n_conformed, "n_reject": n_reject, "n_reject_s3": n_reject_s3}
    with steps("fact_other"):
        loaded["credit_monthly"] = load_credit_monthly(cur, batch_id)
        out["app"] = loaded["fact_card_application"] = load_applications(cur, batch_id)
        if st_file:
            out["st"] = load_statements(cur, batch_id)
            loaded["fact_statement_monthly"] = out["st"]["inserted"]
            loaded["dq07_warning"] = dq07_reconcile(cur, batch_id)
        # thanh toán gắn với sao kê kỳ trước đã có trong kho → nạp được cả khi tháng này thiếu file sao kê
        if s4_counts["payments"]:
            out["pay"] = loaded["fact_payment"] = load_payments(cur, batch_id)
    return out


def _reconcile(extracted: dict, c: dict) -> None:
    """Đối soát số dòng từng nguồn có trong batch: đọc vào = nạp (mới + đã có) + loại (+ chờ thử lại)."""
    if "s1" in extracted:
        tx = c["tx"]
        if c["n_conformed"] != tx["in"]:
            raise ReconcileError(f"tmp_s1={c['n_conformed']} nhưng tmp_fact={tx['in']} (mất dòng khi tra khóa)")
        if tx["inserted"] + tx["existing"] != tx["in"]:
            raise ReconcileError(f"inserted {tx['inserted']} + existing {tx['existing']} ≠ in {tx['in']}")
        if extracted["s1"] != c["n_conformed"] + c["n_reject"]:
            raise ReconcileError(f"stage {extracted['s1']} ≠ conform {c['n_conformed']} + reject {c['n_reject']}")
    if "s3" in extracted and extracted["s3"] != c["app"]["in"] + c["n_reject_s3"]:
        raise ReconcileError(f"S3 stage {extracted['s3']} ≠ nạp {c['app']['in']} + reject {c['n_reject_s3']}")
    # S4 không có luật loại dòng: mọi dòng stage phải vào fact (mới hoặc đã có từ lần chạy trước);
    # trùng mã trong cùng file bị ON CONFLICT bỏ qua → lệch → FAILED
    for key, name in (("st", "s4_statements"), ("pay", "s4_payments")):
        n_stage = extracted.get(name, 0)
        r = c.get(key) or {"in": 0, "inserted": 0, "existing": 0}
        if n_stage != r["in"]:
            raise ReconcileError(f"S4 {name}: stage {n_stage} ≠ đầu vào bước nạp {r['in']}")
        if r["inserted"] + r["existing"] != r["in"]:
            raise ReconcileError(f"S4 {name}: mới {r['inserted']} + đã có {r['existing']} ≠ {r['in']}")
    # S5: sự kiện hoặc đã phản ánh trên fact_fraud_case, hoặc nằm trong dq_reject DQ08 (chờ thử lại / đã loại)
    s5 = c.get("s5")
    if "s5" in extracted and s5 is not None and extracted["s5"] != s5["applied_db"] + s5["deferred_db"]:
        raise ReconcileError(f"S5 stage {extracted['s5']} ≠ đã áp dụng {s5['applied_db']} "
                             f"+ chờ/loại DQ08 {s5['deferred_db']}")


def run_batch(batch_type: str, d_from: date, d_to: date, force: bool = False) -> dict | None:
    from ccdw.ml.score import score_batch, update_first_seen

    t0 = time.perf_counter()
    steps = StepTimer()
    with connect("etl", autocommit=True) as log:
        _acquire_lock(log)
        batch_id = _open_log(log, batch_type, d_from, d_to, force)
        if batch_id is None:
            print(f"[batch {batch_type} {d_from}] đã SUCCESS – bỏ qua (dùng --force để chạy lại)")
            return None
        extracted, loaded, counts = {}, {}, {}
        with_s1 = batch_type in ("HISTORY_MONTH", "DAILY")
        committed = False
        try:
            with connect("etl") as conn, conn.cursor() as cur:
                cur.execute("SELECT set_config('ccdw.token_salt', %s, true)", (env("TOKEN_SALT"),))
                truncate_stg(cur)

                with steps("stage"):
                    if with_s1:
                        extracted["s1"] = stage_s1(conn, batch_id, d_from, d_to)
                        extracted["s2"] = stage_s2(conn, batch_id, d_from, d_to)
                        s4_counts, st_file = stage_s4(conn, batch_id, d_to)
                        extracted["s4_statements"] = s4_counts["statements"]
                        extracted["s4_payments"] = s4_counts["payments"]
                        extracted["s3"] = stage_s3(conn, batch_id, d_from, d_to)
                    extracted["s5"] = stage_s5(conn, batch_id, d_from, d_to)

                if with_s1:
                    counts = _load_s1_side(conn, cur, batch_id, d_from, d_to, st_file, s4_counts, steps, loaded)
                with steps("fact_fraud_case"):
                    counts["s5"] = loaded["fact_fraud_case"] = load_fraud_cases(conn, cur, batch_id)

                if with_s1:
                    # chấm điểm (chỉ từ 2020) rồi mới ghi first_seen – feature không được thấy batch hiện tại
                    with steps("score"):
                        if d_from >= SCORING_START and counts["tx"]["in"] > 0:
                            loaded["fact_fraud_score"] = score_batch(conn, cur, batch_id, d_from, d_to)
                        update_first_seen(cur, d_from, d_to)
                    with steps("mart_l1"):
                        loaded["mart_l1"] = update_l1(cur, batch_id, _key(d_from), _key(d_to))
                _reconcile(extracted, counts)

                # L2/L3 cuối tháng + đánh giá mô hình
                if extract.is_month_end(d_to) or batch_type == "S5_TAIL":
                    with steps("refresh_mv"):
                        refresh_mvs(cur)
                    with steps("model_eval"):
                        cur.execute("SELECT EXISTS (SELECT 1 FROM dw.fact_fraud_score)")
                        if cur.fetchone()[0]:
                            from ccdw.ml.evaluate import refresh_model_performance
                            loaded["mart_model_performance"] = refresh_model_performance(cur, d_to)

                # watermark + close
                if with_s1:
                    _upsert_watermark(cur, "s1", d_to.isoformat(), batch_id)
                    _upsert_watermark(cur, "s2", extract.s2_window(d_from, d_to)[1], batch_id)
                    _upsert_watermark(cur, "s3", d_to.isoformat(), batch_id)
                    if st_file or s4_counts["payments"]:
                        _upsert_watermark(cur, "s4", f"{d_to:%Y-%m}", batch_id)
                _upsert_watermark(cur, "s5", d_to.isoformat(), batch_id)
                truncate_stg(cur)                       # không để dữ liệu nguồn (có số thẻ) nằm lại trong stg
                n_reject = counts.get("n_reject", 0)
                steps.secs["total"] = round(time.perf_counter() - t0, 3)
                _mark_success(cur, batch_type, d_from, batch_id, extracted, loaded,
                              n_reject + counts.get("n_reject_s3", 0), steps.secs)
                with steps("commit"):
                    conn.commit()
                committed = True
        except BaseException as e:
            if committed:                           # lỗi sau commit (khi đóng kết nối): batch đã SUCCESS
                print(f"[batch {batch_type} {d_from}] lỗi sau khi commit: {type(e).__name__}: {e}", file=sys.stderr)
            else:
                _fail(log, batch_id, e)
                print(f"[batch {batch_type} {d_from}] FAILED: {type(e).__name__}: {e}")
            raise

        secs = time.perf_counter() - t0
        steps.secs["total"] = round(secs, 3)
        _record_steps(log, batch_id, steps.secs)
    label = f"{d_from}" if d_from == d_to else f"{d_from}→{d_to}"
    fc = loaded.get("fact_fraud_case", {})
    print(f"[batch {label}] extracted={sum(extracted.values()):,} loaded={loaded.get('fact_card_transaction', 0):,} "
          f"rejected={n_reject} cases+{fc.get('opened', 0)}/✓{fc.get('resolved', 0)} ({secs:.1f}s)")
    return {"batch_id": batch_id, "extracted": extracted, "loaded": loaded, "rejected": n_reject, "secs": secs,
            "steps": steps.secs}


# ---------------- các lệnh ----------------

def _month_ranges(d_from: date, d_to: date):
    d = d_from
    while d <= d_to:
        nxt = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
        yield d, min(nxt - timedelta(days=1), d_to)
        d = nxt


def load_history(force: bool = False) -> None:
    t0 = time.perf_counter()
    for a, b in _month_ranges(DATA_START, HISTORY_END):
        run_batch("HISTORY_MONTH", a, b, force)
    print(f"[load-history] xong {(time.perf_counter() - t0) / 60:.1f} phút")


def run_daily(d_from: date, d_to: date, force: bool = False) -> None:
    t0 = time.perf_counter()
    if d_from < SCORING_START:
        raise ValueError("Batch DAILY bắt đầu từ 2020-01-01 (2019 nạp bằng load-history)")
    for d in extract.days(d_from, min(d_to, DATA_END)):
        run_batch("DAILY", d, d, force)
    print(f"[run-daily] {d_from} → {d_to} xong {(time.perf_counter() - t0) / 60:.1f} phút")


def run_s5_tail(force: bool = False) -> None:
    run_batch("S5_TAIL", DATA_END + timedelta(days=1), DISPUTE_TAIL_END, force)


def rebuild_marts() -> None:
    """REBUILD_MART: refresh L2/L3, đánh giá mô hình tại ngày nghiệp vụ mới nhất, cập nhật alert rate r1."""
    from ccdw.ml.evaluate import refresh_model_performance, update_rule_alert_rate
    t0 = time.perf_counter()
    steps = StepTimer()
    with connect("etl", autocommit=True) as log:
        _acquire_lock(log)
        with log.cursor() as cur:
            cur.execute("""SELECT max(business_date_to) FROM audit.etl_batch_log
                           WHERE status = 'SUCCESS' AND batch_type <> 'REBUILD_MART'""")
            as_of = cur.fetchone()[0] or DATA_END
        batch_id = _open_log(log, "REBUILD_MART", as_of, as_of, force=True)
        committed = False
        try:
            with connect("etl") as conn, conn.cursor() as cur:
                with steps("refresh_mv"):
                    refresh_mvs(cur)
                with steps("model_eval"):
                    n = refresh_model_performance(cur, as_of)
                    update_rule_alert_rate(cur)
                steps.secs["total"] = round(time.perf_counter() - t0, 3)
                _mark_success(cur, "REBUILD_MART", as_of, batch_id, None, {"mart_model_performance": n}, 0,
                              steps.secs)
                conn.commit()
                committed = True
        except BaseException as e:
            if not committed:
                _fail(log, batch_id, e)
            raise
        steps.secs["total"] = round(time.perf_counter() - t0, 3)
        _record_steps(log, batch_id, steps.secs)
    print(f"[refresh-marts] as_of={as_of} model_perf_rows={n} ({time.perf_counter() - t0:.1f}s)")
