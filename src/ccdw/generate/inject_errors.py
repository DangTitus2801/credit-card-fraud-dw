"""Bơm lỗi có kiểm soát vào S1 để chứng minh các luật DQ; mọi dòng bị bơm được ghi vào manifest.

- Nhóm gốc (ERROR_PLAN): chỉ chọn dòng is_fraud = 0.
- Nhóm bổ sung (EXTRA_PLAN): lỗi định dạng DQ10, số tiền quá lớn DQ02, cảnh báo DQ03 lệch unix_time; một phần
  dòng reject được chọn trong giao dịch is_fraud = 1 để khiếu nại S5 trỏ tới giao dịch bị loại (DQ08).
- Trùng trans_num khác ngày (CROSS_DUP_ROWS): bản sao nằm ở file ngày sau, khác txn_ts → DQ01 giữa các batch.
- Số tiền lớn > 50.000 (DQ02 cảnh báo) được bơm TRƯỚC khi sinh S4 (inflate_amounts) vì dòng vẫn được nạp kho,
  S4 phải tính cả giao dịch này để đối soát DQ07 không lệch.
"""
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from ccdw.config import DATA_END, RNG_INJECT, SEED
from ccdw.generate.s1_auth import file_name

# (loại lỗi, số dòng, luật phải bắt, reject hay warning)
ERROR_PLAN = [
    ("duplicate_trans_num", 200, "DQ01", "reject"),
    ("empty_trans_num", 100, "DQ01", "reject"),
    ("non_positive_amount", 150, "DQ02", "reject"),
    ("invalid_category", 150, "DQ06", "reject"),
    ("invalid_coordinate", 150, "DQ05", "warning"),
    ("unparseable_timestamp", 150, "DQ03", "reject"),
]
# (loại lỗi, số dòng, trong đó số dòng is_fraud = 1, luật, reject hay warning)
EXTRA_PLAN = [
    ("invalid_cc_num", 10, 2, "DQ10", "reject"),
    ("invalid_unix_time", 10, 2, "DQ10", "reject"),
    ("invalid_dob", 10, 2, "DQ10", "reject"),
    ("invalid_city_pop", 10, 2, "DQ10", "reject"),
    ("amount_too_large", 10, 2, "DQ02", "reject"),
    ("unix_time_mismatch", 10, 0, "DQ03", "warning"),
]
LARGE_AMOUNT_ROWS = 10           # amt > 50.000 → DQ02 cảnh báo (bơm trước S4)
CROSS_DUP_ROWS = 20              # bản sao trans_num ở file ngày khác
CROSS_DUP_FIRST, CROSS_DUP_LAST = date(2020, 1, 1), date(2020, 11, 30)   # ngày của bản gốc (vùng batch ngày)

RULE_OF = ({e: (r, k) for e, _, r, k in ERROR_PLAN} | {e: (r, k) for e, _, _, r, k in EXTRA_PLAN}
           | {"large_amount": ("DQ02", "warning")})


def _unix_of(ts: datetime) -> int:
    """unix_time sao cho to_timestamp(unix_time) + 7 năm = ts (R1)."""
    return int((ts.replace(year=ts.year - 7) - datetime(1970, 1, 1)).total_seconds())


def inflate_amounts(df: pd.DataFrame, card_of: dict[str, str], groups: dict[str, str]) -> pd.DataFrame:
    """Đặt amt > 50.000 cho LARGE_AMOUNT_ROWS giao dịch sạch của thẻ TRANSACTOR (mỗi thẻ một dòng).

    Gọi trước khi sinh S4/S5: giao dịch lớn là giao dịch thật đã cấp phép, chỉ bị cảnh báo nên S4 phải tính nó.
    """
    rng = np.random.default_rng([SEED, RNG_INJECT, 1])
    df = df.copy()
    if "error_type" not in df.columns:
        df["error_type"] = ""
    card = df["cc_num"].map(card_of)
    ok = (df["is_fraud"].to_numpy() == 0) & (card.map(groups) == "TRANSACTOR").to_numpy() \
        & (df["error_type"].to_numpy() == "")
    cand = np.flatnonzero(ok)
    rng.shuffle(cand)
    picked, seen = [], set()
    for i in cand:
        if card.iat[i] not in seen:
            seen.add(card.iat[i])
            picked.append(i)
        if len(picked) == LARGE_AMOUNT_ROWS:
            break
    idx = np.sort(np.array(picked))
    amts = np.round(rng.uniform(50_000.01, 95_000.0, size=len(idx)), 2)
    col = df.columns.get_loc
    df.iloc[idx, col("amt")] = [f"{a:.2f}" for a in amts]
    df.iloc[idx, col("amt_f")] = amts
    df.iloc[idx, col("error_type")] = "large_amount"
    return df


