"""Chấm điểm giao dịch của batch bằng mọi model còn chấm tại ngày nghiệp vụ (kể cả phiên bản chạy song song)."""
from datetime import date, datetime, time, timedelta
from functools import lru_cache

import joblib
import numpy as np
import pandas as pd

from ccdw.config import ROOT
from ccdw.db import copy_df, fetch_dicts
from ccdw.ml.features import compute_features, prepare
from ccdw.ml.rules import apply_rules

SCORE_COLS = ["trans_num", "model_key", "date_key", "time_key", "card_key", "customer_key", "merchant_key",
              "category_key", "score", "alert_flag", "rule_hits", "scored_ts", "batch_id"]


@lru_cache(maxsize=8)
def _load_model(path: str):
    return joblib.load(ROOT / path)


def active_models(conn, d: date) -> list[dict]:
    return fetch_dicts(conn, """
        SELECT model_key, model_name, model_version, threshold, artifact_path FROM dw.dim_model
        WHERE valid_from <= %s AND %s < coalesce(score_until, valid_to) ORDER BY model_key""", (d, d))


def score_batch(conn, cur, batch_id: int, d_from: date, d_to: date) -> dict:
    """Tính feature cho giao dịch của batch, chấm, INSERT fact_fraud_score (ON CONFLICT DO NOTHING)."""
    feats = compute_features(conn, d_from, d_to + timedelta(days=1))
    if feats.empty:
        return {}
    cur.execute("""CREATE TEMP TABLE IF NOT EXISTS tmp_score (
                       trans_num varchar(32), model_key smallint, date_key integer, time_key smallint,
                       card_key integer, customer_key integer, merchant_key integer, category_key smallint,
                       score numeric(6,5), alert_flag boolean, rule_hits smallint, scored_ts timestamp,
                       batch_id integer) ON COMMIT DROP""")
    out = {}
    for d in sorted({ts.date() for ts in feats["txn_ts"]}):
        day = feats[feats["txn_ts"].dt.date == d]
        scored_ts = datetime.combine(d, time(23, 59, 59))
        for m in active_models(conn, d):
            if m["model_name"] == "rule_baseline":
                r = apply_rules(day)
                score, alert, hits = r["score"].to_numpy(), r["alert_flag"].to_numpy(), r["rule_hits"].to_numpy()
            else:
                art = _load_model(m["artifact_path"])
                X = prepare(day, art["medians"])
                score = art["pipeline"].predict_proba(X)[:, 1]
                alert = score >= float(m["threshold"])
                hits = np.zeros(len(day), dtype=np.int16)
            res = pd.DataFrame({
                "trans_num": day["trans_num"].to_numpy(), "model_key": m["model_key"],
                "date_key": day["date_key"].to_numpy(), "time_key": day["time_key"].to_numpy(),
                "card_key": day["card_key"].to_numpy(), "customer_key": day["customer_key"].to_numpy(),
                "merchant_key": day["merchant_key"].to_numpy(), "category_key": day["category_key"].to_numpy(),
                "score": np.round(score, 5), "alert_flag": alert, "rule_hits": hits,
                "scored_ts": scored_ts, "batch_id": batch_id,
            })
            copy_df(conn, res, "tmp_score", SCORE_COLS)
            key = f"{m['model_name']}_{m['model_version']}"
            out[key] = out.get(key, 0) + len(res)
    cur.execute(f"""
        INSERT INTO dw.fact_fraud_score ({", ".join(SCORE_COLS)})
        SELECT {", ".join(SCORE_COLS)} FROM tmp_score
        ON CONFLICT (trans_num, model_key) DO NOTHING""")
    out["inserted"] = cur.rowcount
    cur.execute("TRUNCATE tmp_score")
    return out


def update_first_seen(cur, d_from: date, d_to: date) -> int:
    """Cuối bước 7 (mọi batch): ghi lần đầu thẻ gặp merchant – SAU khi đã tính feature và chấm điểm."""
    cur.execute("""
        INSERT INTO ml.card_merchant_first_seen (card_id, merchant_key, first_ts)
        SELECT c.card_id, f.merchant_key, min(f.txn_ts)
        FROM dw.fact_card_transaction f JOIN dw.dim_card c ON c.card_key = f.card_key
        WHERE f.txn_ts >= %s AND f.txn_ts < %s
        GROUP BY c.card_id, f.merchant_key
        ON CONFLICT (card_id, merchant_key) DO NOTHING""",
                (datetime.combine(d_from, time()), datetime.combine(d_to + timedelta(days=1), time())))
    return cur.rowcount
