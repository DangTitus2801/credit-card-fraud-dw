"""Kiểm thử đơn vị không cần CSDL cho bộ sinh S2/S3: tuổi, SCD2, cửa sổ khóa thẻ, Excel tất định."""
import zipfile
from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from ccdw.generate import s2_core, s3_applications

N_EARLY, N_2020 = 60, 60
N = N_EARLY + N_2020


def _sample_s1() -> pd.DataFrame:
    """S1 giả: 60 thẻ có giao dịch đầu 2019-03, 60 thẻ 2020-01 (đủ cho LATE_S2_CARDS)."""
    rows = []
    for k in range(N):
        cc = f"{4_000_000_000_000_000 + k:016d}"
        # hai khách dưới 18 tuổi tại thời điểm phát hành để kiểm tra việc dời dob
        dob = "2010-05-05" if k in (0, N_EARLY) else "1985-04-04"
        first_day = pd.Timestamp("2019-03-01 10:00:00") if k < N_EARLY else pd.Timestamp("2020-01-02 10:00:00")
        for j in range(2):
            rows.extend([{
                "cc_num": cc, "txn_ts": first_day + pd.Timedelta(days=j, minutes=k), "amt_f": 10.0 + k,
                "first": f"F{k}", "last": f"L{k:03d}", "gender": "M" if k % 2 else "F",
                "street": f"{k} Main St", "city": "Austin", "state": "TX", "zip": "73301",
                "lat": 30.27, "long": -97.74, "city_pop": 950000, "job": f"Job{k % 5}", "dob": dob,
            }])
    return pd.DataFrame(rows)


def _groups() -> dict[str, str]:
    return {f"K{i + 1:06d}": "CLEAN" for i in range(N)}


@pytest.fixture()
def built() -> tuple[pd.DataFrame, dict]:
    s1 = _sample_s1()
    return s1, s2_core.build_core(s1, _groups())


def test_s2_customers_are_adult_at_issue(built):
    _, core = built
    cust = core["customer"].set_index("customer_id")
    for r in core["card"].itertuples(index=False):
        dob = date.fromisoformat(cust.loc[r.customer_id, "date_of_birth"])
        assert s2_core.age_on(dob, r.issue_date - timedelta(days=20)) >= 18


def test_closed_scd2_rows_update_updated_at(built):
    _, core = built
    for name in ("customer_address_history", "customer_job_history", "credit_limit_history"):
        h = core[name]
        closed = h[h["valid_to"].notna()]
        assert len(closed) > 0, f"{name}: không có dòng SCD2 bị đóng"
        assert (closed["updated_at"] == closed["valid_to"]).all(), name


def test_blocked_window_has_no_s1_transaction(built):
    s1, core = built
    cards = core["_mapping"].sort_values("card_id").head(40)
    cases = pd.DataFrame({
        "case_id": [f"CASE{i:03d}" for i in range(len(cards))],
        "cc_num": cards["cc_num"].to_numpy(),
        "resolved_date": [date(2020, 6, 1)] * len(cards),
        "resolution": ["CONFIRMED_FRAUD"] * len(cards),
    })
    s2_core.apply_card_status_events(core, cases, s1)

    events = core["card_status_event"]
    blocks = events[events["status"] == "BLOCKED"]
    assert len(blocks) == int(round(s2_core.BLOCK_RATE * len(cards)))
    txn = s1[["cc_num", "txn_ts"]].merge(core["_mapping"][["cc_num", "card_id"]], on="cc_num")
    for b in blocks.itertuples(index=False):
        end = b.changed_at + timedelta(days=s2_core.BLOCK_DAYS)
        inside = txn[(txn["card_id"] == b.card_id) & (txn["txn_ts"] >= b.changed_at) & (txn["txn_ts"] < end)]
        assert inside.empty, f"{b.card_id} vẫn có giao dịch trong cửa sổ khóa"
    # sau cửa sổ khóa thẻ phải trở lại ACTIVE
    status = core["card"].set_index("card_id")["status"]
    assert all(status[c] == "ACTIVE" for c in blocks["card_id"])


def test_s3_applicants_are_adult(built):
    s1, core = built
    out, injected, _ = s3_applications.build_applications(s1, core)
    bad_rows = {e["source_row_no"] - 1 for e in injected}
    for i, r in enumerate(out.itertuples(index=False)):
        if i in bad_rows:
            continue
        dob = datetime.strptime(r.date_of_birth, "%d/%m/%Y").date()
        submitted = datetime.strptime(r.submitted_date, "%d/%m/%Y").date()
        assert s2_core.age_on(dob, submitted) >= 18, r.application_no


def test_s3_build_and_excel_are_deterministic(built, tmp_path, monkeypatch):
    s1, core = built
    out1, _, _ = s3_applications.build_applications(s1, core)
    out2, _, _ = s3_applications.build_applications(s1, core)
    assert out1.equals(out2)

    path = tmp_path / "s3.xlsx"
    monkeypatch.setattr(s3_applications, "S3_FILE", path)
    sha1 = s3_applications.write_applications(out1)["s3.xlsx"]["sha256"]
    sha2 = s3_applications.write_applications(out1)["s3.xlsx"]["sha256"]
    assert sha1 == sha2

    with zipfile.ZipFile(path) as z:
        assert {info.date_time for info in z.infolist()} == {s3_applications.ZIP_TS}
        props = z.read("docProps/core.xml").decode("utf-8")
        fixed = s3_applications.FIXED_TS.strftime("%Y-%m-%dT%H:%M:%SZ")
        assert f"<dcterms:created xsi:type=\"dcterms:W3CDTF\">{fixed}</dcterms:created>" in props
        assert f"<dcterms:modified xsi:type=\"dcterms:W3CDTF\">{fixed}</dcterms:modified>" in props
