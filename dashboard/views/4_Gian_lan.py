"""Trang 4 – Gian lận & cảnh báo: tổn thất theo tháng, heatmap ngành × giờ, bảng cảnh báo một ngày + drill-down."""
import pandas as pd
import plotly.express as px
import streamlit as st

import lib

lib.header("Gian lận & cảnh báo",
           "Tổn thất do gian lận đã xác nhận, gian lận tập trung ở ngành và giờ nào, và danh sách cảnh báo mô hình "
           "phát ra trong từng ngày.")
f = lib.filters(applies=("month", "group", "channel"))
w, p = lib.where(f, "m.month_key", None, "k")

fr = lib.q(f"""
    SELECT m.month_key, k.category_group_vi, k.category_code, m.time_key, m.n_txn, m.amount_sum,
           m.n_fraud_confirmed, m.fraud_amount, m.chargeback_amount
    FROM mart.mart_fraud_monthly m JOIN dw.dim_category k ON k.category_key = m.category_key {w}""", p)
mon = fr.groupby("month_key", as_index=False)[["fraud_amount", "chargeback_amount", "amount_sum",
                                               "n_fraud_confirmed"]].sum()
mon["tháng"] = lib.month_dt(mon["month_key"])
mon["net_loss"] = mon["fraud_amount"] - mon["chargeback_amount"]
fraud_amt, spend = float(mon["fraud_amount"].sum()), float(mon["amount_sum"].sum())
lib.band([
    {"label": "Giao dịch gian lận đã xác nhận", "value": f"{int(mon['n_fraud_confirmed'].sum()):,}",
     "spark": mon["n_fraud_confirmed"]},
    {"label": "Giá trị gian lận", "value": lib.money(fraud_amt), "spark": mon["fraud_amount"]},
    {"label": "Tổn thất ròng sau chargeback", "value": lib.money(mon["net_loss"].sum()),
     "sub": f"thu hồi {mon['chargeback_amount'].sum() / fraud_amt:.0%}" if fraud_amt else None},
    {"label": "Tỷ lệ gian lận theo giá trị", "value": f"{fraud_amt / spend * 1e4:,.1f} bps" if spend else "–",
     "sub": "trên 10.000 USD chi tiêu"},
], period=lib.period_of(f))

long = mon.melt(id_vars="tháng", value_vars=["chargeback_amount", "net_loss"], var_name="loại", value_name="usd")
long["loại"] = long["loại"].map({"chargeback_amount": "Thu hồi qua chargeback", "net_loss": "Tổn thất ròng"})
fig = px.bar(long, x="tháng", y="usd", color="loại", title="Giá trị gian lận theo tháng giao dịch",
             color_discrete_map={"Tổn thất ròng": lib.ORANGE, "Thu hồi qua chargeback": lib.BLUE},
             labels={"usd": "USD", "tháng": "", "loại": ""})
fig.update_traces(hovertemplate="%{x|%m/%Y} · %{fullData.name}: $%{y:,.0f}<extra></extra>")
lib.show(fig)
st.caption("Tính theo ngày giao dịch, chỉ hồ sơ đã kết luận CONFIRMED. Nhãn đã về đủ: mọi khiếu nại của giao dịch "
           "năm 2020 được kết luận trước 31/03/2021, nên các tháng cuối năm thấp hơn là do có ít vụ gian lận hơn, "
           "không phải do nhãn đến muộn.")

lib.section("Tỷ lệ gian lận theo ngành × giờ",
            "Đơn vị bps theo giá trị: tiền gian lận trên mỗi 10.000 USD chi tiêu của ô đó.")
hm = fr.groupby(["category_code", "time_key"], as_index=False)[["fraud_amount", "amount_sum"]].sum()
hm["bps"] = hm["fraud_amount"] / hm["amount_sum"] * 1e4
pv = hm.pivot(index="category_code", columns="time_key", values="bps").fillna(0)
fig = px.imshow(pv, color_continuous_scale=lib.SEQ_BLUE, aspect="auto",
                labels=dict(x="Giờ trong ngày", y="", color="bps"))
fig.update_traces(hovertemplate="%{y} · %{x}h: %{z:,.0f} bps<extra></extra>", xgap=2, ygap=2)
lib.show(fig, height=460, legend=False)

lib.section("Cảnh báo trong một ngày",
            "Chọn ngày và mô hình để xem các giao dịch bị gắn cờ, xếp theo điểm giảm dần. Chọn một dòng để xem chi "
            "tiết giao dịch.")
days = lib.q("SELECT min(d.full_date) lo, max(d.full_date) hi FROM dw.fact_fraud_score s "
             "JOIN dw.dim_date d ON d.date_key = s.date_key")
if days["lo"].isna().all():
    st.info("Chưa có giao dịch được chấm điểm.")
    st.stop()
c1, c2 = st.columns([3, 1], vertical_alignment="bottom")
models = lib.q("SELECT model_key, model_name || ' ' || model_version AS label FROM dw.dim_model ORDER BY model_key")
mlabel = c1.segmented_control("Mô hình", models["label"].tolist(),
                              default=models["label"].iloc[-1] if len(models) else None) or models["label"].iloc[-1]
mkey = int(models.loc[models["label"] == mlabel, "model_key"].iloc[0])
# ngày mặc định: ngày gần nhất mô hình đang chọn có cảnh báo (ngày cuối kho có thể không có cảnh báo nào)
last_alert = lib.q("""SELECT max(d.full_date) AS d FROM dw.fact_fraud_score s
                      JOIN dw.dim_date d ON d.date_key = s.date_key
                      WHERE s.model_key = :mk AND s.alert_flag""", {"mk": mkey})["d"].iloc[0]
