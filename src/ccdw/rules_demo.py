"""Minh chứng quy tắc tích hợp trước/sau và kết quả truy vấn mẫu → docs/results/.

- rules_before_after.md: dòng gốc trong file nguồn (trước) đặt cạnh dòng tương ứng trong kho (sau) cho R1–R9.
- sample_queries.md: chạy mọi file sql/queries/*.sql (role admin vì q_r4 đọc src_core) và ghi 10 dòng đầu.
PAN gốc không bao giờ được in ra: cột "trước" của R3 chỉ hiện độ dài và 4 số cuối, không in card_token.
"""
import pandas as pd

from ccdw.config import RESULTS_DIR, S1_DIR, S3_FILE, S4_DIR, SQL_DIR, env
from ccdw.db import connect, read_df
from ccdw.etl import conform

DEMO_DAY = "20200315"


def _md(df: pd.DataFrame) -> str:
    if df.empty:
        return "_(không có dòng)_"
    cols = list(df.columns)
    lines = ["| " + " | ".join(map(str, cols)) + " |", "|" + "---|" * len(cols)]
    lines += ["| " + " | ".join("" if pd.isna(v) else str(v).replace("|", "/") for v in r) + " |"
              for r in df.itertuples(index=False)]
    return "\n".join(lines)


def _split_statements(sql: str) -> list[str]:
    body = "\n".join(ln for ln in sql.splitlines() if not ln.strip().startswith("--"))
    return [s.strip() for s in body.split(";") if s.strip()]


def before_after(conn) -> list[str]:
    raw = pd.read_csv(S1_DIR / f"txn_{DEMO_DAY}.csv", dtype=str, keep_default_na=False).head(40)
    tns = raw["trans_num"].tolist()
    dw = read_df(conn, """
        SELECT f.trans_num, f.txn_ts, f.amount_usd, f.distance_km, f.source_row_id, m.merchant_name, m.merchant_code,
               c.card_token, c.pan_masked, c.brand, cu.gender, cu.customer_id, k.category_group_vi, k.channel_vi
        FROM dw.fact_card_transaction f JOIN dw.dim_merchant m ON m.merchant_key = f.merchant_key
        JOIN dw.dim_card c ON c.card_key = f.card_key JOIN dw.dim_customer cu ON cu.customer_key = f.customer_key
        JOIN dw.dim_category k ON k.category_key = f.category_key
        WHERE f.trans_num = ANY(%s)""", (tns,))
    j = raw.merge(dw, on="trans_num")
    fr = j[j["merchant"].str.startswith("fraud_")].head(2)
    j = pd.concat([fr, j[~j.index.isin(fr.index)]]).head(5)
    salt = env("TOKEN_SALT")
    out = [f"## Dòng S1 gốc (file `txn_{DEMO_DAY}.csv`) và dòng trong kho", ""]

    r1 = pd.DataFrame({
        "trans_num": j["trans_num"].str[:10] + "…",
        "trước: trans_date_trans_time": j["trans_date_trans_time"], "trước: unix_time": j["unix_time"],
        "unix_time + 7 năm": [str(conform.r1_txn_ts(t)) if conform.r1_unix_consistent(t, int(u)) else "LỆCH"
                              for t, u in zip(j["trans_date_trans_time"], j["unix_time"], strict=True)],
        "sau: txn_ts": j["txn_ts"].astype(str)})
    out += ["### R1 – thời điểm", "", _md(r1), ""]
    r2 = pd.DataFrame({"trước: merchant": j["merchant"], "sau: merchant_name": j["merchant_name"],
                       "sau: merchant_code": j["merchant_code"]})
    out += ["### R2 – tiền tố `fraud_` (rò rỉ nhãn)", "", _md(r2), ""]
    r3 = pd.DataFrame({
        "trước: cc_num": [f"{len(p)} chữ số, …{p[-4:]}" for p in j["cc_num"]],
        "sau: pan_masked": j["pan_masked"], "sau: brand": j["brand"],
        "sau: độ dài card_token": j["card_token"].str.strip().str.len(),
        "sha256(salt‖cc_num) khớp": [conform.r3_token(p, salt) == t.strip()
                                     for p, t in zip(j["cc_num"], j["card_token"], strict=True)]})
    out += ["### R3 – số thẻ (không lưu số thẻ đầy đủ)", "", _md(r3), ""]
    s2 = read_df(conn, "SELECT customer_id, gender AS s2_gender FROM src_core.customer WHERE customer_id = ANY(%s)",
                 (j["customer_id"].tolist(),))
    j = j.merge(s2, on="customer_id", how="left")
    r4 = pd.DataFrame({"customer_id": j["customer_id"], "S1 gender (chỉ tham khảo)": j["gender_x"],
                       "trước: S2 gender": j["s2_gender"], "sau: dim_customer.gender": j["gender_y"]})
    out += ["### R4 + R8 – giới tính, nguồn chuẩn S2", "", _md(r4), ""]
    r7 = pd.DataFrame({"trước: category": j["category"], "sau: nhóm": j["category_group_vi"],
                       "sau: kênh": j["channel_vi"], "trước: amt": j["amt"], "sau: amount_usd": j["amount_usd"]})
    out += ["### R6/R7 – ngành hàng, tiền", "", _md(r7), ""]
    r9 = pd.DataFrame({
        "lat, long (chủ thẻ S1)": j["lat"] + ", " + j["long"],
        "merch_lat, merch_long": j["merch_lat"] + ", " + j["merch_long"],
        "haversine Python": [round(conform.r9_haversine(float(a), float(b), float(c), float(d)), 2)
                             for a, b, c, d in zip(j["lat"], j["long"], j["merch_lat"], j["merch_long"], strict=True)],
        "sau: distance_km": j["distance_km"]})
    out += ["### R9 – khoảng cách", "", _md(r9), ""]

    st = pd.read_csv(S4_DIR / "statements_202003.csv", dtype=str).head(3)
    st_dw = read_df(conn, """SELECT s.source_row_id, s.purchase_amount, s.closing_balance, s.credit_limit
                             FROM dw.fact_statement_monthly s WHERE s.source_row_id = ANY(%s)""",
                    ([f"statements_202003.csv:{i}" for i in range(1, 4)],))
    r6 = pd.DataFrame({"statement_id": st["statement_id"], "trước: purchases_cents": st["purchases_cents"],
                       "trước: closing_balance_cents": st["closing_balance_cents"],
                       "trước: credit_limit_cents": st["credit_limit_cents"]})
    out += ["### R6 – tiền cents (S4) → USD numeric(14,2)", "", _md(r6), "", _md(st_dw), ""]

    s3 = pd.read_excel(S3_FILE, dtype=str, keep_default_na=False)
    s3 = pd.concat([s3[s3["decision"] == "APPROVED"].head(3), s3[s3["decision"] == "REJECTED"].head(2)])
    s3_dw = read_df(conn, """SELECT application_no, submitted_date_key, decision_date_key, issued_date_key,
                                    applicant_gender, applicant_age, application_status
                             FROM dw.fact_card_application WHERE application_no = ANY(%s)""",
                    (s3["application_no"].tolist(),))
    j3 = s3.merge(s3_dw, on="application_no")
    r45 = pd.DataFrame({
        "application_no": j3["application_no"],
        "trước: gender": j3["gender"], "sau: applicant_gender": j3["applicant_gender"],
        "trước: submitted_date": j3["submitted_date"], "sau: submitted_date_key": j3["submitted_date_key"],
        "trước: issued_date": j3["issued_date"].replace("", "(trống)"), "sau: issued_date_key": j3["issued_date_key"],
        "sau: application_status": j3["application_status"]})
    out += ["### R4 + R5 – hồ sơ mở thẻ S3 (giới tính 1/0, ngày dd/mm/yyyy)", "", _md(r45), "",
            "Mốc chưa xảy ra lưu `-1` (dòng 'Chưa có' của dim_date).", ""]
    return out


