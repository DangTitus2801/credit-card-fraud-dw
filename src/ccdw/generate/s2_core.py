"""S2 – Core quản lý thẻ (OLTP mô phỏng): khách, thẻ, hạn mức, địa chỉ, nghề, hồ sơ tín dụng."""
import hashlib
from datetime import date, datetime, time, timedelta

import numpy as np
import pandas as pd

from ccdw.config import (
    DATA_END,
    JOB_CHANGE_RATE,
    LATE_S2_CARDS,
    LIMIT_INCREASE_RATE,
    MOVE_RATE,
    RNG_S2,
    SEED,
    TIER_MIN,
    TIER_NEXT,
    TIER_UPGRADE_RATE,
    env,
)

# Khóa thẻ tạm sau một hồ sơ gian lận được xác nhận: hiếm, và chọn quãng không có giao dịch S1
# để trạng thái trong kho không mâu thuẫn với dữ liệu giao dịch (S1 là nguồn thật, không sửa được).
BLOCK_RATE = 0.05
BLOCK_DAYS = 7
BLOCK_SEARCH_DAYS = 180


def pan_token(cc_num: str) -> str:
    """R3: sha256(TOKEN_SALT || PAN) hex chữ thường."""
    return hashlib.sha256((env("TOKEN_SALT") + cc_num).encode("utf-8")).hexdigest()


def pan_masked(cc_num: str) -> str:
    return cc_num[:6] + "*" * (len(cc_num) - 10) + cc_num[-4:]


def round_500(x: float) -> float:
    return float(round(x / 500.0) * 500)


def tier_of(income: float) -> str:
    if income < 40000:
        return "Classic"
    if income <= 90000:
        return "Gold"
    return "Platinum"


def _rand_date(rng, lo: date, hi: date) -> date:
    return lo + timedelta(days=int(rng.integers(0, (hi - lo).days + 1)))


def age_on(dob: date, day: date) -> int:
    """Tuổi theo năm tại `day` (chưa tới sinh nhật thì trừ 1)."""
    return day.year - dob.year - ((day.month, day.day) < (dob.month, dob.day))


def shift_years(d: date, years: int) -> date:
    """Lùi/tiến `years` năm; 29/02 rơi vào năm không nhuận thì lấy 28/02."""
    try:
        return d.replace(year=d.year + years)
    except ValueError:
        return d.replace(year=d.year + years, day=28)


def _at(d: date, hh: int = 0) -> datetime:
    return datetime.combine(d, time(hh))