day = c2.date_input("Ngày", value=last_alert if pd.notna(last_alert) else days["hi"].iloc[0],
                    min_value=days["lo"].iloc[0], max_value=days["hi"].iloc[0], format="DD/MM/YYYY")
al = lib.q("""
    SELECT s.trans_num, f.txn_ts, c.pan_masked, c.card_tier, m.merchant_name, k.category_code, f.amount_usd,
           s.score, s.rule_hits, coalesce(fc.case_status, '') AS case_status
    FROM dw.fact_fraud_score s
    JOIN dw.fact_card_transaction f ON f.trans_num = s.trans_num AND f.date_key = s.date_key
    JOIN dw.dim_card c ON c.card_key = s.card_key JOIN dw.dim_merchant m ON m.merchant_key = s.merchant_key
    JOIN dw.dim_category k ON k.category_key = s.category_key
    LEFT JOIN dw.fact_fraud_case fc ON fc.trans_num = s.trans_num
    WHERE s.model_key = :mk AND s.date_key = :dk AND s.alert_flag
    ORDER BY s.score DESC""", {"mk": mkey, "dk": int(day.strftime("%Y%m%d"))})
st.caption(f"{len(al)} cảnh báo ngày {day:%d/%m/%Y}. Cột Khiếu nại là kết quả tính đến hiện tại, lúc cảnh báo "
           "chưa có. Số thẻ chỉ hiện dạng đã che.")
sel = st.dataframe(al, width="stretch", hide_index=True, on_select="rerun", selection_mode="single-row",
                   column_config={"trans_num": "Mã giao dịch",
                                  "txn_ts": st.column_config.DatetimeColumn("Thời điểm", format="HH:mm:ss"),
                                  "pan_masked": "Số thẻ", "card_tier": "Hạng thẻ", "merchant_name": "Đơn vị bán",
                                  "category_code": "Ngành", "rule_hits": "Luật khớp", "case_status": "Khiếu nại",
                                  "amount_usd": st.column_config.NumberColumn("Số tiền", format="$%.2f"),
                                  "score": st.column_config.ProgressColumn("Điểm", min_value=0, max_value=1)})
rows = sel.selection.rows if sel and sel.selection else []
if rows:
    tn = al.iloc[rows[0]]["trans_num"]
    st.html(f'<div class="ccdw-chart-title">Chi tiết giao dịch {tn}</div>')
    d1, d2 = st.columns(2, gap="large")
    det = lib.q("""
        SELECT f.trans_num, f.txn_ts, f.amount_usd, f.distance_km, f.secs_since_prev_txn, f.is_online,
               c.card_id, c.pan_masked, c.card_tier, c.credit_limit, cu.customer_id, cu.city, cu.state,
               m.merchant_name, k.category_code, f.source_row_id
        FROM dw.fact_card_transaction f JOIN dw.dim_card c ON c.card_key = f.card_key
        JOIN dw.dim_customer cu ON cu.customer_key = f.customer_key
        JOIN dw.dim_merchant m ON m.merchant_key = f.merchant_key
        JOIN dw.dim_category k ON k.category_key = f.category_key WHERE f.trans_num = :tn""", {"tn": tn})
    d1.dataframe(det.T.rename(columns={0: "giá trị"}).astype(str), width="stretch")
    sc = lib.q("""SELECT m.model_name || ' ' || m.model_version AS model, s.score, s.alert_flag, s.rule_hits
                  FROM dw.fact_fraud_score s JOIN dw.dim_model m USING (model_key) WHERE s.trans_num = :tn""",
               {"tn": tn})
    d2.markdown("Điểm của mọi mô hình")
    d2.dataframe(sc, hide_index=True, width="stretch")
    case = lib.q("""SELECT case_id, case_status, disputed_amount, chargeback_amount, report_lag_days,
                           resolve_lag_days, channel FROM dw.fact_fraud_case WHERE trans_num = :tn""", {"tn": tn})
    d2.markdown("Hồ sơ khiếu nại")
    d2.dataframe(case, hide_index=True, width="stretch")
    hist = lib.q("""
        SELECT f.txn_ts, f.amount_usd, k.category_code FROM dw.fact_card_transaction f
        JOIN dw.dim_card c ON c.card_key = f.card_key JOIN dw.dim_category k ON k.category_key = f.category_key
        WHERE c.card_id = :cid
          AND f.txn_ts BETWEEN CAST(:t AS timestamp) - interval '3 days' AND CAST(:t AS timestamp) + interval '1 day'
        ORDER BY f.txn_ts""", {"cid": det["card_id"].iloc[0], "t": str(det["txn_ts"].iloc[0])})
    # Gắn nhãn tiếng Việt cho chú giải thay vì True/False
    hist["loại"] = (hist["txn_ts"].astype(str) == str(det["txn_ts"].iloc[0])).map(
        {True: "Giao dịch đang xem", False: "Giao dịch khác"})
    fig = px.scatter(hist, x="txn_ts", y="amount_usd", color="loại",
                     color_discrete_map={"Giao dịch đang xem": lib.ORANGE, "Giao dịch khác": lib.BLUE},
                     hover_data=["category_code"], title="Giao dịch của thẻ trong 3 ngày trước và 1 ngày sau",
                     labels={"txn_ts": "", "amount_usd": "Số tiền (USD)", "loại": ""})
    lib.show(fig, height=300)
else:
    st.caption("Chọn một dòng để xem chi tiết.")
