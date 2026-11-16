"""Trang 3 – Rủi ro tín dụng: utilization, DPD30, hạng thẻ × hạng tín dụng, dpd_bucket, roll rate, vintage,
thanh toán."""
import plotly.express as px
import streamlit as st

import lib

lib.header("Rủi ro tín dụng",
           "Khách dùng bao nhiêu phần hạn mức, bao nhiêu thẻ quá hạn, nợ quá hạn lăn sang nhóm nặng hơn ra sao và "
           "khách thanh toán thế nào.")
f = lib.filters(applies=("month", "tier"))
w, p = lib.where(f, "month_key", tier_col="card_tier")
cr = lib.q(f"SELECT * FROM mart.mart_credit_risk_monthly {w}", p)
if cr.empty:
    st.info("Không có sao kê nào trong khoảng đã chọn. Mở rộng khoảng tháng hoặc bấm Đặt lại.")
    st.stop()

TIER_COLOR = {"Classic": lib.BLUE, "Gold": lib.ORANGE, "Platinum": lib.AQUA}
by_tier = cr.groupby(["month_key", "card_tier"], as_index=False).agg(
    bal=("total_balance", "sum"), lim=("total_limit", "sum"), dpd=("n_dpd30", "sum"), n=("n_cards", "sum"))
by_tier["utilization"] = by_tier["bal"] / by_tier["lim"]
by_tier["tháng"] = lib.month_dt(by_tier["month_key"])
tot = cr.agg({"total_balance": "sum", "total_limit": "sum", "n_dpd30": "sum", "n_cards": "sum"})
by_m = cr.groupby("month_key").agg(bal=("total_balance", "sum"), lim=("total_limit", "sum"),
                                   dpd=("n_dpd30", "sum"), n=("n_cards", "sum"))
last_mk = cr["month_key"].max()
last = by_m.loc[last_mk]
lib.band([
    {"label": f"Utilization kỳ {lib.month_label(last_mk)}", "value": f"{last['bal'] / last['lim']:.1%}",
     "sub": "dư nợ / hạn mức", "spark": by_m["bal"] / by_m["lim"]},
    {"label": f"Tỷ lệ DPD ≥ 30 kỳ {lib.month_label(last_mk)}", "value": f"{last['dpd'] / last['n']:.2%}",
     "sub": f"{int(last['dpd']):,} / {int(last['n']):,} sao kê", "spark": by_m["dpd"] / by_m["n"]},
    {"label": "Sao kê DPD ≥ 30 cả kỳ", "value": f"{int(tot['n_dpd30']):,}",
     "sub": f"trên {int(tot['n_cards']):,} sao kê"},
    {"label": "Dư nợ cuối kỳ gần nhất", "value": lib.money(last["bal"]), "spark": by_m["bal"]},
], period=lib.period_of(f))

a, b = st.columns(2, gap="large")
with a:
    fig = px.line(by_tier, x="tháng", y="utilization", color="card_tier", markers=True,
                  color_discrete_map=TIER_COLOR, title="Utilization (dư nợ / hạn mức) theo hạng thẻ",
                  labels={"utilization": "Utilization", "tháng": "", "card_tier": "Hạng thẻ"})
    fig.update_yaxes(tickformat=".0%")
    lib.show(fig)
with b:
    by_tier["dpd30_rate"] = by_tier["dpd"] / by_tier["n"]
    fig = px.line(by_tier, x="tháng", y="dpd30_rate", color="card_tier", markers=True,
                  color_discrete_map=TIER_COLOR, title="Tỷ lệ sao kê DPD ≥ 30 theo hạng thẻ",
                  labels={"dpd30_rate": "DPD30", "tháng": "", "card_tier": "Hạng thẻ"})
    fig.update_yaxes(tickformat=".1%")
    lib.show(fig)
st.caption("Số dư là số đo semi-additive: mỗi điểm là một kỳ sao kê, không cộng dồn theo thời gian.")

lib.section("Hạng thẻ × hạng tín dụng",
            "Utilization gộp cả khoảng chọn. Hạng tín dụng lấy từ mini-dimension dim_customer_profile gắn theo kỳ sao "
            "kê; A là hạng tốt nhất.")
