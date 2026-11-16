"""Trang 6 – Vận hành ETL & chất lượng: lịch sử batch, lỗi theo luật, warning DQ07, từ điển dữ liệu."""
import pandas as pd
import plotly.express as px
import streamlit as st

import lib

lib.header("Vận hành ETL & chất lượng dữ liệu",
           "Các batch nạp kho chạy có ổn không, tốn thời gian ở bước nào, bao nhiêu dòng bị loại và vì sao. Cuối "
           "trang có từ điển dữ liệu để tra nghĩa từng cột.")

b = lib.q("""
    SELECT batch_id, batch_type, business_date_from, business_date_to, status, started_at,
           extract(epoch FROM finished_at - started_at) AS seconds,
           (rows_extracted->>'s1')::int AS s1_rows, (rows_loaded->>'fact_card_transaction')::int AS loaded,
           rows_rejected, error_message
    FROM audit.etl_batch_log ORDER BY batch_id""")
ok = b[b["status"] == "SUCCESS"]
if b.empty:
    st.info("Chưa có batch nào trong audit.etl_batch_log. Chạy `python -m ccdw run-all` để nạp kho.")
    st.stop()
lib.band([
    {"label": "Batch thành công", "value": f"{len(ok):,}", "sub": f"trên {len(b):,} lần chạy"},
    {"label": "Batch lỗi / bị thay thế",
     "value": f"{(b['status'] == 'FAILED').sum()} / {(b['status'] == 'SUPERSEDED').sum()}"},
    {"label": "Tổng thời gian chạy", "value": f"{ok['seconds'].sum() / 60:,.1f} phút",
     "sub": "các batch thành công"},
    {"label": "Dòng bị loại", "value": f"{int(ok['rows_rejected'].fillna(0).sum()):,}", "sub": "nguồn S1 và S3"},
], period=("Ngày nghiệp vụ", f"{pd.to_datetime(b['business_date_from']).min():%m/%Y} – "
                              f"{pd.to_datetime(b['business_date_to']).max():%m/%Y}", None))

lib.section("Thời gian chạy", "Mỗi chấm là một batch thành công, đặt theo ngày nghiệp vụ đầu tiên của batch.")
TYPE_COLOR = {"HISTORY_MONTH": lib.BLUE, "DAILY": lib.ORANGE, "S5_TAIL": lib.AQUA, "REBUILD_MART": lib.YELLOW}
fig = px.scatter(ok, x="business_date_from", y="seconds", color="batch_type", color_discrete_map=TYPE_COLOR,
                 hover_data=["batch_id", "s1_rows", "loaded", "rows_rejected"],
                 labels={"business_date_from": "", "seconds": "Giây",
                                                           "batch_type": ""})
lib.show(fig, height=320)

steps = lib.q("""
    SELECT b.batch_type, s.key AS step, sum(s.value::numeric) AS secs, count(DISTINCT b.batch_id) AS n_batch
    FROM audit.etl_batch_log b, jsonb_each_text(b.step_secs) s
    WHERE b.status = 'SUCCESS' AND s.key <> 'total'
    GROUP BY 1, 2""")
if not steps.empty:
    STEP_VI = {"stage": "Stage", "validate": "Kiểm tra DQ", "conform": "Chuẩn hóa", "dims": "Dimension",
               "fact_txn": "Fact giao dịch", "fact_other": "Fact khác", "fact_fraud_case": "Hồ sơ gian lận",
               "score": "Chấm điểm", "mart_l1": "Mart L1", "refresh_mv": "Refresh L2/L3",
               "model_eval": "Đánh giá mô hình", "commit": "Commit"}
    steps["Bước"] = steps["step"].map(STEP_VI).fillna(steps["step"])
    steps["phút"] = steps["secs"].astype(float) / 60
    order = steps.groupby("Bước")["phút"].sum().sort_values().index.tolist()
    fig = px.bar(steps, x="phút", y="Bước", color="batch_type", orientation="h", color_discrete_map=TYPE_COLOR,
                 title="Tổng thời gian theo bước, cộng mọi batch thành công", category_orders={"Bước": order[::-1]},
                 labels={"batch_type": "", "phút": "Phút", "Bước": ""}, hover_data={"n_batch": True, "secs": ":.1f"})
    lib.show(fig, height=380)
    st.caption("Đo bằng audit.etl_batch_log.step_secs. Phần còn lại của thời gian batch (mở kết nối, ghi nhật ký, "
               "watermark) không thuộc bước nào.")

