"""Trang 2 – Chi tiêu & hành vi: theo nhóm ngành, kênh, bang; heatmap giờ × thứ."""
import plotly.express as px
import streamlit as st

import lib

lib.header("Chi tiêu & hành vi",
           "Khách chi tiêu vào đâu, qua kênh nào, ở bang nào và vào giờ nào trong tuần.")
f = lib.filters(applies=("month", "state", "group", "channel"))
w, p = lib.where(f, "p.month_key", "p.customer_state", "k")

cat = lib.q(f"""
    SELECT k.category_group_vi, k.category_code, k.channel_vi, sum(p.amount_sum) AS amount_sum,
           sum(p.txn_count) AS txn_count
    FROM mart.agg_portfolio_monthly p JOIN dw.dim_category k ON k.category_key = p.category_key
    {w} GROUP BY 1, 2, 3""", p)
if cat.empty:
    st.info("Không có giao dịch nào khớp bộ lọc. Bỏ bớt điều kiện hoặc bấm Đặt lại.")
    st.stop()

wf, pf = lib.where(f, "p.month_key", None, "k")
st_df = lib.q(f"""
    SELECT p.customer_state, sum(p.amount_sum) AS amount_sum, sum(p.txn_count) AS txn_count
    FROM mart.agg_portfolio_monthly p JOIN dw.dim_category k ON k.category_key = p.category_key
    {wf} GROUP BY 1""", pf)

g = cat.groupby("category_group_vi", as_index=False)["amount_sum"].sum().sort_values("amount_sum")
ch = cat.groupby("channel_vi", as_index=False)[["amount_sum", "txn_count"]].sum()
ch["avg"] = ch["amount_sum"] / ch["txn_count"]
ch["share"] = ch["amount_sum"] / ch["amount_sum"].sum()
tot = float(cat["amount_sum"].sum())
top_g = g.iloc[-1]
# bản đồ giữ toàn quốc; ô tóm tắt chỉ xét các bang đang lọc để không lớn hơn tổng chi tiêu bên cạnh
st_pick = st_df[st_df["customer_state"].isin(f["states"])] if f["states"] else st_df
top_s = st_pick.sort_values("amount_sum").iloc[-1] if not st_pick.empty else None
avg_of = dict(zip(ch["channel_vi"], ch["avg"], strict=False))
lib.band([
    {"label": "Tổng chi tiêu", "value": lib.money(tot), "sub": f"{int(cat['txn_count'].sum()):,} giao dịch"},
    {"label": "Nhóm ngành lớn nhất", "value": top_g["category_group_vi"],
     "sub": f"{top_g['amount_sum'] / tot:.1%} chi tiêu"},
    {"label": "Bình quân mỗi giao dịch",
     "value": " / ".join(f"${avg_of[c]:,.0f}" for c in ("Trực tuyến", "Tại điểm bán") if c in avg_of),
     "sub": "trực tuyến / tại điểm bán" if len(avg_of) == 2 else next(iter(avg_of), "")},
    {"label": "Bang chi tiêu nhiều nhất", "value": top_s["customer_state"] if top_s is not None else "–",
     "sub": lib.money(top_s["amount_sum"]) if top_s is not None else None},
], period=lib.period_of(f))

a, b = st.columns([5, 4], gap="large")
with a:
    fig = px.bar(g, x="amount_sum", y="category_group_vi", orientation="h", title="Chi tiêu theo nhóm ngành",
                 labels={"amount_sum": "Chi tiêu (USD)", "category_group_vi": ""}, color_discrete_sequence=[lib.BLUE])
    fig.update_traces(hovertemplate="%{y}: $%{x:,.0f}<extra></extra>")
    lib.show(fig, legend=False)
with b:
    st.html('<div class="ccdw-chart-title">Theo kênh</div>')
    st.dataframe(ch[["channel_vi", "share", "amount_sum", "txn_count", "avg"]], hide_index=True,
                 width="stretch",
                 column_config={"channel_vi": "Kênh",
                                "share": st.column_config.ProgressColumn("Tỷ trọng chi tiêu", format="percent",
                                                                         min_value=0, max_value=1),
                                "amount_sum": st.column_config.NumberColumn("Chi tiêu", format="compact"),
                                "txn_count": st.column_config.NumberColumn("Số GD", format="compact"),
                                "avg": st.column_config.NumberColumn("Bình quân/GD", format="$%.2f")})
    if len(ch) > 1:
        st.caption("Giá trị bình quân mỗi giao dịch khác nhau giữa hai kênh, nên tỷ trọng theo tiền và theo số giao "
                   "dịch không trùng nhau.")

lib.section("Chi tiêu theo bang của khách",
            "Bang lấy theo phiên bản SCD2 của khách gắn trên giao dịch: khách chuyển nhà được tính cho bang cũ trước "
            "ngày chuyển. Bản đồ bỏ qua bộ lọc bang để so sánh được giữa các bang.")
fig = px.choropleth(st_df, locations="customer_state", locationmode="USA-states", scope="usa",
                    color="amount_sum", color_continuous_scale=lib.SEQ_BLUE,
                    labels={"amount_sum": "Chi tiêu (USD)", "customer_state": "Bang"},
                    hover_data={"txn_count": ":,"})
fig.update_layout(geo=dict(bgcolor="rgba(0,0,0,0)", lakecolor="rgba(0,0,0,0)", showlakes=False))
lib.show(fig, height=430, legend=False)

lib.section("Giờ × thứ trong tuần", "Mỗi ô là tổng của cả kỳ đã chọn theo giờ giao dịch và thứ trong tuần.")
wh, ph = lib.where(f, "d.month_key", "cu.state", "k")
hm = lib.q(f"""
    SELECT d.day_of_week, d.day_name_vi, f.time_key AS hour, count(*) AS n, sum(f.amount_usd) AS amount
    FROM dw.fact_card_transaction f JOIN dw.dim_date d ON d.date_key = f.date_key
    JOIN dw.dim_category k ON k.category_key = f.category_key
    JOIN dw.dim_customer cu ON cu.customer_key = f.customer_key
    {wh} GROUP BY 1, 2, 3 ORDER BY 1, 3""", ph)
metric = st.segmented_control("Đại lượng", ["Số giao dịch", "Chi tiêu (USD)"], default="Số giao dịch",
                              label_visibility="collapsed") or "Số giao dịch"
col = "n" if metric == "Số giao dịch" else "amount"
pv = hm.pivot_table(index=["day_of_week", "day_name_vi"], columns="hour", values=col, fill_value=0)
fig = px.imshow(pv.to_numpy(), x=[f"{h:02d}h" for h in pv.columns], y=[n for _, n in pv.index],
                color_continuous_scale=lib.SEQ_BLUE, aspect="auto", labels=dict(color=metric, x="Giờ", y=""))
fig.update_traces(hovertemplate="%{y} %{x}: %{z:,.0f}<extra></extra>", xgap=2, ygap=2)
lib.show(fig, height=340, legend=False)
lib.table_toggle(cat, "Bảng chi tiêu theo ngành")
