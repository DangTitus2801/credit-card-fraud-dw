"""Kiểm thử nghiệm thu T01–T11: mỗi hàm trả (đạt?, chi tiết), kết quả ghi docs/results/checks.md.

Số liệu đối chiếu được tính độc lập với ETL (đọc lại file nguồn bằng pandas, tính lại feature bằng Python).
"""
import hashlib
import json
import math
import time
from datetime import datetime, timedelta
from functools import lru_cache

import numpy as np
import pandas as pd

from ccdw.config import (
    DATA_END,
    DATA_START,
    LABEL_MATURITY_DAYS,
    MANIFEST,
    RESULTS_DIR,
    S1_DIR,
    S3_FILE,
    S4_DIR,
    SCORING_START,
    SEED,
    env,
)
from ccdw.db import connect, fetch_dicts, read_df, scalar
from ccdw.etl.validate import AMT_MAX

REJECT_S1_RULES = ("DQ01", "DQ02", "DQ03", "DQ06", "DQ10")


@lru_cache(maxsize=1)
def manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def s1_all() -> pd.DataFrame:
    """Đọc lại toàn bộ file S1 đã sinh (kèm tên file và số dòng) – nguồn độc lập với kho."""
    frames = []
    for name in sorted(manifest()["s1_files"]):
        df = pd.read_csv(S1_DIR / name, dtype=str, keep_default_na=False)
        df["source_file"] = name
        frames.append(df)
    df = pd.concat(frames, ignore_index=True)
    df["source_row_no"] = df["source_row_no"].astype(int)
    return df


NUM_RE = r"^-?[0-9]+(\.[0-9]+)?$"


def _valid_mask(df: pd.DataFrame, categories: set[str]) -> pd.Series:
    """Cài lại DQ01/02/03/06/10 bằng pandas (không dùng SQL của ETL)."""
    tn = df["trans_num"].str.strip()
    ok = tn != ""
    amt = pd.to_numeric(df["amt"], errors="coerce")
    ok &= df["amt"].str.fullmatch(NUM_RE).fillna(False) & amt.notna() & (amt.round(2) > 0) & (amt < AMT_MAX)
    ts = pd.to_datetime(df["trans_date_trans_time"], format="%Y-%m-%d %H:%M:%S", errors="coerce")
    ok &= ts.notna() & (ts >= pd.Timestamp(DATA_START)) & (ts < pd.Timestamp(DATA_END + timedelta(days=1)))
    ok &= df["category"].isin(categories)
    # DQ10: định dạng các cột sẽ được ép kiểu ở bước conform
    ok &= df["cc_num"].str.fullmatch(r"[0-9]{11,19}").fillna(False)
    ok &= df["unix_time"].str.fullmatch(r"[0-9]{1,12}").fillna(False)
    ok &= df["city_pop"].str.fullmatch(r"[0-9]{1,9}").fillna(False)
    ok &= pd.to_datetime(df["dob"].astype(str) + " 00:00:00", format="%Y-%m-%d %H:%M:%S",
                         errors="coerce").notna()
    # trùng trans_num: giữ dòng đầu theo (file, số dòng) trong số dòng chưa bị loại vì rỗng
    first = ~df.loc[tn != ""].sort_values(["source_file", "source_row_no"]).duplicated("trans_num", keep="first")
    dup_ok = pd.Series(True, index=df.index)
    dup_ok.loc[first.index] = first
    return ok & dup_ok


def _categories(conn) -> set[str]:
    return set(read_df(conn, "SELECT category_code FROM dw.dim_category WHERE category_key > 0")["category_code"])


def _cents(s: pd.Series) -> int:
    return int(np.round(pd.to_numeric(s).to_numpy() * 100).astype(np.int64).sum())


# ---- T01: tổng dòng file S1 = dòng trong fact + dòng bị loại
def t01_row_count():
    m = manifest()
    n_files = sum(f["rows"] for f in m["s1_files"].values())
    with connect("admin") as c:
        n_fact = scalar(c, "SELECT count(*) FROM dw.fact_card_transaction")
        n_rej = scalar(c, "SELECT count(*) FROM audit.dq_reject WHERE source_system = 's1' AND rule_code = ANY(%s)",
                       (list(REJECT_S1_RULES),))
    ok = n_files == n_fact + n_rej
    return ok, (f"Σ dòng file S1 = {n_files:,}; fact = {n_fact:,}; dq_reject = {n_rej:,}; "
                f"chênh = {n_files - n_fact - n_rej}")


# ---- T02: tổng tiền S1 hợp lệ = fact = từng tầng mart
def t02_amount():
    with connect("admin") as c:
        cats = _categories(c)
        fact = scalar(c, "SELECT sum(amount_usd) FROM dw.fact_card_transaction")
        l1 = scalar(c, "SELECT sum(amount_sum) FROM mart.agg_card_daily")
        l1b = scalar(c, "SELECT sum(amount_sum) FROM mart.agg_category_daily")
        l2 = scalar(c, "SELECT sum(amount_sum) FROM mart.agg_portfolio_monthly")
        l3 = scalar(c, "SELECT sum(amount_sum) FROM mart.mart_portfolio_quarterly")
    df = s1_all()
    src = _cents(df.loc[_valid_mask(df, cats), "amt"]) / 100
    vals = {"S1 hợp lệ (pandas)": src, "fact": float(fact), "agg_card_daily": float(l1),
            "agg_category_daily": float(l1b), "agg_portfolio_monthly": float(l2), "mart_portfolio_quarterly": float(l3)}
    ok = all(abs(v - src) <= 0.01 for v in vals.values())
    return ok, "; ".join(f"{k} = {v:,.2f}" for k, v in vals.items())


# ---- T03: chạy lại batch không làm thay đổi fact/dimension
FACTS = {
    "fact_card_transaction": "amount_usd", "fact_statement_monthly": "closing_balance",
    "fact_fraud_case": "disputed_amount", "fact_fraud_score": "score",
    "fact_card_application": "requested_limit", "fact_payment": "amount_usd",
}


# cột ghi vết lần nạp: được phép đổi khi chạy lại, không thuộc nội dung nghiệp vụ
_LOAD_COLS = {"batch_id", "load_ts", "created_batch_id", "updated_batch_id", "updated_at"}


def _hash_expr(cols: list[str]) -> str:
    """Checksum nội dung không phụ thuộc thứ tự dòng: tổng 60 bit đầu md5 của từng dòng (dòng trùng vẫn được cộng)."""
    row = ", ".join(f'"{c}"' for c in cols)
    return f"coalesce(sum(('x' || left(md5(ROW({row})::text), 15))::bit(60)::bigint), 0)"


def _fact_snapshot(c) -> dict:
    """Mọi bảng/MV của dw, mart, ml: số dòng + checksum nội dung (bỏ cột ghi vết nạp và khóa thay thế tự tăng của
    chính fact); fact thêm tổng tiền và checksum riêng các cột khóa dimension (*_key)."""
    rels = fetch_dicts(c, """
        SELECT n.nspname AS s, cl.relname AS t, array_agg(a.attname::text ORDER BY a.attnum) AS cols,
               array_agg(a.attname::text) FILTER (WHERE a.attidentity <> ''
                                                  OR pg_get_expr(d.adbin, d.adrelid) LIKE 'nextval(%%') AS serial
        FROM pg_class cl JOIN pg_namespace n ON n.oid = cl.relnamespace
        JOIN pg_attribute a ON a.attrelid = cl.oid AND a.attnum > 0 AND NOT a.attisdropped
        LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
        WHERE n.nspname IN ('dw', 'mart', 'ml') AND cl.relkind IN ('r', 'p', 'm') AND NOT cl.relispartition
        GROUP BY 1, 2 ORDER BY 1, 2""")
    out = {}
    for r in rels:
        is_fact = r["t"].startswith("fact_")
        own = set(r["serial"] or []) if is_fact else set()
        cols = [x for x in r["cols"] if x not in _LOAD_COLS and x not in own]
        parts = {"rows": "count(*)", "content": _hash_expr(cols)}
        if is_fact:
            parts["dim_keys"] = _hash_expr([x for x in cols if x.endswith("_key")])
        if r["t"] in FACTS:
            parts["amount"] = f"coalesce(sum({FACTS[r['t']]}), 0)"
        vals = c.execute(f"SELECT {', '.join(parts.values())} FROM {r['s']}.{r['t']}").fetchone()
        out[f"{r['s']}.{r['t']}"] = {k: str(v) for k, v in zip(parts, vals, strict=True)}
    return out