def inject(df: pd.DataFrame, card_of: dict[str, str] | None = None) -> tuple[pd.DataFrame, list[dict]]:
    """Trả (S1 đã bơm lỗi + source_row_no, danh sách dòng bị bơm)."""
    rng = np.random.default_rng([SEED, RNG_INJECT])
    df = df.copy()
    df["orig_order"] = np.arange(len(df), dtype=float)
    df["dup_copy"] = 0
    df["variant"] = ""
    df["cc_orig"] = df["cc_num"]
    if "error_type" not in df.columns:
        df["error_type"] = ""

    free = df["error_type"].to_numpy() == ""
    is_fraud = df["is_fraud"].to_numpy() == 1
    clean_idx = np.flatnonzero(free & ~is_fraud)
    total = sum(n for _, n, _, _ in ERROR_PLAN)
    chosen = rng.choice(clean_idx, size=total, replace=False)
    pos = 0
    groups = {}
    for etype, n, _, _ in ERROR_PLAN:
        groups[etype] = np.sort(chosen[pos:pos + n])
        pos += n

    # nhóm bổ sung: bộ sinh con riêng, không trùng dòng đã chọn
    rng2 = np.random.default_rng([SEED, RNG_INJECT, 2])
    used = np.zeros(len(df), dtype=bool)
    used[chosen] = True
    n_clean = sum(n - nf for _, n, nf, _, _ in EXTRA_PLAN)
    n_fraud = sum(nf for _, _, nf, _, _ in EXTRA_PLAN)
    pick_clean = rng2.choice(np.flatnonzero(free & ~is_fraud & ~used), size=n_clean, replace=False)
    pick_fraud = rng2.choice(np.flatnonzero(free & is_fraud), size=n_fraud, replace=False)
    pc = pf = 0
    for etype, n, nf, _, _ in EXTRA_PLAN:
        groups[etype] = np.sort(np.concatenate([pick_clean[pc:pc + n - nf], pick_fraud[pf:pf + nf]]))
        pc += n - nf
        pf += nf
    used[pick_clean] = True

    col = df.columns.get_loc
    # trans_num rỗng
    df.iloc[groups["empty_trans_num"], col("trans_num")] = ""
    # số tiền ≤ 0: một nửa = 0, một nửa âm
    idx = groups["non_positive_amount"]
    neg = rng.random(len(idx)) < 0.5
    amts = df["amt"].to_numpy()[idx]
    df.iloc[idx, col("amt")] = np.where(neg, np.char.add("-", amts.astype(str)), "0")
    # ngành không hợp lệ
    df.iloc[groups["invalid_category"], col("category")] = "unknown_cat"
    # tọa độ sai
    df.iloc[groups["invalid_coordinate"], col("merch_lat")] = "999"
    # thời điểm không đọc được (file_date giữ theo ngày gốc)
    df.iloc[groups["unparseable_timestamp"], col("trans_date_trans_time")] = "2020-13-45 25:61:00"

    # DQ10: mỗi loại xoay vòng 3 kiểu hỏng
    def cycle(etype: str, column: str, make) -> None:
        for k, i in enumerate(groups[etype]):
            df.iat[i, col(column)] = make(k % 3, df.iat[i, col(column)])
    cycle("invalid_cc_num", "cc_num", lambda v, x: ["", x[:-4] + "ABCD", x[:6]][v])
    cycle("invalid_unix_time", "unix_time", lambda v, x: ["", "N/A", f"{int(x) / 1e9:.6f}e9"][v])
    cycle("invalid_dob", "dob",
          lambda v, x: ["", f"{x[8:10]}/{x[5:7]}/{x[:4]}", f"{x[:4]}-02-30"][v])
    cycle("invalid_city_pop", "city_pop", lambda v, x: ["", "N/A", f"{int(x):,}" if int(x) >= 1000 else x + ".5"][v])
    cycle("amount_too_large", "amt",
          lambda v, x: ["1000000000.00", "2500000000.50", "98765432109876.54"][v])
    # DQ03 cảnh báo: unix_time lệch 1–48 giờ, vẫn là số
    idx = groups["unix_time_mismatch"]
    shift = rng2.integers(1, 49, size=len(idx)) * 3600 * np.where(rng2.random(len(idx)) < 0.5, -1, 1)
    df.iloc[idx, col("unix_time")] = [str(int(u) + int(s)) for u, s in
                                      zip(df["unix_time"].to_numpy()[idx], shift, strict=True)]
    for etype in ["empty_trans_num", "non_positive_amount", "invalid_category", "invalid_coordinate",
                  "unparseable_timestamp"] + [e for e, *_ in EXTRA_PLAN]:
        df.iloc[groups[etype], col("error_type")] = etype

    # trùng trans_num cùng file: nhân bản dòng, bản sao đứng ngay sau bản gốc
    dups = df.iloc[groups["duplicate_trans_num"]].copy()
    dups["dup_copy"] = 1
    dups["error_type"] = "duplicate_trans_num"

    # trùng trans_num khác ngày: bản sao sang file 1–30 ngày sau, cùng giờ trong ngày (khác txn_ts)
    day = df["file_date"].to_numpy()
    ok = free & ~is_fraud & ~used & (day >= CROSS_DUP_FIRST.isoformat()) & (day <= CROSS_DUP_LAST.isoformat())
    src = np.sort(rng2.choice(np.flatnonzero(ok), size=CROSS_DUP_ROWS, replace=False))
    lag = rng2.integers(1, 31, size=len(src))
    cross = df.iloc[src].copy()
    new_ts = []
    for ts, k in zip(cross["txn_ts"], lag, strict=True):
        t = ts.to_pydatetime() + timedelta(days=int(k))
        if (t.month, t.day) == (2, 29):          # 29/02 không có ở năm trừ 7 → R1 lệch
            t += timedelta(days=1)
        assert t.date() <= DATA_END
        new_ts.append(t)
    cross["trans_date_trans_time"] = [t.strftime("%Y-%m-%d %H:%M:%S") for t in new_ts]
    cross["unix_time"] = [str(_unix_of(t)) for t in new_ts]
    cross["file_date"] = [t.strftime("%Y-%m-%d") for t in new_ts]
    cross["txn_ts"] = pd.to_datetime(new_ts)
    # đặt bản sao đúng thứ tự thời gian trong file ngày mới
    cross["orig_order"] = np.searchsorted(df["txn_ts"].to_numpy(), cross["txn_ts"].to_numpy(), side="right") - 0.5
    cross["dup_copy"] = 1
    cross["error_type"] = "duplicate_trans_num"
    cross["variant"] = "other_day"

    df = pd.concat([df, dups, cross], ignore_index=True)
    df = df.sort_values(["orig_order", "dup_copy"], kind="stable").reset_index(drop=True)
    df["source_row_no"] = df.groupby("file_date", sort=False).cumcount() + 1

    bad = df[df["error_type"] != ""]
    card_of = card_of or {}
    injected = []
    for r in bad.itertuples(index=False):
        e = {"file": file_name(r.file_date), "source_row_no": int(r.source_row_no),
             "error_type": r.error_type, "rule_code": RULE_OF[r.error_type][0],
             "action": RULE_OF[r.error_type][1], "trans_num": r.trans_num}
        if r.variant:
            e["variant"] = r.variant
        if r.cc_orig in card_of:
            e["card_id"] = card_of[r.cc_orig]
        injected.append(e)
    return df.drop(columns=["cc_orig", "variant"]), injected
