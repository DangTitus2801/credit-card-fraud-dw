"""Baseline quy tắc rule_baseline r1."""
import numpy as np
import pandas as pd

RULES = [
    (1, "AMT_SPIKE", lambda d: (d["amt_ratio_30d"] >= 5) & (d["amount_usd"] >= 200)),
    (2, "NIGHT_HIGH", lambda d: (d["is_night"] == 1) & (d["amount_usd"] >= 300)),
    (4, "VELOCITY", lambda d: d["txn_cnt_1h"] >= 4),
    (8, "ONLINE_HIGH", lambda d: (d["is_online"] == 1) & (d["amount_usd"] >= 500)),
]
THRESHOLD = 0.5


def apply_rules(df: pd.DataFrame) -> pd.DataFrame:
    """Trả DataFrame (score, alert_flag, rule_hits): score = số luật thỏa / 4; cảnh báo khi ≥ 2 luật."""
    d = df.copy()
    d["amount_usd"] = d["amount_usd"].astype(float)
    hits = np.zeros(len(d), dtype=np.int16)
    count = np.zeros(len(d), dtype=np.int16)
    for bit, _, cond in RULES:
        m = cond(d).to_numpy()
        hits |= np.where(m, bit, 0).astype(np.int16)
        count += m.astype(np.int16)
    score = count / 4.0
    return pd.DataFrame({"score": score, "alert_flag": score >= THRESHOLD, "rule_hits": hits}, index=df.index)