lib.section("Chất lượng dữ liệu",
            "Luật DQ loại dòng lỗi vào audit.dq_reject; luật cảnh báo chỉ ghi nhận vào audit.dq_warning mà không loại "
            "dòng.")
a, c = st.columns(2, gap="large")
with a:
    rj = lib.q("""SELECT rule_code, rule_desc, status, count(*) AS n FROM audit.dq_reject
                  GROUP BY 1, 2, 3 ORDER BY 1""")
    fig = px.bar(rj, x="rule_code", y="n", color="status", title="Dòng bị loại theo mã luật",
                 color_discrete_map={"REJECTED": lib.STATUS["critical"], "PENDING": lib.STATUS["warning"],
                                     "RESOLVED": lib.STATUS["good"]},
                 hover_data=["rule_desc"], labels={"rule_code": "", "n": "Số dòng", "status": "Trạng thái"},
                 text="n")
    lib.show(fig, height=300)
with c:
    wn = lib.q("SELECT rule_code, rule_desc, count(*) AS n FROM audit.dq_warning GROUP BY 1, 2 ORDER BY 1")
    fig = px.bar(wn, x="rule_code", y="n", title="Cảnh báo (không loại dòng) theo mã luật", text="n",
                 hover_data=["rule_desc"], labels={"rule_code": "", "n": "Số cảnh báo"},
                 color_discrete_sequence=[lib.ORANGE])
    lib.show(fig, height=300, legend=False)

lib.section("Cảnh báo DQ07: sao kê S4 lệch tổng giao dịch trong kho")
dq7 = lib.q("""
    SELECT payload->>'card_id' AS card_id, (payload->>'month_key')::int AS month_key,
           (payload->>'s4_purchases')::numeric AS s4_purchases, (payload->>'dw_amount')::numeric AS dw_amount,
           (payload->>'diff')::numeric AS diff, source_file, batch_id
    FROM audit.dq_warning WHERE rule_code = 'DQ07' ORDER BY abs((payload->>'diff')::numeric) DESC""")
st.caption(f"{len(dq7)} thẻ-tháng. Nguyên nhân dự kiến: giao dịch gốc bị loại ở DQ01–DQ06 nên kho thiếu "
           "so với billing.")
st.dataframe(dq7, hide_index=True, width="stretch",
             column_config=lib.money_cols("s4_purchases", "dw_amount", "diff"))

lib.section("Lịch sử batch")
st.dataframe(b.sort_values("batch_id", ascending=False), hide_index=True, width="stretch", height=280,
             column_config={**lib.count_cols("s1_rows", "loaded", "rows_rejected"),
                            "seconds": st.column_config.NumberColumn("giây", format="%.1f")})

lib.section("Tra cứu từ điển dữ liệu",
            "Mô tả lấy từ COMMENT trong CSDL theo dạng ý nghĩa, nguồn, quy tắc.")
dd = lib.q("SELECT schema_name, table_name, column_name, data_type, meaning, source, rule FROM audit.v_data_dictionary "
           "ORDER BY schema_name, table_name, ordinal_position")
c1, c2 = st.columns([1, 2], vertical_alignment="bottom")
tbl = c1.selectbox("Bảng", ["(tất cả)"] + sorted((dd["schema_name"] + "." + dd["table_name"]).unique().tolist()))
kw = c2.text_input("Tìm theo tên cột hoặc ý nghĩa", placeholder="Ví dụ: utilization, gian lận")
v = dd
if tbl != "(tất cả)":
    v = v[(v["schema_name"] + "." + v["table_name"]) == tbl]
if kw:
    m = (v["column_name"].str.contains(kw, case=False, regex=False)
         | v["meaning"].fillna("").str.contains(kw, case=False, regex=False))
    v = v[m]
st.dataframe(v, hide_index=True, width="stretch")