def _snapshot_diff(before: dict, after: dict) -> dict:
    """Bảng → các thành phần thay đổi (số dòng, checksum nội dung, checksum khóa, tổng tiền), kể cả bảng thêm/mất."""
    diff = {}
    for t in sorted(set(before) | set(after)):
        b, a = before.get(t, {}), after.get(t, {})
        changed = {k: (b.get(k), a.get(k)) for k in sorted(set(b) | set(a)) if b.get(k) != a.get(k)}
        if changed:
            diff[t] = changed
    return diff


def t03_idempotent():
    from ccdw.etl.batch import rebuild_marts, run_batch
    with connect("admin") as c:
        before = _fact_snapshot(c)
        batches = fetch_dicts(c, """SELECT batch_type, business_date_from, business_date_to FROM audit.etl_batch_log
                                    WHERE status = 'SUCCESS' AND batch_type IN ('HISTORY_MONTH', 'DAILY')
                                    ORDER BY batch_id""")
    rng = np.random.default_rng([SEED, 103])
    picked = [batches[i] for i in sorted(rng.choice(len(batches), size=3, replace=False))]
    for b in picked:
        run_batch(b["batch_type"], b["business_date_from"], b["business_date_to"], force=True)
    rebuild_marts()          # đưa mart hiệu quả mô hình về as_of mới nhất
    with connect("admin") as c:
        after = _fact_snapshot(c)
    diff = _snapshot_diff(before, after)
    names = ", ".join(f"{b['batch_type']} {b['business_date_from']}" for b in picked)
    if diff:
        return False, f"chạy lại {names} → thay đổi ở {len(diff)} bảng: {diff}"
    facts = {k: v for k, v in after.items() if "dim_keys" in v}
    return True, (f"chạy lại --force {names}: {len(after)} bảng/MV của dw, mart, ml giữ nguyên số dòng và checksum "
                  f"nội dung; {len(facts)} fact giữ nguyên tổng tiền và checksum khóa dimension; "
                  + "; ".join(f"{k}={int(v['rows']):,}" for k, v in facts.items()))


# ---- T04: phiên bản SCD2 liền mạch và giao dịch gắn đúng phiên bản
def t04_scd2():
    msgs, ok = [], True
    with connect("admin") as c:
        for dim, key in [("dim_customer", "customer_id"), ("dim_card", "card_id")]:
            bad_cur = scalar(c, f"""SELECT count(*) FROM (SELECT {key} FROM dw.{dim} WHERE {key} <> '-1'
                                    GROUP BY {key} HAVING count(*) FILTER (WHERE is_current) <> 1) x""")
            overlap = scalar(c, f"""SELECT count(*) FROM dw.{dim} a JOIN dw.{dim} b
                                    ON a.{key} = b.{key} AND a.{dim[4:]}_key < b.{dim[4:]}_key
                                   AND a.valid_from < b.valid_to AND b.valid_from < a.valid_to""")
            gaps = scalar(c, f"""SELECT count(*) FROM (
                                   SELECT valid_to, lead(valid_from) OVER (PARTITION BY {key} ORDER BY valid_from) nf
                                   FROM dw.{dim}) x WHERE nf IS NOT NULL AND nf <> valid_to""")
            versions = scalar(c, f"SELECT count(*) FROM dw.{dim} WHERE version > 1")
            ok &= bad_cur == 0 and overlap == 0 and gaps == 0
            msgs.append(f"{dim}: {versions} phiên bản >1, sai is_current={bad_cur}, chồng lấn={overlap}, hở={gaps}")
        # mọi giao dịch gắn phiên bản khách/thẻ có hiệu lực tại txn_ts
        wrong = scalar(c, """SELECT count(*) FROM dw.fact_card_transaction f
                             JOIN dw.dim_customer cu ON cu.customer_key = f.customer_key
                             JOIN dw.dim_card k ON k.card_key = f.card_key
                             WHERE NOT (f.txn_ts >= cu.valid_from AND f.txn_ts < cu.valid_to
                                    AND f.txn_ts >= k.valid_from AND f.txn_ts < k.valid_to)""")
        ok &= wrong == 0
        msgs.append(f"giao dịch gắn sai phiên bản theo thời điểm: {wrong}")
        # khách chuyển nhà: giao dịch trước/sau ngày chuyển mang bang/địa chỉ theo lịch sử S2
        movers = manifest()["movers"]
        mism = scalar(c, """
            WITH h AS (
                SELECT customer_id, valid_from, street,
                       coalesce(lead(valid_from) OVER (PARTITION BY customer_id ORDER BY valid_from),
                                '9999-12-31') AS valid_to
                FROM src_core.customer_address_history WHERE customer_id = ANY(%s))
            SELECT count(*) FROM dw.fact_card_transaction f
            JOIN dw.dim_customer cu ON cu.customer_key = f.customer_key
            JOIN h ON h.customer_id = cu.customer_id AND f.txn_ts >= h.valid_from AND f.txn_ts < h.valid_to
            WHERE cu.street IS DISTINCT FROM h.street""", (movers,))
        n_mover_tx = scalar(c, """SELECT count(*) FROM dw.fact_card_transaction f
                                  JOIN dw.dim_customer cu ON cu.customer_key = f.customer_key
                                  WHERE cu.customer_id = ANY(%s)""", (movers,))
        ok &= mism == 0
        msgs.append(f"{len(movers)} khách chuyển nhà, {n_mover_tx:,} giao dịch: sai địa chỉ so với lịch sử S2 = {mism}")
        # L1 (tính tại thời điểm nạp, trước khi biết các lần chuyển nhà sau đó) = tính lại từ dw hôm nay theo bang
        diff = scalar(c, """
            WITH a AS (SELECT d.month_key, state, sum(amount_sum) s FROM mart.agg_category_daily g
                       JOIN dw.dim_date d ON d.date_key = g.date_key
                       CROSS JOIN LATERAL (SELECT g.customer_state AS state) x GROUP BY 1, 2),
                 b AS (SELECT d.month_key, coalesce(cu.state, '??') state, sum(f.amount_usd) s
                       FROM dw.fact_card_transaction f JOIN dw.dim_customer cu ON cu.customer_key = f.customer_key
                       JOIN dw.dim_date d ON d.date_key = f.date_key GROUP BY 1, 2)
            SELECT count(*) FROM a FULL JOIN b USING (month_key, state)
            WHERE abs(coalesce(a.s, 0) - coalesce(b.s, 0)) > 0.01""")
        ok &= diff == 0
        msgs.append(f"tháng × bang lệch giữa L1 lúc nạp và dw hiện tại: {diff}")
    return ok, "; ".join(msgs)