def export_queries() -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    with connect("admin") as conn:
        ba = before_after(conn)
        (RESULTS_DIR / "rules_before_after.md").write_text(
            "# Quy tắc tích hợp – trước/sau\n\nSinh bởi `python -m ccdw queries`. Cột *trước* đọc trực tiếp "
            "từ file nguồn đã sinh; cột *sau* đọc từ kho. Truy vấn phía kho: `sql/queries/q_r*.sql`.\n\n"
            + "\n".join(ba), encoding="utf-8", newline="\n")
        out = ["# Kết quả truy vấn mẫu", "", "Sinh bởi `python -m ccdw queries` (10 dòng đầu mỗi câu).", ""]
        for p in sorted((SQL_DIR / "queries").glob("*.sql")):
            text = p.read_text(encoding="utf-8")
            title = next((ln.strip("- ").strip() for ln in text.splitlines() if ln.startswith("--")), p.stem)
            out += [f"## `{p.name}`", "", title, ""]
            for stmt in _split_statements(text):
                try:
                    df = read_df(conn, stmt)
                    out += ["```sql", stmt, "```", "", _md(df.head(10)), ""]
                except Exception as e:
                    conn.rollback()
                    out += ["```sql", stmt, "```", "", f"**LỖI**: {e}", ""]
        (RESULTS_DIR / "sample_queries.md").write_text("\n".join(out), encoding="utf-8", newline="\n")
    print("[queries] → docs/results/rules_before_after.md, docs/results/sample_queries.md")
