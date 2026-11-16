"""Lệnh generate: sinh S1–S5 theo đúng thứ tự phụ thuộc, nạp src_core, ghi manifest."""
import json
import time

import pandas as pd

from ccdw.config import GEN_DIR, MANIFEST, SEED
from ccdw.db import connect, copy_df
from ccdw.generate import inject_errors, s1_auth, s2_core, s3_applications, s4_billing, s5_disputes

SRC_TABLES = {
    "customer": ["customer_id", "full_name", "gender", "date_of_birth", "job", "annual_income",
                 "created_at", "updated_at"],
    "customer_address_history": ["customer_id", "street", "city", "state", "zip", "lat", "long", "city_pop",
                                 "valid_from", "valid_to", "updated_at"],
    "customer_job_history": ["customer_id", "job", "valid_from", "valid_to", "updated_at"],
    "customer_credit_profile": ["customer_id", "as_of_month", "credit_score", "annual_income", "updated_at"],
    "card": ["card_id", "customer_id", "pan_token", "pan_masked", "card_tier", "credit_limit", "issue_date",
             "status", "created_at", "updated_at"],
    "card_status_event": ["card_id", "status", "changed_at"],
    "credit_limit_history": ["card_id", "credit_limit", "card_tier", "change_reason", "valid_from", "valid_to",
                             "updated_at"],
}


def _step(msg, t0):
    print(f"[generate] {msg} ({time.perf_counter() - t0:.1f}s)", flush=True)


def load_src_core(core: dict) -> dict[str, int]:
    counts = {}
    with connect("admin") as conn:
        with conn.cursor() as cur:
            cur.execute("TRUNCATE " + ", ".join(f"src_core.{t}" for t in SRC_TABLES) + " RESTART IDENTITY CASCADE")
        for t in ["customer", "customer_address_history", "customer_job_history", "customer_credit_profile",
                  "card", "card_status_event", "credit_limit_history"]:
            counts[t] = copy_df(conn, core[t], f"src_core.{t}", SRC_TABLES[t])
        conn.commit()
    return counts


def run_generate() -> None:
    t0 = time.perf_counter()
    GEN_DIR.mkdir(parents=True, exist_ok=True)
    s1 = s1_auth.read_raw()
    labels = s1_auth.labels_of(s1)
    _step(f"S1 đọc {len(s1):,} dòng raw", t0)

    card_ids = [f"K{i + 1:06d}" for i in range(s1["cc_num"].nunique())]
    groups = s4_billing.assign_groups(card_ids)
    core = s2_core.build_core(s1, groups)
    _step(f"S2 {len(core['customer'])} khách, {len(core['credit_limit_history'])} dòng hạn mức", t0)

    # nâng vài giao dịch sạch lên > 50.000 USD TRƯỚC khi sinh S4: dòng vẫn được nạp kho (chỉ cảnh báo DQ02)
    # nên sao kê phải tính cả các giao dịch này để đối soát DQ07 không lệch
    card_of = dict(zip(core["_mapping"]["cc_num"], core["_mapping"]["card_id"], strict=True))
    s1 = inject_errors.inflate_amounts(s1, card_of, groups)
    _step(f"S1 nâng {inject_errors.LARGE_AMOUNT_ROWS} giao dịch > 50.000 USD (cảnh báo DQ02)", t0)

    st, pay = s4_billing.build_billing(s1, core, groups)
    files = s4_billing.write_billing(st, pay)
    _step(f"S4 {len(st):,} sao kê, {len(pay):,} thanh toán", t0)

    cases = s5_disputes.build_cases(labels)
    ev = s5_disputes.build_events(cases)
    files.update(s5_disputes.write_events(ev))
    _step(f"S5 {len(cases):,} hồ sơ, {len(ev):,} sự kiện", t0)

    s2_core.apply_card_status_events(core, cases, s1)
    counts = load_src_core(core)
    _step(f"S2 nạp src_core {counts}", t0)

    s1_bad, injected = inject_errors.inject(s1, card_of)
    s1_files = s1_auth.write_daily_files(s1_bad)
    _step(f"S1 ghi {len(s1_files)} file ngày, bơm {len(injected)} dòng lỗi", t0)

    apps, s3_injected, s3_stats = s3_applications.build_applications(s1, core)
    files.update(s3_applications.write_applications(apps))
    _step(f"S3 {len(apps):,} hồ sơ mở thẻ {s3_stats}, bơm {len(s3_injected)} dòng lỗi", t0)

    late = core["_mapping"][core["_mapping"]["is_late"]]
    manifest = {
        "seed": SEED,
        "s1_raw_rows": int(len(s1)),
        "s1_rows_written": int(sum(v["rows"] for v in s1_files.values())),
        "s1_files": s1_files,
        "other_files": files,
        "src_core_rows": counts,
        "late_s2_cards": late["card_id"].tolist(),
        "movers": sorted(core["customer_address_history"].loc[
            core["customer_address_history"].duplicated("customer_id", keep=False), "customer_id"].unique().tolist()),
        "n_cases": int(len(cases)),
        "n_confirmed_cases": int((cases["resolution"] == "CONFIRMED_FRAUD").sum()),
        "injected_errors": injected,
        "injected_summary": pd.Series([e["error_type"] for e in injected]).value_counts().to_dict(),
        "s3_applications": s3_stats,
        "s3_injected_errors": s3_injected,
    }
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    _step(f"ghi manifest {MANIFEST.name}", t0)