# ---- T05: không có khóa mồ côi; inferred member đã được bổ sung đủ
def t05_ref_integrity():
    checks = {
        "fact_card_transaction": ["date_key:dim_date", "time_key:dim_time", "customer_key:dim_customer",
                                  "card_key:dim_card", "merchant_key:dim_merchant", "category_key:dim_category"],
        "fact_statement_monthly": ["statement_date_key:dim_date", "due_date_key:dim_date", "card_key:dim_card",
                                   "customer_key:dim_customer", "profile_key:dim_customer_profile"],
        "fact_fraud_case": ["txn_date_key:dim_date", "reported_date_key:dim_date", "resolved_date_key:dim_date",
                            "card_key:dim_card", "customer_key:dim_customer", "merchant_key:dim_merchant",
                            "category_key:dim_category"],
        "fact_fraud_score": ["model_key:dim_model", "date_key:dim_date", "card_key:dim_card",
                             "customer_key:dim_customer", "merchant_key:dim_merchant", "category_key:dim_category"],
        "fact_card_application": ["submitted_date_key:dim_date", "decision_date_key:dim_date",
                                  "issued_date_key:dim_date", "activated_date_key:dim_date",
                                  "customer_key:dim_customer", "card_key:dim_card",
                                  "profile_key:dim_customer_profile"],
        "fact_payment": ["payment_date_key:dim_date", "card_key:dim_card", "customer_key:dim_customer"],
    }
    orphans, unknown = {}, {}
    with connect("admin") as c:
        for fact, refs in checks.items():
            for r in refs:
                col, dim = r.split(":")
                pk = {"dim_date": "date_key", "dim_time": "time_key", "dim_customer_profile": "profile_key"}.get(
                    dim, dim[4:] + "_key")
                n = scalar(c, f"""SELECT count(*) FROM dw.{fact} f
                                  WHERE NOT EXISTS (SELECT 1 FROM dw.{dim} d WHERE d.{pk} = f.{col})""")
                if n:
                    orphans[f"{fact}.{col}"] = n
        for fact, col in [("fact_card_transaction", "card_key"), ("fact_card_transaction", "customer_key"),
                          ("fact_statement_monthly", "profile_key"), ("fact_payment", "card_key"),
                          ("fact_payment", "customer_key")]:
            n = scalar(c, f"SELECT count(*) FROM dw.{fact} WHERE {col} = -1")
            if n:
                unknown[f"{fact}.{col}"] = n
        inferred_left = scalar(c, "SELECT count(*) FROM dw.dim_card WHERE is_inferred")
        was = sorted(r["card_id"] for r in fetch_dicts(
            c, "SELECT DISTINCT card_id FROM dw.dim_card WHERE was_inferred"))
        tx_on_was = scalar(c, """SELECT count(*) FROM dw.fact_card_transaction f JOIN dw.dim_card k
                                 ON k.card_key = f.card_key WHERE k.was_inferred""")
    late = sorted(manifest()["late_s2_cards"])
    ok = not orphans and not unknown and inferred_left == 0 and was == late
    return ok, (f"khóa mồ côi: {orphans or 0}; khóa -1 trên fact: {unknown or 0}; inferred còn lại: {inferred_left}; "
                f"thẻ từng inferred: {len(was)} {was} (manifest {late}); giao dịch nạp qua inferred: {tx_on_was}")


# ---- T06: feature SQL khớp feature tính lại bằng Python (point-in-time) và khớp điểm đã lưu lúc chấm
_NIGHT = {22, 23, 0, 1, 2, 3}


def _last_util(x: dict) -> float:
    st = x["st_before"].sort_values("statement_date")
    if not len(st) or pd.isna(st["utilization_ratio"].iloc[-1]):
        return float("nan")
    return float(st["utilization_ratio"].iloc[-1])


# Mỗi feature = một hàm của ngữ cảnh x (giao dịch, lịch sử của thẻ trước t, sao kê trước ngày t);
# thêm feature mới vào ml.compute_features thì thêm một dòng ở đây, nếu không T06 báo "chưa có cài đặt Python".
PY_FEATURES = {
    "amount_usd": lambda x: x["amt"],
    "log_amount": lambda x: math.log1p(x["amt"]),
    "amt_ratio_30d": lambda x: x["amt"] / x["avg30"] if x["avg30"] else 1.0,
    "txn_cnt_1h": lambda x: len(x["w1"]),
    "txn_cnt_24h": lambda x: len(x["w24"]),
    "amt_sum_24h": lambda x: round(float(x["a24"].sum()), 2),
    "secs_since_prev_txn": lambda x: int((x["t"] - x["before"]["txn_ts"].max()).total_seconds())
    if len(x["before"]) else 2592000,
    "hour": lambda x: x["t"].hour,
    "is_night": lambda x: int(x["t"].hour in _NIGHT),
    "day_of_week": lambda x: x["t"].isoweekday(),
    "is_new_merchant": lambda x: int(not (x["before"]["merchant_key"] == x["row"]["merchant_key"]).any()),
    "amt_z_30d": lambda x: (x["amt"] - x["avg30"]) / x["std30"] if x["std30"] > 0 else 0.0,
    "amt_max_24h": lambda x: float(x["a24"].max()) if len(x["w24"]) else 0.0,
    "night_cnt_24h": lambda x: int(x["w24"]["txn_ts"].dt.hour.isin(_NIGHT).sum()),
    "hi_amt_cnt_24h": lambda x: int((x["a24"] >= 200).sum()),
    "util_last_statement": _last_util,
    "has_statement": lambda x: int(len(x["st_before"]) > 0),
    # sao chép từ fact / phiên bản dim_card trên fact / dim_category (đọc bằng truy vấn riêng, không qua hàm SQL)
    "category_code": lambda x: x["row"]["category_code"],
    "is_online": lambda x: int(bool(x["row"]["is_online"])),
    "distance_km": lambda x: x["row"]["distance_km"],
    "customer_age": lambda x: x["row"]["customer_age"],
    "credit_limit": lambda x: x["row"]["credit_limit"],
    "card_tier": lambda x: x["row"]["card_tier"],
}


def _py_features(hist: pd.DataFrame, st: pd.DataFrame, row, names=None) -> dict:
    """Tính lại feature PIT của một giao dịch chỉ từ dữ liệu có thời điểm < t (cài độc lập với SQL)."""
    t = row["txn_ts"]
    before = hist[hist["txn_ts"] < t]
    w30 = before[before["txn_ts"] >= t - pd.Timedelta(days=30)]
    w24 = before[before["txn_ts"] >= t - pd.Timedelta(hours=24)]
    a30 = w30["amount_usd"].astype(float)
    x = {"t": t, "row": row, "amt": float(row["amount_usd"]), "before": before, "w24": w24,
         "w1": before[before["txn_ts"] >= t - pd.Timedelta(hours=1)], "a24": w24["amount_usd"].astype(float),
         "avg30": a30.mean() if len(w30) else None, "std30": a30.std(ddof=1) if len(w30) > 1 else 0.0,
         "st_before": st[st["statement_date"] < t.date()]}
    return {k: f(x) for k, f in PY_FEATURES.items() if names is None or k in names}


def _same(a, b) -> tuple[bool, float]:
    """So hai giá trị feature: cùng NULL, cùng chuỗi, hoặc số lệch tương đối ≤ 1e-6."""
    na, nb = a is None or pd.isna(a), b is None or pd.isna(b)
    if na or nb:
        return na and nb, 0.0
    if isinstance(a, str) or isinstance(b, str):
        return str(a) == str(b), 0.0
    err = abs(float(a) - float(b)) / max(1.0, abs(float(b)))
    return err <= 1e-6, err


@lru_cache(maxsize=8)
def _artifact(path: str):
    import joblib

    from ccdw.config import ROOT
    return joblib.load(ROOT / path)


def _rescore(feats: pd.DataFrame, stored: pd.DataFrame) -> tuple[int, list[str]]:
    """Chấm lại các giao dịch mẫu bằng feature tính hôm nay; điểm/cờ/bitmask phải trùng giá trị đã lưu lúc chấm."""
    from ccdw.ml.features import prepare
    from ccdw.ml.rules import apply_rules
    n, bad = 0, []
    for (name, ver, thr, path), g in stored.groupby(["model_name", "model_version", "threshold", "artifact_path"],
                                                    dropna=False):
        X = feats.loc[g["trans_num"]]
        if name == "rule_baseline":
            r = apply_rules(X)
            score, alert, hits = r["score"].to_numpy(), r["alert_flag"].to_numpy(), r["rule_hits"].to_numpy()
        else:
            art = _artifact(path)
            score = art["pipeline"].predict_proba(prepare(X, art["medians"]))[:, 1]
            alert, hits = score >= float(thr), np.zeros(len(X), dtype=np.int16)
        diff = (np.abs(np.round(score, 5) - g["score"].astype(float).to_numpy()) > 1.5e-5) \
            | (alert != g["alert_flag"].to_numpy()) | (hits != g["rule_hits"].astype(int).to_numpy())
        n += len(g)
        bad += [f"{ver}:{tn[:8]}" for tn in g["trans_num"][diff]]
    return n, bad


