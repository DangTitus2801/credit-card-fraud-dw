"""Điểm vào dashboard + trang 1 – Tổng quan danh mục thẻ. Chạy: streamlit run dashboard/Home.py"""
import plotly.express as px
import streamlit as st

import lib

st.set_page_config(page_title="Kho dữ liệu thẻ tín dụng", page_icon=":material/credit_card:", layout="wide")


def overview():
    lib.header("Tổng quan danh mục thẻ",
               "Quy mô và xu hướng chi tiêu của toàn danh mục: bao nhiêu thẻ đang dùng, chi tiêu qua kênh nào, "
               "biến động theo tháng và theo quý.")
    f = lib.filters(applies=("month", "state", "group", "channel"))
    w, p = lib.where(f, "p.month_key", "p.customer_state", "k")

    agg = lib.q(f"""
        SELECT p.month_key, k.channel_vi, sum(p.txn_count) AS txn_count, sum(p.amount_sum) AS amount_sum
        FROM mart.agg_portfolio_monthly p JOIN dw.dim_category k ON k.category_key = p.category_key
        {w} GROUP BY 1, 2 ORDER BY 1""", p)
    # thẻ hoạt động: COUNT(DISTINCT card_id) – không cộng được qua tháng/ngành nên tính lại từ dw (từng tháng + cả kỳ)
    wa, pa = lib.where(f, "d.month_key", "cu.state", "k")
    active = lib.q(f"""
        SELECT d.month_key, count(DISTINCT c.card_id) AS n FROM dw.fact_card_transaction f
        JOIN dw.dim_date d ON d.date_key = f.date_key JOIN dw.dim_card c ON c.card_key = f.card_key
        JOIN dw.dim_customer cu ON cu.customer_key = f.customer_key
        JOIN dw.dim_category k ON k.category_key = f.category_key
        {wa} GROUP BY GROUPING SETS ((d.month_key), ()) ORDER BY 1""", pa)
    if agg.empty:
        st.info("Không có giao dịch nào khớp bộ lọc. Bỏ bớt điều kiện hoặc bấm Đặt lại.")
        st.stop()

    by_m = agg.groupby("month_key").agg(amt=("amount_sum", "sum"), n=("txn_count", "sum"))
    by_m["online"] = agg[agg["channel_vi"] == "Trực tuyến"].groupby("month_key")["amount_sum"].sum()
    by_m["online"] = by_m["online"].fillna(0) / by_m["amt"]
    tot_amt, tot_n = float(by_m["amt"].sum()), int(by_m["n"].sum())
    online = float(agg.loc[agg["channel_vi"] == "Trực tuyến", "amount_sum"].sum())
    n_active = int(active.loc[active["month_key"].isna(), "n"].iloc[0])
    lib.band([
        {"label": "Thẻ có giao dịch", "value": f"{n_active:,}", "sub": "trong cả kỳ",
         "spark": active.dropna(subset=["month_key"])["n"]},
        {"label": "Tổng chi tiêu", "value": lib.money(tot_amt), "sub": f"{tot_n:,} giao dịch",
         "spark": by_m["amt"]},
        {"label": "Bình quân mỗi giao dịch", "value": f"${tot_amt / tot_n:,.2f}" if tot_n else "–",
         "spark": by_m["amt"] / by_m["n"]},
        {"label": "Tỷ trọng trực tuyến", "value": f"{online / tot_amt:.1%}" if tot_amt else "–",
         "spark": by_m["online"]},
    ], period=lib.period_of(f))

    m = agg.groupby(["month_key", "channel_vi"], as_index=False)[["amount_sum", "txn_count"]].sum()
    m["tháng"] = lib.month_dt(m["month_key"])
    a, b = st.columns(2, gap="large")
    with a:
        fig = px.bar(m, x="tháng", y="amount_sum", color="channel_vi", color_discrete_map=lib.CHANNEL_COLOR,
                     labels={"amount_sum": "Chi tiêu (USD)", "tháng": "", "channel_vi": "Kênh"},
                     title="Chi tiêu theo tháng và kênh")
        fig.update_traces(hovertemplate="%{x|%m/%Y}<br>%{fullData.name}: $%{y:,.0f}<extra></extra>")
        lib.show(fig)
    with b:
        t = m.groupby("tháng", as_index=False)["txn_count"].sum()
        fig = px.line(t, x="tháng", y="txn_count", markers=True, title="Số giao dịch theo tháng",
                      labels={"txn_count": "Số giao dịch", "tháng": ""}, color_discrete_sequence=[lib.BLUE])
        fig.update_traces(hovertemplate="%{x|%m/%Y}: %{y:,} giao dịch<extra></extra>")
        lib.show(fig, legend=False)
    st.caption("Nguồn: mart.agg_portfolio_monthly (L2). Số thẻ có giao dịch đếm khóa nghiệp vụ card_id trên dw vì "
               "không cộng dồn được qua tháng hay ngành.")

    lib.section("Theo quý",
                "Mart L3 tính sẵn cho toàn danh mục, không áp bộ lọc ở trên. Tỷ lệ gian lận tính bằng bps: tổn "
                "thất gian lận đã xác nhận chia cho chi tiêu, nhân 10.000.")
    qt = lib.q("SELECT * FROM mart.mart_portfolio_quarterly ORDER BY quarter_label")
    st.dataframe(qt.rename(columns={"quarter_label": "Quý", "active_cards": "Thẻ hoạt động", "txn_count": "Số GD",
                                    "amount_sum": "Chi tiêu (USD)", "avg_utilization": "Utilization TB",
                                    "fraud_amount": "Gian lận (USD)", "fraud_rate_bps": "Tỷ lệ gian lận (bps)"}),
                 width="stretch", hide_index=True,
                 column_config={**lib.money_cols("Chi tiêu (USD)", "Gian lận (USD)"),
                                **lib.count_cols("Thẻ hoạt động", "Số GD"),
                                "Utilization TB": st.column_config.NumberColumn(format="percent"),
                                "Tỷ lệ gian lận (bps)": st.column_config.ProgressColumn(
                                    format="%.1f", min_value=0, max_value=float(qt["fraud_rate_bps"].max() or 1))})
    st.caption("Quý 4/2020 có tỷ lệ gian lận thấp nhất vì tháng 12/2020 số giao dịch gần gấp đôi tháng 11 trong khi "
               "số vụ gian lận còn giảm. Nhãn đã về đủ: mọi khiếu nại của giao dịch năm 2020 được kết luận trước "
               "31/03/2021.")
    lib.table_toggle(m.drop(columns="tháng"), "Bảng số liệu theo tháng và kênh")


