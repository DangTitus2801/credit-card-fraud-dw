"""S4 – Billing: sao kê và thanh toán hằng tháng, số tiền tính bằng cents."""
import calendar
from datetime import date, timedelta

import numpy as np
import pandas as pd

from ccdw.config import (
    DATA_END,
    LATE_FEE,
    MIN_PAYMENT_FLOOR,
    MIN_PAYMENT_RATE,
    MONTHLY_INTEREST,
    RNG_S4,
    S4_DIR,
    SEED,
    STATEMENT_DUE_DAYS,
)
from ccdw.generate.s1_auth import sha256_file

GROUPS = ["TRANSACTOR", "REVOLVER", "DELINQUENT"]
# DELINQUENT: khi đang đúng hạn – xác suất bắt đầu bỏ kỳ; khi đang quá hạn – xác suất trả đủ (gồm nợ quá hạn)
# và xác suất chỉ trả phần tối thiểu của kỳ mới (thiếu phần quá hạn); còn lại không trả
DELINQ_START_MISS = 0.25
DELINQ_CURE, DELINQ_PARTIAL = 0.45, 0.25


def assign_groups(card_ids: list[str]) -> dict[str, str]:
    """Nhóm hành vi trả nợ cố định mỗi thẻ: 60/30/10."""
    rng = np.random.default_rng([SEED, RNG_S4, 0])
    g = rng.choice(GROUPS, size=len(card_ids), p=[0.6, 0.3, 0.1])
    return dict(zip(card_ids, g.tolist(), strict=True))


def _month_end(y: int, m: int) -> date:
    return date(y, m, calendar.monthrange(y, m)[1])


def _min_due(closing: int, limit: int, past_due: int = 0) -> int:
    """Trả tối thiểu = max(25 USD, 5% dư nợ) + toàn bộ phần vượt hạn mức + khoản tối thiểu kỳ trước còn thiếu.

    Không vượt dư nợ cuối kỳ; dư nợ ≤ 0 thì không phải trả.
    """
    if closing <= 0:
        return 0
    base = max(MIN_PAYMENT_FLOOR * 100, round(MIN_PAYMENT_RATE * closing))
    return int(min(closing, base + max(0, closing - limit) + max(0, past_due)))


def _dpd(dpd_prev: int, min_due_prev: int, payments: int) -> int:
    """Số ngày quá hạn: về 0 khi đã trả đủ min_due kỳ trước (gồm cả nợ quá hạn), trả thiếu thì tăng 30."""
    if min_due_prev > 0 and payments < min_due_prev:
        return dpd_prev + 30
    return 0


def _delinquent_amount(rng, closing_prev: int, min_due_prev: int, cur_min_prev: int, in_arrears: bool) -> int:
    """Số tiền thẻ DELINQUENT trả cho sao kê kỳ trước (0 = bỏ kỳ)."""
    u = rng.random()
    if not in_arrears:
        if u < DELINQ_START_MISS:
            return 0
        hi = max(min_due_prev, int(0.5 * closing_prev))
        return int(rng.integers(min_due_prev, hi + 1))
    if u < DELINQ_CURE:
        return min_due_prev
    if u < DELINQ_CURE + DELINQ_PARTIAL:
        return min(cur_min_prev, min_due_prev)
    return 0