def _sample_days(c, rng) -> list:
    """5 ngày trước và 5 ngày từ SCORING_START (ngẫu nhiên, seed cố định) trong số ngày có giao dịch."""
    days = [r["d"] for r in fetch_dicts(c, "SELECT DISTINCT txn_ts::date AS d FROM dw.fact_card_transaction "
                                           "ORDER BY 1")]
    out = []
    for part in ([d for d in days if d < SCORING_START], [d for d in days if d >= SCORING_START]):
        if part:
            out += [part[i] for i in sorted(rng.choice(len(part), size=min(5, len(part)), replace=False))]
    return out


def t06_point_in_time():
    from ccdw.ml.features import FEATURE_LIST, compute_features
    rng = np.random.default_rng([SEED, 106])
    mism, gaps, n, n_score, worst, uncovered = [], [], 0, 0, 0.0, set()
    score_bad = []
    with connect("admin") as c:
        for d in _sample_days(c, rng):
            nxt = d + timedelta(days=1)
            feats = compute_features(c, d, nxt)
            uncovered |= {f for f in FEATURE_LIST if f not in PY_FEATURES or f not in feats.columns}
            compared = set(PY_FEATURES) & set(feats.columns)
            # mẫu lấy từ fact (độc lập với đầu ra hàm SQL); join trái để giao dịch mất khóa vẫn có mặt
            fact = read_df(c, """
                SELECT f.trans_num, f.txn_ts, k.card_id, f.amount_usd, f.merchant_key, cat.category_code,
                       f.is_online, f.distance_km, f.customer_age, k.credit_limit, k.card_tier
                FROM dw.fact_card_transaction f
                LEFT JOIN dw.dim_card k ON k.card_key = f.card_key
                LEFT JOIN dw.dim_category cat ON cat.category_key = f.category_key
                WHERE f.txn_ts >= %s AND f.txn_ts < %s ORDER BY f.trans_num""", (d, nxt))
            fact["txn_ts"] = pd.to_datetime(fact["txn_ts"])
            # mọi giao dịch của ngày có đúng một dòng feature, không thừa
            cnt = feats["trans_num"].value_counts()
            missing = set(fact["trans_num"]) - set(cnt.index)
            extra = set(cnt.index) - set(fact["trans_num"])
            dup = int((cnt > 1).sum())
            if missing or extra or dup:
                gaps.append(f"{d}: thiếu {len(missing)}, thừa {len(extra)}, trùng {dup}")
            fidx = feats.drop_duplicates("trans_num").set_index("trans_num")
            sample = fact.iloc[sorted(rng.choice(len(fact), size=min(20, len(fact)), replace=False))]
            for _, row in sample.iterrows():
                n += 1
                if row["trans_num"] not in fidx.index:
                    continue
                f = fidx.loc[row["trans_num"]]
                if f["txn_ts"] != row["txn_ts"] or f["card_id"] != row["card_id"]:
                    mism.append(f"{row['trans_num'][:8]}: txn_ts/card_id khác fact")
                hist = read_df(c, """SELECT f.txn_ts, f.amount_usd, f.merchant_key FROM dw.fact_card_transaction f
                                     JOIN dw.dim_card k ON k.card_key = f.card_key WHERE k.card_id = %s""",
                               (row["card_id"],))
                hist["txn_ts"] = pd.to_datetime(hist["txn_ts"])
                st = read_df(c, """SELECT d.full_date AS statement_date, s.utilization_ratio
                                   FROM dw.fact_statement_monthly s JOIN dw.dim_card k ON k.card_key = s.card_key
                                   JOIN dw.dim_date d ON d.date_key = s.statement_date_key WHERE k.card_id = %s""",
                             (row["card_id"],))
                for k, v in _py_features(hist, st, row, set(feats.columns)).items():
                    same, err = _same(f[k], v)
                    if not same:
                        mism.append(f"{row['trans_num'][:8]}.{k}: sql={f[k]} py={v}")
                    worst = max(worst, err)
            if d >= SCORING_START:
                stored = read_df(c, """
                    SELECT s.trans_num, s.score, s.alert_flag, s.rule_hits, m.model_name, m.model_version,
                           m.threshold, m.artifact_path
                    FROM dw.fact_fraud_score s JOIN dw.dim_model m ON m.model_key = s.model_key
                    WHERE s.trans_num = ANY(%s)""", (list(sample["trans_num"]),))
                stored = stored[stored["trans_num"].isin(fidx.index)]
                k, bad = _rescore(fidx, stored)
                n_score += k
                score_bad += bad
    ok = not mism and not gaps and not uncovered and not score_bad and n >= 200 and n_score > 0
    return ok, (f"{n} giao dịch lấy từ fact (20 GD × 10 ngày: 5 trước, 5 từ {SCORING_START}); "
                f"giao dịch thiếu/thừa/trùng trong đầu ra compute_features: {gaps or 0}; "
                f"{len(compared)} feature/GD so với bản cài lại bằng Python, "
                f"feature mô hình chưa kiểm: {sorted(uncovered) or 0}; "
                f"sai lệch tương đối lớn nhất {worst:.2e}; không khớp: {len(mism)} {mism[:5]}; "
                f"chấm lại {n_score} cặp giao dịch-mô hình bằng feature hôm nay: lệch điểm đã lưu {len(score_bad)} "
                f"{score_bad[:5]}")


# ---- T07: mọi dòng lỗi bơm vào đều bị bắt, không dòng sạch nào bị loại
def t07_data_quality():
    inj = manifest()["injected_errors"]
    with connect("admin") as c:
        rej = read_df(c, "SELECT source_file, source_row_no, rule_code FROM audit.dq_reject WHERE source_system='s1'")
        warn = read_df(c, """SELECT source_file, source_row_no, rule_code FROM audit.dq_warning
                             WHERE source_system = 's1'""")
        dq08 = read_df(c, """SELECT payload->>'trans_num' AS trans_num, status FROM audit.dq_reject
                             WHERE source_system = 's5' AND rule_code = 'DQ08'""")
    rej_set = set(zip(rej["source_file"], rej["source_row_no"].astype(int), rej["rule_code"], strict=True))
    warn_set = set(zip(warn["source_file"], warn["source_row_no"].astype(int), warn["rule_code"], strict=True))
    missed = [e for e in inj if (e["file"], e["source_row_no"], e["rule_code"]) not in
              (rej_set if e["action"] == "reject" else warn_set)]
    inj_rows = {(e["file"], e["source_row_no"]) for e in inj}
    clean_rejected = [r for r in rej_set if (r[0], r[1]) not in inj_rows]
    by_type = {}
    for e in inj:
        hit = (e["file"], e["source_row_no"], e["rule_code"]) in (rej_set if e["action"] == "reject" else warn_set)
        k = f"{e['error_type']}→{e['rule_code']}"
        by_type[k] = by_type.get(k, [0, 0])
        by_type[k][0] += hit
        by_type[k][1] += 1
    # DQ08: khiếu nại S5 phải trỏ tới giao dịch bị loại bởi lỗi tiêm, và không bao giờ được áp dụng
    inj_rej = {e["trans_num"] for e in inj if e["action"] == "reject"}
    dq08_tn = set(dq08["trans_num"].dropna())
    dq08_stray = dq08_tn - inj_rej
    dq08_applied = int((dq08["status"] == "RESOLVED").sum())
    dq08_ok = len(dq08_tn) > 0 and not dq08_stray and dq08_applied == 0
    ok = not missed and not clean_rejected and dq08_ok
    return ok, ("; ".join(f"{k}: {a}/{b}" for k, (a, b) in by_type.items())
                + f"; dòng sạch bị reject: {len(clean_rejected)}"
                + f"; DQ08: {len(dq08_tn)} giao dịch bị loại có khiếu nại (ngoài danh sách tiêm: "
                  f"{len(dq08_stray)}, đã áp dụng nhầm: {dq08_applied})")


