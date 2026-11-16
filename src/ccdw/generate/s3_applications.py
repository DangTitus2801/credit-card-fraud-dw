"""S3 – Hồ sơ mở thẻ: file Excel, mỗi dòng một hồ sơ với 4 mốc nộp → duyệt → phát hành → kích hoạt.

Hồ sơ được duyệt neo vào thẻ thật của S2 (ngày phát hành = card.issue_date, hạn mức duyệt = hạn mức INITIAL).
Hồ sơ bị từ chối gồm khách đã có thẻ nộp thêm và người lạ (tên ghép ngẫu nhiên từ khách hiện có).
Định dạng khác S1/S2 có chủ đích: giới tính 1/0 (R4), ngày là chuỗi dd/mm/yyyy (R5).
"""
import re
import zipfile
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from ccdw.config import DATA_END, RNG_S3, S3_BAD_DATE_ROWS, S3_FILE, S3_REJECT_EXISTING_SHARE, S3_REJECT_RATIO, SEED
from ccdw.generate.s1_auth import sha256_file
from ccdw.generate.s2_core import round_500, shift_years

COLUMNS = ["application_no", "applicant_name", "gender", "date_of_birth", "submitted_date", "decision_date",
           "decision", "issued_date", "activated_date", "requested_limit", "approved_limit", "channel", "card_id"]
SHEET = "applications"
REJECT_LAST_SUBMIT = date(2020, 12, 15)
# giờ cố định cho metadata và entry zip: file Excel phải giống nhau từng byte giữa các lần sinh
FIXED_TS = datetime(2020, 12, 31, 0, 0, 0)
ZIP_TS = (1980, 1, 1, 0, 0, 0)
_FIXED_XML = FIXED_TS.strftime("%Y-%m-%dT%H:%M:%SZ").encode()
_CORE_TIME_RE = re.compile(rb"(<dcterms:(?:created|modified)[^>]*>)[^<]*(</dcterms:(?:created|modified)>)")


def _days(rng, lo: int, hi: int) -> timedelta:
    return timedelta(days=int(rng.integers(lo, hi + 1)))


def _dmy(d) -> str:
    return "" if d is None or pd.isna(d) else d.strftime("%d/%m/%Y")