def build_core(s1: pd.DataFrame, groups: dict[str, str]) -> dict[str, pd.DataFrame]:
    """Sinh các bảng src_core (trừ trạng thái thẻ – xem apply_card_status_events)."""
    rng = np.random.default_rng([SEED, RNG_S2])

    first = s1.groupby("cc_num", sort=False).head(1).set_index("cc_num")
    first_ts = s1.groupby("cc_num")["txn_ts"].min()
    holders = first.loc[:, ["first", "last", "gender", "street", "city", "state", "zip", "lat", "long",
                            "city_pop", "job", "dob"]].copy()
    holders["first_txn"] = first_ts.reindex(holders.index)
    holders = holders.reset_index().sort_values(["last", "first", "dob", "cc_num"], kind="stable")
    holders = holders.reset_index(drop=True)
    n = len(holders)
    holders["customer_id"] = [f"C{i + 1:06d}" for i in range(n)]
    holders["card_id"] = [f"K{i + 1:06d}" for i in range(n)]

    # chi tiêu tháng của thẻ → p90 làm cơ sở hạn mức
    month = s1["txn_ts"].dt.to_period("M")
    monthly = s1.groupby([s1["cc_num"], month])["amt_f"].sum()
    p90 = monthly.groupby(level=0).quantile(0.9)

    first_date = holders["first_txn"].dt.date
    issue_lag = rng.integers(30, 721, size=n)
    holders["issue_date"] = [d - timedelta(days=int(k)) for d, k in zip(first_date, issue_lag, strict=True)]

    # Hồ sơ S3 chỉ nhận khách đủ 18 tuổi tại ngày nộp (sớm nhất issue_date - 20 ngày). S1 không sửa được,
    # nên dời dob của S2 về trước mốc 18 tuổi; giữ issue_date để ràng buộc "giao dịch đầu sau phát hành" không đổi.
    rng_age = np.random.default_rng([SEED, RNG_S2, 11])
    for i, (dob_s, issued) in enumerate(zip(holders["dob"], holders["issue_date"], strict=True)):
        ref = issued - timedelta(days=20)
        dob = date.fromisoformat(dob_s)
        if age_on(dob, ref) >= 18:
            continue
        limit = shift_years(ref, -18)
        holders.at[i, "dob"] = (limit - timedelta(days=int(rng_age.integers(0, 730)))).isoformat()

    income = np.round(np.exp(rng.normal(np.log(55000), 0.5, size=n)) / 100.0) * 100.0
    holders["annual_income"] = income
    holders["card_tier"] = [tier_of(x) for x in income]
    mult = rng.uniform(2.5, 4.0, size=n)
    holders["initial_limit"] = [
        max(TIER_MIN[t], round_500(p90[c] * m))
        for t, c, m in zip(holders["card_tier"], holders["cc_num"], mult, strict=True)
    ]
    holders["created_at"] = [_at(d, 9) for d in holders["issue_date"]]

    # thẻ ghi nhận trễ → inferred member (chọn thẻ có giao dịch đầu từ ngày ≤ 25 để sao kê tháng đầu khớp được)
    new_2020 = holders.index[(holders["first_txn"].dt.year == 2020) & (holders["first_txn"].dt.day <= 25)]
    late = np.sort(rng.choice(new_2020.to_numpy(), size=LATE_S2_CARDS, replace=False))
    holders["is_late"] = False
    for i in late:
        lag = int(rng.integers(1, 4))
        holders.at[i, "created_at"] = _at(holders.at[i, "first_txn"].date() + timedelta(days=lag), 9)
        holders.at[i, "is_late"] = True

    # ---- địa chỉ (8% chuyển nhà một lần, sang địa chỉ của khách khác cùng bang) ----
    addr_cols = ["street", "city", "state", "zip", "lat", "long", "city_pop"]
    addr_rows = [{"customer_id": r.customer_id, **{c: getattr(r, c) for c in addr_cols},
                  "valid_from": r.created_at, "valid_to": None, "updated_at": r.created_at}
                 for r in holders.itertuples(index=False)]
    addr = pd.DataFrame(addr_rows)
    eligible = holders.index[holders["created_at"] < datetime(2019, 7, 1)]
    state_counts = holders["state"].value_counts()
    eligible = [i for i in eligible if state_counts[holders.at[i, "state"]] > 1]
    n_move = int(round(MOVE_RATE * n))
    movers = np.sort(rng.choice(np.array(eligible), size=n_move, replace=False))
    move_date = {}
    new_addr = []
    for i in movers:
        st = holders.at[i, "state"]
        others = holders.index[(holders["state"] == st) & (holders.index != i)].to_numpy()
        j = int(rng.choice(others))
        d = _at(_rand_date(rng, date(2019, 7, 1), date(2020, 10, 31)))
        cid = holders.at[i, "customer_id"]
        move_date[cid] = d
        new_addr.append({"customer_id": cid, **{c: holders.at[j, c] for c in addr_cols},
                         "valid_from": d, "valid_to": None, "updated_at": d})
    closed = addr["customer_id"].isin(move_date)
    addr.loc[closed, "valid_to"] = addr.loc[closed, "customer_id"].map(move_date)
    # dòng bị đóng cũng phải đổi updated_at, nếu không batch đóng SCD2 không bao giờ thấy nó
    addr.loc[closed, "updated_at"] = addr.loc[closed, "valid_to"]
    addr = pd.concat([addr, pd.DataFrame(new_addr)], ignore_index=True)
    addr = addr.sort_values(["customer_id", "valid_from"], kind="stable").reset_index(drop=True)

    # ---- nghề (3% đổi nghề một lần) ----
    jobs_all = np.array(sorted(holders["job"].unique()))
    job_rows = [{"customer_id": r.customer_id, "job": r.job, "valid_from": r.created_at,
                 "valid_to": None, "updated_at": r.created_at} for r in holders.itertuples(index=False)]
    job = pd.DataFrame(job_rows)
    eligible = holders.index[holders["created_at"] < datetime(2019, 4, 1)].to_numpy()
    changers = np.sort(rng.choice(eligible, size=int(round(JOB_CHANGE_RATE * n)), replace=False))
    job_change = {}
    new_job = []
    for i in changers:
        cur = holders.at[i, "job"]
        cand = jobs_all[jobs_all != cur]
        nj = str(rng.choice(cand))
        d = _at(_rand_date(rng, date(2019, 4, 1), date(2020, 11, 30)))
        cid = holders.at[i, "customer_id"]
        job_change[cid] = (nj, d)
        new_job.append({"customer_id": cid, "job": nj, "valid_from": d, "valid_to": None, "updated_at": d})
    closed = job["customer_id"].isin(job_change)
    job.loc[closed, "valid_to"] = job.loc[closed, "customer_id"].map({k: v[1] for k, v in job_change.items()})
    job.loc[closed, "updated_at"] = job.loc[closed, "valid_to"]
    job = pd.concat([job, pd.DataFrame(new_job)], ignore_index=True)
    job = job.sort_values(["customer_id", "valid_from"], kind="stable").reset_index(drop=True)

    # ---- customer ----
    cust = pd.DataFrame({
        "customer_id": holders["customer_id"],
        "full_name": holders["first"] + " " + holders["last"],
        "gender": holders["gender"].map({"M": "Nam", "F": "Nữ"}),
        "date_of_birth": holders["dob"],
        "job": [job_change.get(c, (j, None))[0] for c, j in zip(holders["customer_id"], holders["job"], strict=True)],
        "annual_income": holders["annual_income"],
        "created_at": holders["created_at"],
    })
    upd = []
    for c, ca in zip(cust["customer_id"], cust["created_at"], strict=True):
        cands = [ca]
        if c in move_date:
            cands.append(move_date[c])
        if c in job_change:
            cands.append(job_change[c][1])
        upd.append(max(cands))
    cust["updated_at"] = upd

    # ---- hạn mức: 25% tăng, 5% Classic/Gold lên hạng ----
    lim_rows = []
    n_inc = int(round(LIMIT_INCREASE_RATE * n))
    inc_set = set(rng.choice(n, size=n_inc, replace=False).tolist())
    up_cand = holders.index[holders["card_tier"].isin(["Classic", "Gold"])].to_numpy()
    up_set = set(rng.choice(up_cand, size=int(round(TIER_UPGRADE_RATE * len(up_cand))), replace=False).tolist())
    cur_limit, cur_tier = {}, {}
    for i, r in enumerate(holders.itertuples(index=False)):
        limit, tier = float(r.initial_limit), r.card_tier
        lim_rows.append({"card_id": r.card_id, "credit_limit": limit, "card_tier": tier,
                         "change_reason": "INITIAL", "valid_from": _at(r.issue_date),
                         "valid_to": None, "updated_at": r.created_at})
        events = []
        if i in inc_set:
            events.append(("INCREASE", _rand_date(rng, date(2019, 6, 1), date(2020, 9, 30)),
                           float(rng.uniform(0.2, 0.5))))
        if i in up_set:
            d = _rand_date(rng, date(2019, 6, 1), date(2020, 9, 30))
            while events and d == events[0][1]:
                d = _rand_date(rng, date(2019, 6, 1), date(2020, 9, 30))
            events.append(("TIER_UPGRADE", d, 0.0))
        events.sort(key=lambda e: e[1])
        for reason, d, pct in events:
            ts = _at(d)
            if ts <= r.created_at:          # thay đổi phải sau khi thẻ có trong core
                continue
            if reason == "INCREASE":
                limit = round_500(limit * (1 + pct))
            else:
                tier = TIER_NEXT.get(tier, tier)
                limit = max(limit * 1.3, TIER_MIN[tier])
                limit = float(round(limit, 2))
            lim_rows[-1]["valid_to"] = ts
            lim_rows[-1]["updated_at"] = ts          # dòng bị đóng phải vào đúng cửa sổ batch
            lim_rows.append({"card_id": r.card_id, "credit_limit": limit, "card_tier": tier,
                             "change_reason": reason, "valid_from": ts, "valid_to": None, "updated_at": ts})
        cur_limit[r.card_id], cur_tier[r.card_id] = limit, tier
    lim = pd.DataFrame(lim_rows)

    # ---- card ----
    card = pd.DataFrame({
        "card_id": holders["card_id"],
        "customer_id": holders["customer_id"],
        "pan_token": [pan_token(c) for c in holders["cc_num"]],
        "pan_masked": [pan_masked(c) for c in holders["cc_num"]],
        "card_tier": holders["card_id"].map(cur_tier),
        "credit_limit": holders["card_id"].map(cur_limit),
        "issue_date": holders["issue_date"],
        "status": "ACTIVE",
        "created_at": holders["created_at"],
        "updated_at": holders["created_at"],
    })
    upd_card = lim.groupby("card_id")["updated_at"].max()
    card["updated_at"] = card["card_id"].map(upd_card)

    # ---- hồ sơ tín dụng hằng tháng ----
    prof_rows = []
    end_month = date(DATA_END.year, DATA_END.month, 1)
    for r, inc in zip(holders.itertuples(index=False), income, strict=True):
        grp = groups[r.card_id]
        m = date(r.issue_date.year, r.issue_date.month, 1)
        score = float(np.clip(rng.normal(690, 60), 300, 850))
        year_factor = {}
        while m <= end_month:
            if m.year not in year_factor:
                year_factor[m.year] = 1 + rng.normal(0, 0.01)
            upd_ts = max(_at(m, 1), r.created_at)
            prof_rows.append({"customer_id": r.customer_id, "as_of_month": m,
                              "credit_score": int(round(score)),
                              "annual_income": round(float(inc) * year_factor[m.year], 2),
                              "updated_at": upd_ts})
            drift = -5.0 if grp == "DELINQUENT" else 0.0
            score = float(np.clip(score + rng.normal(0, 8) + drift, 300, 850))
            m = date(m.year + (m.month == 12), m.month % 12 + 1, 1)
    prof = pd.DataFrame(prof_rows)

    mapping = holders[["cc_num", "card_id", "customer_id", "issue_date", "created_at", "is_late"]].copy()
    return {"customer": cust, "customer_address_history": addr, "customer_job_history": job,
            "customer_credit_profile": prof, "card": card, "credit_limit_history": lim,
            "_mapping": mapping}