# ---- T08: đối soát S4 với kho: sao kê ↔ giao dịch (DQ07), thanh toán ↔ file và sao kê
def t08_cross_check_s4():
    inj = [e for e in manifest()["injected_errors"]
           if e["action"] == "reject" and e["error_type"] != "duplicate_trans_num"]
    df = s1_all().set_index(["source_file", "source_row_no"])
    salt = env("TOKEN_SALT")
    rej_cm = set()
    with connect("admin") as c:
        tok2card = {r["card_token"]: r["card_id"] for r in fetch_dicts(
            c, "SELECT DISTINCT card_token, card_id FROM dw.dim_card WHERE card_key > 0")}
        for e in inj:
            # manifest mới mang sẵn card_id của PAN gốc trước khi bị tiêm lỗi (cc_num đã hỏng không hash được)
            if "card_id" in e:
                card_id = e["card_id"]
            else:
                cc = df.loc[(e["file"], e["source_row_no"]), "cc_num"]
                card_id = tok2card[hashlib.sha256((salt + cc).encode()).hexdigest()]
            rej_cm.add((card_id, int(e["file"][4:10])))
        dq07 = fetch_dicts(c, """SELECT payload->>'card_id' AS card_id, (payload->>'month_key')::int AS month_key
                                 FROM audit.dq_warning WHERE rule_code = 'DQ07'""")
        dq07_cm = {(r["card_id"], r["month_key"]) for r in dq07}
        stray = dq07_cm - rej_cm
        # ngoài các thẻ-tháng có dòng bị reject: purchase_amount = Σ giao dịch trong kho
        st = read_df(c, """
            WITH s AS (SELECT k.card_id, s.statement_date_key / 100 AS month_key, s.purchase_amount
                       FROM dw.fact_statement_monthly s JOIN dw.dim_card k ON k.card_key = s.card_key),
                 t AS (SELECT k.card_id, f.date_key / 100 AS month_key, sum(f.amount_usd) AS amt
                       FROM dw.fact_card_transaction f JOIN dw.dim_card k ON k.card_key = f.card_key GROUP BY 1, 2)
            SELECT s.card_id, s.month_key, s.purchase_amount, coalesce(t.amt, 0) AS dw_amount
            FROM s LEFT JOIN t USING (card_id, month_key)""")
        pay_dw = read_df(c, """
            SELECT p.payment_id, k.card_id, p.payment_date_key / 100 AS month_key, p.amount_usd, p.paid_statement_id
            FROM dw.fact_payment p JOIN dw.dim_card k ON k.card_key = p.card_key""")
        st_pay = read_df(c, """SELECT k.card_id, s.statement_date_key / 100 AS month_key, s.payment_amount
                                FROM dw.fact_statement_monthly s JOIN dw.dim_card k ON k.card_key = s.card_key""")
    st["diff"] = (st["purchase_amount"].astype(float) - st["dw_amount"].astype(float)).abs()
    key = list(zip(st["card_id"], st["month_key"].astype(int), strict=True))
    outside = st[[k not in rej_cm for k in key]]
    bad_outside = int((outside["diff"] > 0.01).sum())
    covered = len(dq07_cm & rej_cm)
    pay_ok, pay_msg = _check_payments(pay_dw, st_pay)
    ok = not stray and bad_outside == 0 and pay_ok
    return ok, (f"{len(dq07_cm)} thẻ-tháng có DQ07, tất cả thuộc {len(rej_cm)} thẻ-tháng có dòng bị reject "
                f"(ngoài tập: {len(stray)}); {covered}/{len(rej_cm)} thẻ-tháng có reject được DQ07 bắt; "
                f"{len(outside):,} sao kê còn lại lệch Σ giao dịch: {bad_outside}; {pay_msg}")


def _check_payments(pay_dw: pd.DataFrame, st_pay: pd.DataFrame) -> tuple[bool, str]:
    """fact_payment khớp file payments_*.csv (số dòng, số tiền từng khoản), Σ thanh toán thẻ-tháng = payment_amount
    của sao kê cùng tháng, và mỗi khoản gắn đúng sao kê tháng trước."""
    src = pd.concat([pd.read_csv(p, dtype=str) for p in sorted(S4_DIR.glob("payments_*.csv"))], ignore_index=True)
    src["cents"] = src["amount_cents"].astype("int64")
    j = src.merge(pay_dw, on="payment_id", how="outer", indicator=True)
    missing = int((j["_merge"] != "both").sum())
    both = j[j["_merge"] == "both"]
    bad_amt = int((np.round(both["amount_usd"].astype(float) * 100).astype("int64") != both["cents"]).sum())
    ym = pd.to_datetime(both["payment_date"]).dt.to_period("M")
    expect_st = "ST" + both["card_id_x"] + (ym - 1).dt.strftime("%Y%m")
    bad_link = int((both["paid_statement_id"] != expect_st).sum())
    by_cm = both.assign(month_key=ym.dt.strftime("%Y%m").astype(int)).groupby(["card_id_x", "month_key"])["cents"].sum()
    st = st_pay.assign(cents=np.round(st_pay["payment_amount"].astype(float) * 100).astype("int64"))
    st = st.set_index(["card_id", "month_key"])["cents"]
    st = st[st > 0]
    by_cm.index.names = st.index.names
    cmp = pd.concat([by_cm.rename("pay"), st.rename("st")], axis=1).fillna(0)
    bad_cm = int((cmp["pay"] != cmp["st"]).sum())
    ok = missing == 0 and bad_amt == 0 and bad_link == 0 and bad_cm == 0
    return ok, (f"thanh toán: file {len(src):,} / fact {len(pay_dw):,} (thiếu hoặc thừa {missing}), sai số tiền "
                f"{bad_amt}, gắn sai sao kê {bad_link}, thẻ-tháng lệch payment_amount sao kê {bad_cm}/{len(cmp):,}")