def build_applications(s1: pd.DataFrame, core: dict) -> tuple[pd.DataFrame, list[dict], dict]:
    """Trả (bảng hồ sơ đúng thứ tự file, danh sách dòng bị bơm lỗi, thống kê)."""
    rng = np.random.default_rng([SEED, RNG_S3])
    cust = core["customer"].set_index("customer_id")
    card = core["card"]
    initial = core["credit_limit_history"].query("change_reason == 'INITIAL'").set_index("card_id")["credit_limit"]
    names = s1.groupby("cc_num", sort=False).head(1).set_index("cc_num")[["first", "last"]]
    mp = core["_mapping"].set_index("card_id")["cc_num"]

    rows = []
    # ---- hồ sơ được duyệt: một hồ sơ cho mỗi thẻ ----
    for r in card.itertuples(index=False):
        c = cust.loc[r.customer_id]
        issued = r.issue_date
        decision = issued - _days(rng, 2, 7)
        submitted = decision - _days(rng, 1, 7)
        approved = float(initial[r.card_id])
        rows.append({
            "applicant_name": c["full_name"], "gender": 1 if c["gender"] == "Nam" else 0,
            "dob": c["date_of_birth"], "submitted": submitted, "decision_date": decision, "decision": "APPROVED",
            "issued": issued, "activated": issued + _days(rng, 0, 20),
            "requested_limit": max(approved, round_500(approved * rng.uniform(1.0, 1.6))),
            "approved_limit": approved, "card_id": r.card_id, "kind": "approved",
        })

    # ---- hồ sơ bị từ chối ----
    n_rej = int(round(S3_REJECT_RATIO * len(card)))
    n_existing = int(round(S3_REJECT_EXISTING_SHARE * n_rej))
    eligible = cust[cust["created_at"].dt.date < REJECT_LAST_SUBMIT - timedelta(days=60)]
    for cid in np.sort(rng.choice(eligible.index.to_numpy(), size=n_existing, replace=False)):
        c = cust.loc[cid]
        lo = c["created_at"].date() + timedelta(days=30)
        submitted = lo + _days(rng, 0, (REJECT_LAST_SUBMIT - lo).days)
        rows.append(_rejected(rng, c["full_name"], 1 if c["gender"] == "Nam" else 0, c["date_of_birth"],
                              submitted, "rejected_existing"))
    existing_names = set(cust["full_name"])
    pool = names.reset_index(drop=True)
    gender_of = dict(zip(card["card_id"].map(mp), cust.loc[card["customer_id"], "gender"].to_numpy(), strict=True))
    first_gender = {f: gender_of[cc] for cc, f in zip(names.index, names["first"], strict=True)}
    made = 0
    while made < n_rej - n_existing:
        f = pool["first"].iloc[int(rng.integers(len(pool)))]
        last = pool["last"].iloc[int(rng.integers(len(pool)))]
        full = f"{f} {last}"
        if full in existing_names:
            continue
        existing_names.add(full)
        submitted = date(2017, 1, 1) + _days(rng, 0, (REJECT_LAST_SUBMIT - date(2017, 1, 1)).days)
        # người lạ phải đủ 18 tuổi tại ngày nộp; chặn trên đồng thời bởi 2002-12-31 như dữ liệu gốc
        latest_dob = min(date(2002, 12, 31), shift_years(submitted, -18))
        dob = date(1940, 1, 1) + _days(rng, 0, (latest_dob - date(1940, 1, 1)).days)
        rows.append(_rejected(rng, full, 1 if first_gender[f] == "Nam" else 0, dob.isoformat(), submitted,
                              "rejected_new"))
        made += 1

    df = pd.DataFrame(rows).sort_values(["submitted", "applicant_name"], kind="stable").reset_index(drop=True)
    df["application_no"] = [f"APP{i + 1:07d}" for i in range(len(df))]
    df["channel"] = rng.choice(["Online", "Branch"], size=len(df), p=[0.6, 0.4])
    out = pd.DataFrame({
        "application_no": df["application_no"],
        "applicant_name": df["applicant_name"],
        "gender": df["gender"].astype(int),
        "date_of_birth": [date.fromisoformat(d).strftime("%d/%m/%Y") for d in df["dob"]],
        "submitted_date": [_dmy(d) for d in df["submitted"]],
        "decision_date": [_dmy(d) for d in df["decision_date"]],
        "decision": df["decision"],
        "issued_date": [_dmy(d) for d in df["issued"]],
        "activated_date": [_dmy(d) for d in df["activated"]],
        "requested_limit": df["requested_limit"].astype(int),
        "approved_limit": [None if pd.isna(x) else int(x) for x in df["approved_limit"]],
        "channel": df["channel"],
        "card_id": df["card_id"].fillna(""),
    })

    # ---- bơm lỗi: ngày nộp sai định dạng ở hồ sơ bị từ chối của người lạ (không ảnh hưởng thẻ nào) ----
    cand = df.index[df["kind"] == "rejected_new"].to_numpy()
    bad = np.sort(rng.choice(cand, size=S3_BAD_DATE_ROWS, replace=False))
    injected = []
    for k, i in enumerate(bad):
        d = df.at[i, "submitted"]
        if k % 2 == 0:
            out.at[i, "submitted_date"], etype = f"31/02/{d.year}", "invalid_date"
        else:
            out.at[i, "submitted_date"], etype = d.isoformat(), "wrong_date_format"
        injected.append({"file": S3_FILE.name, "source_row_no": int(i) + 1, "error_type": etype,
                         "rule_code": "DQ09", "action": "reject", "application_no": out.at[i, "application_no"]})
    stats = {"approved": int((df["kind"] == "approved").sum()),
             "rejected_existing": int((df["kind"] == "rejected_existing").sum()),
             "rejected_new": int((df["kind"] == "rejected_new").sum())}
    return out[COLUMNS], injected, stats


def _rejected(rng, name: str, gender: int, dob: str, submitted: date, kind: str) -> dict:
    decision = min(submitted + _days(rng, 1, 7), DATA_END)
    return {"applicant_name": name, "gender": gender, "dob": dob, "submitted": submitted,
            "decision_date": decision, "decision": "REJECTED", "issued": None, "activated": None,
            "requested_limit": round_500(rng.uniform(1000, 25000)), "approved_limit": None, "card_id": None,
            "kind": kind}


def _normalize_zip(path) -> None:
    """Chuẩn hóa xlsx: giờ trong docProps và thời điểm entry zip (openpyxl lấy giờ hệ thống)."""
    with zipfile.ZipFile(path) as src:
        entries = [(info, src.read(info.filename)) for info in src.infolist()]
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as dst:
        for info, raw in entries:
            # save_workbook luôn đặt modified = now(); ép cả created/modified về mốc cố định
            data = _CORE_TIME_RE.sub(rb"\g<1>" + _FIXED_XML + rb"\g<2>", raw) \
                if info.filename == "docProps/core.xml" else raw
            fixed = zipfile.ZipInfo(info.filename, date_time=ZIP_TS)
            fixed.compress_type = zipfile.ZIP_DEFLATED
            fixed.create_system = info.create_system
            fixed.external_attr = info.external_attr
            dst.writestr(fixed, data)


def write_applications(df: pd.DataFrame) -> dict[str, dict]:
    S3_FILE.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(S3_FILE, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name=SHEET, index=False)
        props = writer.book.properties
        props.created = props.modified = FIXED_TS
        props.creator = props.lastModifiedBy = "ccdw"
    _normalize_zip(S3_FILE)
    return {S3_FILE.name: {"rows": int(len(df)), "sha256": sha256_file(S3_FILE)}}