def build_billing(s1: pd.DataFrame, core: dict, groups: dict[str, str]):
    """Trả (statements, payments) — purchases tính trên S1 đã nâng số tiền cảnh báo, TRƯỚC khi bơm lỗi reject."""
    rng = np.random.default_rng([SEED, RNG_S4, 1])
    mp = core["_mapping"].set_index("cc_num")["card_id"]
    cents = (s1["amt_f"] * 100).round().astype("int64")
    ym = s1["txn_ts"].dt.year * 100 + s1["txn_ts"].dt.month
    purch = cents.groupby([s1["cc_num"].map(mp), ym]).sum()
    lim = core["credit_limit_history"].sort_values(["card_id", "valid_from"])
    lim_by_card = {c: g[["valid_from", "credit_limit"]].to_numpy() for c, g in lim.groupby("card_id")}

    st_rows, pay_rows = [], []
    end_ym = DATA_END.year * 100 + DATA_END.month
    for card_id in sorted(groups):
        p_card = purch.loc[card_id]
        start = int(p_card.index.min())
        y, m = divmod(start, 100)
        grp = groups[card_id]
        closing_prev, min_due_prev, cur_min_prev, dpd = 0, 0, 0, 0
        due_prev = None
        while y * 100 + m <= end_ym:
            ym_key = y * 100 + m
            st_date = _month_end(y, m)
            opening = closing_prev
            payments = 0
            # thanh toán cho sao kê kỳ trước, phát sinh trong (statement_date(m-1), due_date(m-1)]
            if closing_prev > 0 and due_prev is not None:
                amount, pdate = 0, None
                if grp == "TRANSACTOR":
                    amount = closing_prev
                    pdate = due_prev - timedelta(days=int(rng.integers(0, 11)))
                elif grp == "REVOLVER":
                    # trả 30–80% dư nợ, không dưới mức tối thiểu (đã gồm phần vượt hạn mức)
                    lo = max(min_due_prev, int(0.3 * closing_prev))
                    hi = max(lo, int(0.8 * closing_prev))
                    amount = int(rng.integers(lo, hi + 1))
                    pdate = due_prev - timedelta(days=int(rng.integers(0, 6)))
                else:
                    amount = _delinquent_amount(rng, closing_prev, min_due_prev, cur_min_prev, dpd > 0)
                    if amount > 0:
                        pdate = due_prev - timedelta(days=int(rng.integers(0, 4)))
                if amount > 0:
                    payments = amount
                    pay_rows.append({"card_id": card_id, "payment_date": pdate, "amount_cents": amount})
            missed = min_due_prev > 0 and payments < min_due_prev
            not_full = due_prev is not None and closing_prev > 0 and payments < closing_prev
            interest = int(round(MONTHLY_INTEREST * max(0, opening - payments))) if not_full else 0
            fees = int(LATE_FEE * 100) if missed else 0
            purchases = int(p_card.get(ym_key, 0))
            closing = opening + purchases + interest + fees - payments
            dpd = _dpd(dpd, min_due_prev, payments)
            past_due = max(0, min_due_prev - payments)
            # hạn mức hiệu lực tại statement_date
            arr = lim_by_card[card_id]
            ts_end = pd.Timestamp(st_date) + pd.Timedelta(hours=23, minutes=59, seconds=59)
            valid = [lv for vf, lv in arr if pd.Timestamp(vf) <= ts_end]
            credit_limit = valid[-1] if valid else arr[0][1]
            limit_cents = int(round(float(credit_limit) * 100))
            min_due = _min_due(closing, limit_cents, past_due)
            due = st_date + timedelta(days=STATEMENT_DUE_DAYS)
            st_rows.append({
                "statement_id": f"ST{card_id}{ym_key}", "card_id": card_id,
                "statement_date": st_date, "period_start": date(y, m, 1), "period_end": st_date,
                "due_date": due, "opening_balance_cents": opening, "purchases_cents": purchases,
                "payments_cents": payments, "interest_cents": interest, "fees_cents": fees,
                "closing_balance_cents": closing, "min_payment_cents": min_due,
                "credit_limit_cents": limit_cents, "days_past_due": dpd,
            })
            closing_prev, min_due_prev, due_prev = closing, min_due, due
            cur_min_prev = _min_due(closing, limit_cents)
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)

    st = pd.DataFrame(st_rows)
    pay = pd.DataFrame(pay_rows).sort_values(["payment_date", "card_id"], kind="stable").reset_index(drop=True)
    pay = pay[pay["payment_date"] <= DATA_END].reset_index(drop=True)
    pay.insert(0, "payment_id", [f"PM{i + 1:08d}" for i in range(len(pay))])
    pay["channel"] = rng.choice(["APP", "ATM", "BRANCH"], size=len(pay), p=[0.7, 0.2, 0.1])
    return st, pay


def write_billing(st: pd.DataFrame, pay: pd.DataFrame) -> dict[str, dict]:
    S4_DIR.mkdir(parents=True, exist_ok=True)
    for old in S4_DIR.glob("*.csv"):
        old.unlink()
    out = {}
    st_ym = pd.to_datetime(st["statement_date"]).dt.strftime("%Y%m")
    for ym, part in st.groupby(st_ym, sort=True):
        name = f"statements_{ym}.csv"
        part.sort_values("statement_id").to_csv(S4_DIR / name, index=False, lineterminator="\n")
        out[name] = {"rows": int(len(part)), "sha256": sha256_file(S4_DIR / name)}
    pay_ym = pd.to_datetime(pay["payment_date"]).dt.strftime("%Y%m")
    for ym, part in pay.groupby(pay_ym, sort=True):
        name = f"payments_{ym}.csv"
        part.to_csv(S4_DIR / name, index=False, lineterminator="\n")
        out[name] = {"rows": int(len(part)), "sha256": sha256_file(S4_DIR / name)}
    return out