# ---- T09: không có số thẻ, nhãn gốc trong kho; staging đã được xóa
def t09_security():
    schemas = ["dw", "mart", "ml", "audit"]
    with connect("admin") as c:
        bad_cols = fetch_dicts(c, """
            SELECT table_schema, table_name, column_name FROM information_schema.columns
            WHERE table_schema = ANY(%s) AND lower(column_name) IN ('cc_num', 'pan', 'is_fraud')""", (schemas,))
        bad_cols += fetch_dicts(c, """
            SELECT n.nspname AS table_schema, cl.relname AS table_name, a.attname AS column_name
            FROM pg_attribute a JOIN pg_class cl ON cl.oid = a.attrelid JOIN pg_namespace n ON n.oid = cl.relnamespace
            WHERE cl.relkind = 'm' AND n.nspname = ANY(%s) AND a.attnum > 0
              AND lower(a.attname) IN ('cc_num', 'pan', 'is_fraud')""", (schemas,))
        # bảng thường + bảng phân vùng gốc (không lấy từng partition) + MV; kiểu chứa được ≥ 11 chữ số liền nhau
        scan_cols = fetch_dicts(c, """
            SELECT n.nspname AS table_schema, cl.relname AS table_name, a.attname AS column_name,
                   a.atttypid = 'jsonb'::regtype AS is_jsonb
            FROM pg_attribute a JOIN pg_class cl ON cl.oid = a.attrelid JOIN pg_namespace n ON n.oid = cl.relnamespace
            WHERE n.nspname = ANY(%s) AND cl.relkind IN ('r', 'p', 'm') AND NOT cl.relispartition
              AND a.attnum > 0 AND NOT a.attisdropped
              AND a.atttypid IN ('text'::regtype, 'varchar'::regtype, 'bpchar'::regtype, 'jsonb'::regtype,
                                 'json'::regtype, 'int8'::regtype, 'numeric'::regtype)""", (schemas,))
        stg_rows = {t: scalar(c, f"SELECT count(*) FROM {t}") for t in
                    ["stg.s1_transactions", "stg.s2_card", "stg.s4_statements", "stg.s5_dispute_events",
                     "stg.s3_applications"]}
    t0 = time.perf_counter()
    by_table = {}
    for tc in scan_cols:
        by_table.setdefault(f"{tc['table_schema']}.{tc['table_name']}", []).append(tc)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=4) as ex:
        scans = dict(zip(by_table, ex.map(_scan_table, by_table.items()), strict=True))
    scan_secs = time.perf_counter() - t0
    n_values = sum(s["n_values"] for s in scans.values())
    pan_like = {f"{t}.{col}": n for t, s in scans.items() for col, n in s["pan_like"].items() if n}
    hex64 = {f"{t}.{col}": n for t, s in scans.items() for col, n in s["hex64"].items()
             if n and f"{t}.{col}" != "dw.dim_card.card_token"}
    masked = {f"{t}.{col}": n for t, s in scans.items() for col, n in s["mask_over4"].items() if n}
    n_mask = sum(s["n_mask"] for s in scans.values())
    pans = _s1_pans()
    lens = {len(p) for p in pans}
    real = {f"{t}.{col}": sum(_has_pan(r, pans, lens) for r in runs)
            for t, s in scans.items() for col, runs in s["runs"].items()}
    real = {k: n for k, n in real.items() if n}
    acc_ok, acc_msg = _analyst_access()
    ok = (not bad_cols and not pan_like and not real and not hex64 and not masked and n_mask > 0 and acc_ok
          and all(v == 0 for v in stg_rows.values()))
    return ok, (f"cột cấm: {len(bad_cols)} {bad_cols[:3]}; quét TOÀN BỘ {n_values:,} giá trị của {len(scan_cols)} cột "
                f"text/jsonb/int8/numeric ({scan_secs:.1f}s): chuỗi dạng PAN 12–19 chữ số {pan_like or 0}, "
                f"chứa một trong {len(pans):,} PAN thật của S1 {real or 0}, chuỗi 64 hex dạng card_token ngoài "
                f"dim_card.card_token {hex64 or 0}; {n_mask:,} giá trị số thẻ che (cột/khóa json chứa 'mask') "
                f"lộ hơn 4 chữ số: {masked or 0}; {acc_msg}; số dòng stg sau batch: {stg_rows}")


# chuỗi 12–19 chữ số liền nhau (hoặc nhóm 4-4-4-…), không dính chữ/số và không phải phần của số thập phân
PAN_LIKE_RE = (r"(?<![0-9A-Za-z])(?<![0-9]\.)([0-9]{12,19}|[0-9]{4}([ -][0-9]{4}){2}([ -][0-9]{1,7})?)"
               r"(?![0-9A-Za-z])(?!\.[0-9])")


def _scan_table(item) -> dict:
    """Quét toàn bộ một bảng: đếm giá trị dạng PAN, dạng token 64 hex, số thẻ che lộ > 4 chữ số;
    trả các dãy ≥ 11 chữ số (phân biệt, theo cột) để đối chiếu với PAN thật."""
    table, cols = item
    exprs, out = [], {"pan_like": {}, "hex64": {}, "mask_over4": {}, "runs": {}, "n_values": 0, "n_mask": 0}
    for tc in cols:
        v = f'"{tc["column_name"]}"::text'
        exprs += [f"count({v})", f"count(*) FILTER (WHERE {v} ~ %(pan)s)",
                  f"count(*) FILTER (WHERE {v} ~ '[0-9a-f]{{64}}')"]
    # mọi cột trong một lượt quét: mỗi dòng bung thành (tên cột, giá trị text)
    values = ", ".join(f"""('{tc["column_name"]}', t."{tc["column_name"]}"::text)""" for tc in cols)
    with connect("admin") as c:
        row = c.execute(f"SELECT {', '.join(exprs)} FROM {table}", {"pan": PAN_LIKE_RE}).fetchone()
        runs = dict(c.execute(f"""
            SELECT v.col, array_agg(DISTINCT m[1]) FROM {table} t
            CROSS JOIN LATERAL (VALUES {values}) v(col, x)
            CROSS JOIN LATERAL regexp_matches(v.x, '[0-9]{{11,}}', 'g') m
            WHERE v.x ~ '[0-9]{{11}}' GROUP BY v.col""").fetchall())
        for i, tc in enumerate(cols):
            name = tc["column_name"]
            out["n_values"] += row[3 * i]
            out["pan_like"][name], out["hex64"][name] = row[3 * i + 1], row[3 * i + 2]
            out["runs"][name] = runs.get(name, [])
            # số thẻ che: cột tên chứa 'mask' hoặc khóa json (cấp 1) chứa 'mask'
            if "mask" in name.lower():
                n, over = c.execute(f"""SELECT count("{name}"), count(*) FILTER (
                                          WHERE length(regexp_replace("{name}", '[^0-9]', '', 'g')) > 4)
                                        FROM {table}""").fetchone()
            elif tc["is_jsonb"]:
                n, over = c.execute(f"""SELECT count(*), count(*) FILTER (
                                          WHERE length(regexp_replace(e.value, '[^0-9]', '', 'g')) > 4)
                                        FROM {table} t, jsonb_each_text(t."{name}") e
                                        WHERE jsonb_typeof(t."{name}") = 'object' AND e.key ILIKE '%mask%'
                                       """).fetchone()
            else:
                n = over = 0
            out["n_mask"] += n
            out["mask_over4"][name] = over
    return out


def _s1_pans(min_len: int = 12) -> set[str]:
    """Số thẻ thật trong S1: cc_num có độ dài hợp lệ (≥ 12 chữ số).

    Nguồn Sparkov có vài cc_num chỉ 6/11 ký tự (giá trị rác, không phải số thẻ). Nếu giữ lại, chuỗi rỗng và các
    chuỗi ngắn sẽ khớp như chuỗi con của mọi dãy số dài, làm check báo dương tính giả trên toàn kho.
    """
    if s1_all.cache_info().currsize:
        pans = set(s1_all()["cc_num"].dropna().unique())
    else:
        pans = set().union(*(set(pd.read_csv(S1_DIR / f, dtype=str, usecols=["cc_num"])["cc_num"].dropna())
                             for f in manifest()["s1_files"]))
    return {p for p in pans if len(p) >= min_len}


def _has_pan(run: str, pans: set[str], lens=None) -> bool:
    """Dãy chữ số có chứa (như chuỗi con) một PAN thật không; lens = tập độ dài PAN (tính sẵn cho nhanh)."""
    lens = lens or {len(p) for p in pans}
    return any(run[i:i + n] in pans for n in lens if n <= len(run) for i in range(len(run) - n + 1))