g = cr.groupby(["card_tier", "credit_score_band"], as_index=False).agg(
    bal=("total_balance", "sum"), lim=("total_limit", "sum"), dpd=("n_dpd30", "sum"))
g["utilization"] = g["bal"] / g["lim"]
pv = g.pivot(index="card_tier", columns="credit_score_band", values="utilization")
fig = px.imshow(pv, text_auto=".1%", color_continuous_scale=lib.SEQ_BLUE, aspect="auto",
                labels=dict(x="Hạng tín dụng (A tốt nhất)", y="Hạng thẻ", color="Utilization"))
fig.update_traces(xgap=2, ygap=2)
lib.show(fig, height=300, legend=False)

lib.section("Phân bố nhóm quá hạn",
            "Trục tung dùng thang log để thấy cả các nhóm nhỏ, nên hãy so sánh bằng nhãn số chứ không bằng chiều cao "
            "cột.")
w2, p2 = lib.where(f, "d.month_key", tier_col="c.card_tier")
dpd = lib.q(f"""
    SELECT s.dpd_bucket, count(*) AS n FROM dw.fact_statement_monthly s
    JOIN dw.dim_date d ON d.date_key = s.statement_date_key JOIN dw.dim_card c ON c.card_key = s.card_key
    {w2} GROUP BY 1""", p2)
order = ["0", "1-29", "30-59", "60-89", "90+"]
fig = px.bar(dpd, x="dpd_bucket", y="n", category_orders={"dpd_bucket": order}, text="n",
             labels={"dpd_bucket": "Số ngày quá hạn", "n": "Số sao kê"}, color_discrete_sequence=[lib.BLUE])
fig.update_traces(texttemplate="%{text:,}", textposition="outside")
fig.update_yaxes(type="log", title="Số sao kê (thang log)")
lib.show(fig, height=320, legend=False)
st.caption("Nhóm 1-29 luôn trống: billing mô phỏng tính days_past_due = 30 × số kỳ liên tiếp trả thiếu, "
           "nên chỉ có 0, 30, 60, 90…")

lib.section("Roll rate: chuyển nhóm quá hạn giữa hai kỳ liên tiếp",
            "Mỗi hàng cộng lại 100%: trong các thẻ ở một nhóm kỳ trước, bao nhiêu phần trăm chuyển sang từng nhóm kỳ "
            "này. Cột 0 là tỷ lệ hồi phục; các ô dưới đường chéo là tỷ lệ lăn sang nhóm nặng hơn.")
w3, p3 = lib.where(f, "month_key")
rr = lib.q(f"SELECT from_bucket, to_bucket, sum(n_cards) AS n FROM mart.mart_roll_rate_monthly {w3} GROUP BY 1, 2", p3)
if not rr.empty:
    buckets = [b for b in ["0", "30-59", "60-89", "90+"] if b in set(rr["from_bucket"]) | set(rr["to_bucket"])]
    mat = rr.pivot(index="from_bucket", columns="to_bucket", values="n").reindex(index=buckets, columns=buckets)
    rate = mat.div(mat.sum(axis=1), axis=0)
    fig = px.imshow(rate, text_auto=".1%", color_continuous_scale=lib.SEQ_BLUE, aspect="auto",
                    labels=dict(x="Nhóm DPD kỳ này", y="Nhóm DPD kỳ trước", color="Tỷ lệ"))
    fig.update_traces(xgap=2, ygap=2, customdata=mat.fillna(0).to_numpy(),
                      hovertemplate="%{y} → %{x}: %{z:.1%} (%{customdata:,.0f} thẻ)<extra></extra>")
    lib.show(fig, height=300, legend=False)
    st.caption("Nguồn: mart.mart_roll_rate_monthly; bộ lọc tháng áp theo tháng của kỳ này. Mart không tách theo hạng "
               "thẻ nên ma trận này không lọc theo hạng thẻ.")

lib.section("Vintage: tỷ lệ quá hạn theo lứa phát hành thẻ",
            "Lứa là năm phát hành thẻ. Không áp bộ lọc ở trên; ẩn các điểm có dưới 30 thẻ.")