def _free_block_start(day: date, txn: np.ndarray | None) -> datetime | None:
    """Mốc bắt đầu khóa BLOCK_DAYS ngày không có giao dịch S1 nào của thẻ; None nếu không tìm được."""
    lo = _at(day + timedelta(days=1), 10)
    hi = min(datetime.combine(DATA_END, time(23, 59, 59)) - timedelta(days=BLOCK_DAYS),
             lo + timedelta(days=BLOCK_SEARCH_DAYS))
    if lo > hi:
        return None
    if txn is None or not len(txn):
        return lo
    start = lo
    while start <= hi:
        end = start + timedelta(days=BLOCK_DAYS)
        i = int(np.searchsorted(txn, np.datetime64(start), side="left"))
        if i == len(txn) or txn[i] >= np.datetime64(end):
            return start
        # nhảy tới ngày sau giao dịch cuối cùng còn nằm trong cửa sổ
        j = int(np.searchsorted(txn, np.datetime64(end), side="left"))
        start = _at(pd.Timestamp(txn[j - 1]).date() + timedelta(days=1), 10)
    return None


def apply_card_status_events(core: dict, cases: pd.DataFrame, s1: pd.DataFrame | None = None) -> None:
    """Khóa tạm một tỷ lệ nhỏ thẻ có hồ sơ gian lận được xác nhận, chọn quãng không có giao dịch S1."""
    rng = np.random.default_rng([SEED, RNG_S2, 3])
    mp = core["_mapping"].set_index("cc_num")["card_id"]
    conf = cases[cases["resolution"] == "CONFIRMED_FRAUD"].copy()
    conf["card_id"] = conf["cc_num"].map(mp)
    first = conf.sort_values(["resolved_date", "case_id"]).groupby("card_id").head(1)
    first = first.sort_values("card_id", kind="stable")
    cards = first["card_id"].to_numpy()
    picked = set(np.sort(rng.choice(cards, size=int(round(BLOCK_RATE * len(cards))), replace=False)).tolist())
    txn_of = {}
    if s1 is not None:
        tmp = s1[["cc_num", "txn_ts"]].assign(card_id=s1["cc_num"].map(mp))
        txn_of = {cid: np.sort(g["txn_ts"].to_numpy()) for cid, g in tmp.groupby("card_id")}
    ev = []
    for r in first[first["card_id"].isin(picked)].itertuples(index=False):
        blocked = _free_block_start(r.resolved_date, txn_of.get(r.card_id))
        if blocked is None:
            continue
        ev.append({"card_id": r.card_id, "status": "BLOCKED", "changed_at": blocked})
        ev.append({"card_id": r.card_id, "status": "ACTIVE", "changed_at": blocked + timedelta(days=BLOCK_DAYS)})
    events = pd.DataFrame(ev, columns=["card_id", "status", "changed_at"]).sort_values(
        ["changed_at", "card_id", "status"]).reset_index(drop=True)
    core["card_status_event"] = events
    card = core["card"]
    last = events.sort_values("changed_at").groupby("card_id").tail(1).set_index("card_id")
    has = card["card_id"].isin(last.index)
    card.loc[has, "status"] = card.loc[has, "card_id"].map(last["status"])
    card.loc[has, "updated_at"] = [max(a, b) for a, b in zip(card.loc[has, "updated_at"],
                                                              card.loc[has, "card_id"].map(last["changed_at"]),
                                                              strict=True)]