def _analyst_access() -> tuple[bool, str]:
    """Role analyst: đọc được mọi bảng dw/mart/audit và mọi cột dim_card trừ card_token (thử thật bằng kết nối
    analyst); không đọc được src_core, stg, ml."""
    from psycopg import errors
    analyst = env("ANALYST_USER")
    with connect("admin") as c:
        card_cols = [r["attname"] for r in fetch_dicts(c, """SELECT attname FROM pg_attribute
            WHERE attrelid = 'dw.dim_card'::regclass AND attnum > 0 AND NOT attisdropped ORDER BY attnum""")]
        rels = fetch_dicts(c, """
            SELECT n.nspname || '.' || cl.relname AS rel, n.nspname AS s,
                   has_table_privilege(%s, cl.oid, 'SELECT') AS can_read
            FROM pg_class cl JOIN pg_namespace n ON n.oid = cl.relnamespace
            WHERE n.nspname IN ('dw', 'mart', 'audit', 'src_core', 'stg', 'ml')
              AND cl.relkind IN ('r', 'p', 'm', 'v') AND NOT cl.relispartition""", (analyst,))
    cannot = [r["rel"] for r in rels if r["s"] in ("dw", "mart", "audit") and not r["can_read"]]
    leak = [r["rel"] for r in rels if r["s"] in ("src_core", "stg", "ml") and r["can_read"]]

    def tries(conn, sql) -> bool:
        try:
            conn.execute(sql).fetchall()
            return True
        except errors.InsufficientPrivilege:
            return False
    other = [x for x in card_cols if x != "card_token"]
    with connect("analyst", autocommit=True) as a:
        token = tries(a, "SELECT card_token FROM dw.dim_card LIMIT 1")
        star = tries(a, "SELECT * FROM dw.dim_card LIMIT 1")
        rest = tries(a, f"SELECT {', '.join(other)} FROM dw.dim_card LIMIT 1")
    ok = cannot == ["dw.dim_card"] and not leak and not token and not star and rest
    return ok, (f"analyst đọc card_token: {token}, SELECT *: {star}, {len(other)} cột còn lại của dim_card: {rest}; "
                f"bảng dw/mart/audit analyst không đọc được (cấp quyền theo cột): {cannot}; "
                f"bảng src_core/stg/ml analyst đọc được: {leak or 0}")


# ---- T10: hồ sơ mở thẻ S3 – đủ dòng, đúng mốc, gắn đúng thẻ/khách
def _s3_expected() -> pd.DataFrame:
    """Đọc lại file S3 bằng pandas và tính trạng thái cuối cùng mong đợi của từng hồ sơ (cài độc lập với ETL)."""
    df = pd.read_excel(S3_FILE, dtype=str, keep_default_na=False)
    df["source_row_no"] = np.arange(1, len(df) + 1)

    def dmy(s):
        ok = s.str.fullmatch(r"\d{2}/\d{2}/\d{4}")
        return pd.to_datetime(s.where(ok), format="%d/%m/%Y", errors="coerce")

    for c in ["submitted_date", "decision_date", "issued_date", "activated_date", "date_of_birth"]:
        df[c + "_d"] = dmy(df[c])
    bad_date = df["submitted_date_d"].isna()
    for c in ["decision_date", "issued_date", "activated_date", "date_of_birth"]:
        bad_date |= (df[c] != "") & df[c + "_d"].isna()
    df["valid"] = ~bad_date & (df["application_no"].str.strip() != "") \
        & df["decision"].isin(["", "APPROVED", "REJECTED"]) \
        & pd.to_numeric(df["requested_limit"], errors="coerce").notna()

    def key(s):
        return s.dt.strftime("%Y%m%d").fillna("-1").astype(int)

    df["e_status"] = np.select(
        [df["activated_date_d"].notna(), df["issued_date_d"].notna(), df["decision"] == "REJECTED",
         df["decision"] == "APPROVED"], ["ACTIVATED", "ISSUED", "REJECTED", "APPROVED"], "SUBMITTED")
    for c in ["submitted_date", "decision_date", "issued_date", "activated_date"]:
        df["e_" + c.replace("_date", "") + "_key"] = key(df[c + "_d"])
    df["e_gender"] = df["gender"].map({"1": "M", "0": "F"}).fillna("U")
    return df


def t10_applications():
    m = manifest()
    exp = _s3_expected()
    valid = exp[exp["valid"]]
    with connect("admin") as c:
        fact = read_df(c, """SELECT f.*, k.card_id AS k_card_id, k.customer_id AS k_customer_id, k.issue_date,
                                    cu.customer_id AS cu_customer_id
                             FROM dw.fact_card_application f
                             LEFT JOIN dw.dim_card k ON k.card_key = f.card_key AND f.card_key > 0
                             LEFT JOIN dw.dim_customer cu ON cu.customer_key = f.customer_key AND f.customer_key > 0""")
        rej = read_df(c, "SELECT source_row_no, rule_code FROM audit.dq_reject WHERE source_system = 's3'")
        cards = read_df(c, "SELECT DISTINCT card_id, customer_id FROM dw.dim_card WHERE card_key > 0")
    msgs = []
    # số dòng: file = fact + reject; reject đúng các dòng bơm lỗi
    inj = {e["source_row_no"] for e in m["s3_injected_errors"]}
    rej_rows = set(rej["source_row_no"].astype(int))
    ok = len(exp) == len(fact) + len(rej_rows) and rej_rows == inj == set(exp.loc[~exp["valid"], "source_row_no"])
    msgs.append(f"file {len(exp):,} = fact {len(fact):,} + DQ09 {len(rej_rows)} (bơm {len(inj)})")
    # từng hồ sơ: mốc, trạng thái, giới tính (R4), hạn mức khớp file
    j = valid.merge(fact, on="application_no", how="left", indicator=True)
    cols = [("e_submitted_key", "submitted_date_key"), ("e_decision_key", "decision_date_key"),
            ("e_issued_key", "issued_date_key"), ("e_activated_key", "activated_date_key"),
            ("e_status", "application_status"), ("e_gender", "applicant_gender")]
    wrong = (j["_merge"] != "both")
    for a, b in cols:
        wrong |= j[a].astype(str) != j[b].astype(str)
    wrong |= pd.to_numeric(j["requested_limit_x"]) != pd.to_numeric(j["requested_limit_y"])
    ok &= not wrong.any()
    msgs.append(f"hồ sơ sai mốc/trạng thái/giới tính/hạn mức: {int(wrong.sum())}")
    # mốc tăng dần
    d = {c: pd.to_datetime(fact[c].where(fact[c] > 0).astype("Int64").astype(str), format="%Y%m%d", errors="coerce")
         for c in ["submitted_date_key", "decision_date_key", "issued_date_key", "activated_date_key"]}
    order_bad = int(((d["decision_date_key"] < d["submitted_date_key"])
                     | (d["issued_date_key"] < d["decision_date_key"])
                     | (d["activated_date_key"] < d["issued_date_key"])).sum())
    ok &= order_bad == 0
    # mỗi thẻ đúng một hồ sơ được duyệt, gắn đúng thẻ, đúng chủ thẻ, đúng ngày phát hành
    appr = fact[fact["decision"] == "APPROVED"]
    unlinked = int((appr["card_key"] <= 0).sum())
    wrong_card = int(((appr["k_card_id"] != appr["card_id"]) | (appr["k_customer_id"] != appr["cu_customer_id"])
                      | (pd.to_datetime(appr["issue_date"]).dt.strftime("%Y%m%d").astype(float)
                         != appr["issued_date_key"])).sum())
    per_card = appr.groupby("card_id").size()
    cover = set(per_card.index) == set(cards["card_id"]) and (per_card == 1).all()
    ok &= unlinked == 0 and wrong_card == 0 and cover
    msgs.append(f"mốc lệch thứ tự: {order_bad}; hồ sơ duyệt chưa gắn thẻ: {unlinked}, gắn sai: {wrong_card}; "
                f"{len(per_card)}/{len(cards)} thẻ có đúng 1 hồ sơ duyệt: {cover}")
    # hồ sơ bị từ chối: khớp khách hiện có đúng bằng số hồ sơ của khách cũ trong file
    rejected = fact[fact["decision"] == "REJECTED"]
    matched = int((rejected["customer_key"] > 0).sum())
    expect = m["s3_applications"]["rejected_existing"]
    ok &= matched == expect
    no_profile = int(((fact["customer_key"] > 0) & (fact["profile_key"] < 0)).sum())
    msgs.append(f"hồ sơ bị từ chối khớp khách hiện có: {matched} (kỳ vọng {expect}); "
                f"profile_key -1 ở hồ sơ có khách: {no_profile}")
    return ok, "; ".join(msgs)