vt = lib.q("SELECT * FROM mart.mart_vintage")
if not vt.empty:
    y = vt.groupby(["cohort_year", "mob"], as_index=False)[["n_cards", "n_dpd30", "n_ever_dpd30"]].sum()
    y = y[y["n_cards"] >= 30]                       # bỏ điểm quá ít thẻ (lứa 2019–2020 nhỏ)
    y["Lứa"] = y["cohort_year"].astype(str)
    y["ever_rate"] = y["n_ever_dpd30"] / y["n_cards"]
    y["dpd30_rate"] = y["n_dpd30"] / y["n_cards"]
    a, b = st.columns(2, gap="large")
    with a:
        fig = px.line(y, x="mob", y="ever_rate", color="Lứa", title="Đã từng quá hạn 30+ (tích lũy)",
                      labels={"mob": "Số tháng kể từ phát hành (MOB)", "ever_rate": "Tỷ lệ thẻ"},
                      color_discrete_sequence=lib.CATEGORICAL)
        fig.update_yaxes(tickformat=".0%")
        lib.show(fig, height=320)
    with b:
        fig = px.line(y, x="mob", y="dpd30_rate", color="Lứa", title="Đang quá hạn 30+ tại MOB",
                      labels={"mob": "Số tháng kể từ phát hành (MOB)", "dpd30_rate": "Tỷ lệ thẻ"},
                      color_discrete_sequence=lib.CATEGORICAL)
        fig.update_yaxes(tickformat=".1%")
        lib.show(fig, height=320)
    st.caption("Năm phát hành lấy từ dim_card.issue_date (cũng là issued_date của hồ sơ S3). Kho chỉ có sao kê từ "
               "01/2019 nên lứa 2017 chỉ bắt đầu từ MOB 13, còn ở lứa 2018 các MOB đầu chỉ gồm thẻ phát hành cuối "
               "năm 2018; tỷ lệ \"đã từng\" chỉ tính trong khoảng quan sát. "
               "Nguồn: mart.mart_vintage.")

lib.section("Hành vi thanh toán", "Mỗi khoản thanh toán gắn với sao kê kỳ trước mà nó trả (dw.fact_payment, nguồn S4).")
w4, p4 = lib.where(f, "d.month_key", tier_col="c.card_tier")
pay = lib.q(f"""
    SELECT d.month_key, count(*) AS n, sum(p.amount_usd) AS amount,
           avg(p.is_full_payment::int) AS full_rate, avg(p.is_min_met::int) AS min_rate,
           avg((p.days_before_due >= 0)::int) AS on_time_rate
    FROM dw.fact_payment p JOIN dw.dim_date d ON d.date_key = p.payment_date_key
    JOIN dw.dim_card c ON c.card_key = p.card_key
    {w4} GROUP BY 1 ORDER BY 1""", p4)
if not pay.empty:
    pay["tháng"] = lib.month_dt(pay["month_key"])
    a, b = st.columns(2, gap="large")
    with a:
        fig = px.bar(pay, x="tháng", y="amount", title="Tổng tiền thanh toán theo tháng",
                     labels={"amount": "USD", "tháng": ""}, color_discrete_sequence=[lib.BLUE])
        fig.update_traces(hovertemplate="%{x|%m/%Y}: $%{y:,.0f}<extra></extra>")
        lib.show(fig, height=300, legend=False)
    with b:
        fig = px.line(pay, x="tháng", y="full_rate", markers=True, title="Tỷ lệ khoản thanh toán trả hết dư nợ",
                      labels={"full_rate": "Tỷ lệ", "tháng": ""}, color_discrete_sequence=[lib.ORANGE])
        fig.update_yaxes(tickformat=".0%", range=[0, 1])
        lib.show(fig, height=300, legend=False)
    st.caption(f"Trong khoảng chọn "
               f"{pay['min_rate'].mean():.0%} khoản đủ mức tối thiểu và {pay['on_time_rate'].mean():.0%} khoản trả "
               "trước hạn: billing mô phỏng không sinh khoản trả thiếu hay trả trễ – thẻ trả thiếu là thẻ không "
               "thanh toán trong kỳ (không có dòng ở đây) và hiện ra ở nhóm DPD phía trên.")
lib.table_toggle(cr)
