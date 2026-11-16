"""S5 – Khiếu nại gian lận: mỗi hồ sơ 2 sự kiện OPENED / RESOLVED."""
from datetime import timedelta

import numpy as np
import pandas as pd

from ccdw.config import CHARGEBACK_SUCCESS, FALSE_CLAIM_RATIO, RNG_S5, S5_DIR, S5_FILE, SEED
from ccdw.generate.s1_auth import sha256_file


def build_cases(labels: pd.DataFrame) -> pd.DataFrame:
    """Một dòng mỗi hồ sơ (dùng nội bộ để sinh sự kiện và trạng thái thẻ)."""
    rng = np.random.default_rng([SEED, RNG_S5])
    fraud = labels[labels["is_fraud"] == 1].reset_index(drop=True)
    nf = len(fraud)
    lag = np.clip(np.round(rng.lognormal(mean=np.log(7), sigma=0.8, size=nf)), 1, 60).astype(int)
    res = rng.integers(3, 31, size=nf)
    cb = np.where(rng.random(nf) < CHARGEBACK_SUCCESS, fraud["amt"].to_numpy(), "0.00")
    real = pd.DataFrame({
        "trans_num": fraud["trans_num"], "cc_num": fraud["cc_num"], "amt": fraud["amt"],
        "txn_date": fraud["txn_ts"].dt.date, "report_lag": lag, "resolve_lag": res,
        "resolution": "CONFIRMED_FRAUD", "chargeback_amount": cb,
    })

    clean = labels[labels["is_fraud"] == 0]
    n_false = int(round(FALSE_CLAIM_RATIO * nf))
    pick = np.sort(rng.choice(len(clean), size=n_false, replace=False))
    fc = clean.iloc[pick].reset_index(drop=True)
    false = pd.DataFrame({
        "trans_num": fc["trans_num"], "cc_num": fc["cc_num"], "amt": fc["amt"],
        "txn_date": fc["txn_ts"].dt.date,
        "report_lag": rng.integers(1, 46, size=n_false), "resolve_lag": rng.integers(3, 31, size=n_false),
        "resolution": "REJECTED", "chargeback_amount": "0.00",
    })
    cases = pd.concat([real, false], ignore_index=True)
    cases["reported_date"] = [d + timedelta(days=int(k))
                              for d, k in zip(cases["txn_date"], cases["report_lag"], strict=True)]
    cases["resolved_date"] = [d + timedelta(days=int(k))
                              for d, k in zip(cases["reported_date"], cases["resolve_lag"], strict=True)]
    cases = cases.sort_values(["reported_date", "trans_num"], kind="stable").reset_index(drop=True)
    cases["case_id"] = [f"CS{i + 1:07d}" for i in range(len(cases))]
    cases["channel"] = rng.choice(["HOTLINE", "APP", "BRANCH"], size=len(cases), p=[0.5, 0.4, 0.1])
    return cases


def build_events(cases: pd.DataFrame) -> pd.DataFrame:
    opened = pd.DataFrame({
        "case_id": cases["case_id"], "trans_num": cases["trans_num"], "event_type": "OPENED",
        "event_date": cases["reported_date"], "channel": cases["channel"],
        "disputed_amount": cases["amt"], "resolution": "", "chargeback_amount": "",
    })
    resolved = pd.DataFrame({
        "case_id": cases["case_id"], "trans_num": cases["trans_num"], "event_type": "RESOLVED",
        "event_date": cases["resolved_date"], "channel": "",
        "disputed_amount": "", "resolution": cases["resolution"],
        "chargeback_amount": cases["chargeback_amount"],
    })
    ev = pd.concat([opened, resolved], ignore_index=True)
    ev["_o"] = (ev["event_type"] == "RESOLVED").astype(int)
    ev = ev.sort_values(["event_date", "_o", "case_id"], kind="stable").drop(columns="_o").reset_index(drop=True)
    ev.insert(0, "event_id", [f"EV{i + 1:07d}" for i in range(len(ev))])
    return ev


def write_events(ev: pd.DataFrame) -> dict[str, dict]:
    S5_DIR.mkdir(parents=True, exist_ok=True)
    ev.to_csv(S5_FILE, index=False, lineterminator="\n")
    return {S5_FILE.name: {"rows": int(len(ev)), "sha256": sha256_file(S5_FILE)}}