lib.setup()
# Trang con đặt trong views/ (không phải pages/) để Streamlit không tự sinh menu theo tên file khi mở thẳng URL
pg = st.navigation({
    "Danh mục": [
        st.Page(overview, title="Tổng quan danh mục", icon=":material/dashboard:", default=True),
        st.Page("views/2_Chi_tieu.py", url_path="chi-tieu", title="Chi tiêu & hành vi",
                icon=":material/shopping_bag:"),
        st.Page("views/7_Mo_the.py", url_path="mo-the", title="Hồ sơ mở thẻ", icon=":material/how_to_reg:"),
    ],
    "Rủi ro": [
        st.Page("views/3_Rui_ro_tin_dung.py", url_path="rui-ro-tin-dung", title="Rủi ro tín dụng",
                icon=":material/trending_down:"),
        st.Page("views/4_Gian_lan.py", url_path="gian-lan", title="Gian lận & cảnh báo", icon=":material/gpp_maybe:"),
        st.Page("views/5_Hieu_qua_mo_hinh.py", url_path="hieu-qua-mo-hinh", title="Hiệu quả mô hình",
                icon=":material/model_training:"),
    ],
    "Vận hành": [
        st.Page("views/6_Van_hanh_ETL.py", url_path="van-hanh-etl", title="Vận hành ETL & chất lượng",
                icon=":material/database:"),
    ],
})
pg.run()