# ---- T11: nhãn đến muộn – mart đánh giá chỉ dùng hồ sơ đã có kết luận tại as_of, maturity đúng công thức
def _month_end(month_key: pd.Series) -> pd.Series:
    """Cuối tháng của một Series month_key dạng YYYYMM (int)."""
    return pd.to_datetime(month_key.astype("int64").astype(str), format="%Y%m") + pd.offsets.MonthEnd(0)


def t11_label_maturity():
    with connect("admin") as c:
        mart = read_df(c, "SELECT * FROM mart.mart_model_performance_monthly")
        scores = read_df(c, """SELECT s.model_key, d.month_key, s.trans_num, s.alert_flag
                              FROM dw.fact_fraud_score s JOIN dw.dim_date d ON d.date_key = s.date_key""")
        cases = read_df(c, """
            SELECT c.case_id, c.trans_num, c.disputed_amount, c.report_lag_days, c.resolve_lag_days,
                   c.is_confirmed, t.full_date AS txn_date, p.full_date AS reported_date,
                   r.full_date AS resolved_date
            FROM dw.fact_fraud_case c
            JOIN dw.dim_date t ON t.date_key = c.txn_date_key
            JOIN dw.dim_date p ON p.date_key = c.reported_date_key
            LEFT JOIN dw.dim_date r ON r.date_key = c.resolved_date_key AND c.resolved_date_key <> -1""")
    if mart.empty:
        return False, "mart.mart_model_performance_monthly rỗng – chưa chạy refresh"
    as_of = pd.Timestamp(mart["as_of_date"].max())
    same_asof = int(mart["as_of_date"].nunique()) == 1

    conf = cases[cases["is_confirmed"].fillna(False).astype(bool)].copy()
    for c in ["txn_date", "reported_date", "resolved_date"]:
        conf[c] = pd.to_datetime(conf[c])
    conf["lag_report"] = (conf["reported_date"] - conf["txn_date"]).dt.days
    conf["lag_resolve"] = (conf["resolved_date"] - conf["reported_date"]).dt.days
    bad_lag = int(((conf["lag_report"] != conf["report_lag_days"])
                   | (conf["lag_resolve"] != conf["resolve_lag_days"])
                   | conf["resolved_date"].isna()
                   | (conf["resolved_date"] < conf["reported_date"])
                   | (conf["reported_date"] < conf["txn_date"])
                   | (conf["resolved_date"] > as_of)).sum())

    # nhãn point-in-time: chỉ hồ sơ CONFIRMED có resolved_date ≤ as_of, chọn case_id nhỏ nhất như SQL_EVAL
    known = (conf[conf["resolved_date"] <= as_of]
             .sort_values(["trans_num", "case_id"], kind="stable").drop_duplicates("trans_num"))
    j = scores.merge(known[["trans_num", "disputed_amount", "report_lag_days"]], on="trans_num", how="left")
    j["known"] = j["trans_num"].isin(set(known["trans_num"]))
    j["alert_flag"] = j["alert_flag"].astype(bool)

    exp = {}
    for (mk, month), g in j.groupby(["model_key", "month_key"], sort=True):
        alert, y, amt = g["alert_flag"], g["known"], g["disputed_amount"].astype(float)
        a, tp = int(alert.sum()), int((alert & y).sum())
        pos = int(y.sum())
        known_amt, caught = float(amt[y].sum()), float(amt[alert & y].sum())
        lead = g.loc[alert & y, "report_lag_days"].astype(float)
        exp[(int(mk), int(month))] = {
            "n_scored": len(g), "n_alerts": a, "n_fraud_known": pos,
            "tp": tp, "fp": a - tp, "fn": pos - tp,
            "alert_rate": round(a / len(g), 5) if len(g) else None,
            "precision": round(tp / a, 5) if a else None,
            "recall": round(tp / pos, 5) if pos else None,
            "fraud_amount_known": round(known_amt, 2), "fraud_amount_caught": round(caught, 2),
            "recall_amount": round(caught / known_amt, 5) if known_amt else None,
            "median_lead_days": round(float(lead.median()), 1) if len(lead) else None,
        }

    bad = []
    for r in mart.itertuples(index=False):
        e = exp.get((int(r.model_key), int(r.month_key)))
        if e is None:
            bad.append(f"{r.model_key}/{r.month_key}: thiếu dòng")
            continue
        for k, v in e.items():
            got = getattr(r, k)
            if v is None or got is None or pd.isna(got):
                same = v is None or got is None or pd.isna(got)
            elif isinstance(v, float):
                same = abs(float(got) - v) <= 1e-4
            else:
                same = int(got) == int(v)
            if not same:
                bad.append(f"{r.model_key}/{r.month_key}.{k}: mart={got} tính={v}")

    mature = (_month_end(mart["month_key"].astype(int)) + pd.Timedelta(days=LABEL_MATURITY_DAYS)) <= as_of
    mature_bad = int((mature.to_numpy() != mart["is_mature"].astype(bool).to_numpy()).sum())
    ok = same_asof and bad_lag == 0 and not bad and mature_bad == 0
    return ok, (f"as_of {as_of.date()} (cùng ngày: {same_asof}); {len(conf):,} hồ sơ CONFIRMED, sai lệch ngày nhãn: "
                f"{bad_lag}; sai lệch mart so với tính lại point-in-time: {len(bad)} {bad[:4]}; "
                f"is_mature sai công thức (cuối tháng + {LABEL_MATURITY_DAYS} ngày ≤ as_of): {mature_bad}")


CHECKS = {
    "T01": ("Đối soát số dòng", t01_row_count),
    "T02": ("Đối soát tổng tiền", t02_amount),
    "T03": ("Idempotent", t03_idempotent),
    "T04": ("SCD2", t04_scd2),
    "T05": ("Toàn vẹn tham chiếu", t05_ref_integrity),
    "T06": ("Point-in-time", t06_point_in_time),
    "T07": ("Chất lượng dữ liệu", t07_data_quality),
    "T08": ("Đối soát chéo S4", t08_cross_check_s4),
    "T09": ("Bảo mật & nhãn", t09_security),
    "T10": ("Hồ sơ mở thẻ S3", t10_applications),
    "T11": ("Nhãn đến muộn & maturity", t11_label_maturity),
}


def run_check(code: str) -> tuple[bool, str, float]:
    t0 = time.perf_counter()
    try:
        ok, detail = CHECKS[code][1]()
    except Exception as e:  # kiểm thử lỗi = không đạt, ghi rõ nguyên nhân
        ok, detail = False, f"LỖI {type(e).__name__}: {e}"
    return ok, detail, time.perf_counter() - t0


def run_all_checks(only: list[str] | None = None) -> bool:
    codes = [c.upper() for c in only] if only else list(CHECKS)
    results = []
    for code in codes:
        ok, detail, secs = run_check(code)
        results.append((code, ok, detail, secs))
        print(f"[{code}] {'ĐẠT ' if ok else 'TRƯỢT'} {CHECKS[code][0]} ({secs:.1f}s): {detail}")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / "checks.md"
    old = {}
    if only and path.exists():          # chạy một phần: giữ kết quả cũ của các mã khác
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("| T"):
                old[line.split("|")[1].strip()] = line
    lines = {code: f"| {code} | {CHECKS[code][0]} | {'ĐẠT' if ok else 'TRƯỢT'} | {secs:.1f} | "
                   f"{detail.replace('|', '/')} |" for code, ok, detail, secs in results}
    rows = [lines.get(c) or old.get(c) for c in CHECKS if lines.get(c) or old.get(c)]
    n_ok = sum(" ĐẠT " in r for r in rows)
    path.write_text(
        "# Kết quả kiểm thử T01–T11\n\n"
        f"Chạy lúc {datetime.now():%Y-%m-%d %H:%M}; đạt {n_ok}/{len(rows)}. Sinh bởi `python -m ccdw test`.\n\n"
        "| Mã | Kiểm thử | Kết quả | Giây | Chi tiết |\n|---|---|---|---|---|\n" + "\n".join(rows) + "\n",
        encoding="utf-8", newline="\n")
    return all(ok for _, ok, _, _ in results)
