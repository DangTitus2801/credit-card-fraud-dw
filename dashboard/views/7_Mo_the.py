"""Trang 7 – Hồ sơ mở thẻ: phễu nộp → duyệt → phát hành → kích hoạt, tỷ lệ duyệt, thời gian xử lý, hạn mức xin/duyệt."""
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

import lib

lib.header("Hồ sơ mở thẻ",
           "Hồ sơ đi qua các bước nộp, duyệt, phát hành, kích hoạt nhanh hay chậm, tỷ lệ duyệt theo kênh và hạn mức "
           "được duyệt so với hạn mức xin.")

CHANNEL_VI = {"Online": "Trực tuyến", "Branch": "Tại chi nhánh"}
APP_COLOR = {"Được duyệt": lib.BLUE, "Bị từ chối": lib.ORANGE, "Chưa quyết định": lib.YELLOW}
fc, _ = st.columns([1.25, 4.4])
channels = fc.multiselect("Kênh nộp hồ sơ", list(CHANNEL_VI.values()), placeholder="Tất cả")
picked = [k for k, v in CHANNEL_VI.items() if v in channels] or list(CHANNEL_VI)

f = lib.q("""
    SELECT f.application_no, f.channel, f.decision, f.application_status, f.applicant_gender, f.applicant_age,
           f.requested_limit, f.approved_limit, f.days_to_decision, f.days_to_issue, f.days_to_activate,
           d.quarter_label AS submitted_quarter, d.year AS submitted_year, f.customer_key > 0 AS is_known_customer,
           k.card_tier
    FROM dw.fact_card_application f
    JOIN dw.dim_date d ON d.date_key = f.submitted_date_key
    LEFT JOIN dw.dim_card k ON k.card_key = f.card_key AND f.card_key > 0
    WHERE f.channel = ANY(:ch)""", {"ch": picked})
if f.empty:
    if channels:
        st.info("Không có hồ sơ nào khớp kênh đã chọn. Bỏ bớt điều kiện lọc.")
    else:
        st.info("Chưa có hồ sơ mở thẻ trong kho. Nạp nguồn S3 bằng `python -m ccdw run-all`.")
    st.stop()
f["Kênh"] = f["channel"].map(CHANNEL_VI)
f["Quyết định"] = f["decision"].map({"APPROVED": "Được duyệt", "REJECTED": "Bị từ chối", "PENDING": "Chưa quyết định"})
decided = f[f["decision"] != "PENDING"]

yr = f.groupby("submitted_year")
lib.band([
    {"label": "Số hồ sơ", "value": f"{len(f):,}", "spark": yr.size()},
    {"label": "Tỷ lệ duyệt", "value": f"{(decided['decision'] == 'APPROVED').mean():.1%}" if len(decided) else "–",
     "sub": f"trên {len(decided):,} hồ sơ đã có quyết định"},
    {"label": "Từ nộp tới quyết định", "value": f"{f['days_to_decision'].median():.0f} ngày", "sub": "trung vị"},
    {"label": "Từ phát hành tới kích hoạt", "value": f"{f['days_to_activate'].median():.0f} ngày", "sub": "trung vị"},
], period=("Năm nộp hồ sơ", f"{f['submitted_year'].min()} – {f['submitted_year'].max()}", None))
st.caption("Nguồn: dw.fact_card_application (accumulating snapshot từ S3). Hồ sơ nộp từ 2017 vì thẻ trong danh mục "
           "được phát hành trước khi có giao dịch, nên trang này không dùng bộ lọc tháng của các trang khác.")

a, b = st.columns(2, gap="large")
with a:
    steps = ["Nộp hồ sơ", "Có quyết định", "Được duyệt", "Đã phát hành", "Đã kích hoạt"]
    vals = [len(f), len(decided), int((f["decision"] == "APPROVED").sum()),
            int(f["application_status"].isin(["ISSUED", "ACTIVATED"]).sum()),
            int((f["application_status"] == "ACTIVATED").sum())]
    fig = go.Figure(go.Bar(y=steps, x=vals, orientation="h", marker_color=lib.BLUE, cliponaxis=False,
                           text=[f"{v:,} ({v / vals[0]:.0%})" for v in vals], textposition="outside",
                           hovertemplate="%{y}: %{x:,} hồ sơ<extra></extra>"))
    fig.update_layout(title="Phễu hồ sơ mở thẻ")
    fig.update_yaxes(autorange="reversed")
    fig.update_xaxes(range=[0, vals[0] * 1.35], showticklabels=False)
    fig.update_layout(bargap=0.45)
    lib.show(fig, height=320, legend=False)
with b:
    q = f.groupby(["submitted_quarter", "Quyết định"]).size().reset_index(name="Số hồ sơ")
    fig = px.bar(q, x="submitted_quarter", y="Số hồ sơ", color="Quyết định", color_discrete_map=APP_COLOR,
                 title="Hồ sơ theo quý nộp", labels={"submitted_quarter": ""})
    quarters = sorted(q["submitted_quarter"].unique())
    q1 = [x for x in quarters if x.endswith("Q1")]
    fig.update_xaxes(tickmode="array", tickvals=q1, ticktext=[x[:4] for x in q1], tickangle=0)
    lib.show(fig, height=320)

a, b = st.columns(2, gap="large")
with a:
    ch = (decided.groupby("Kênh")
          .agg(**{"Hồ sơ": ("application_no", "size"),
                  "Tỷ lệ duyệt": ("decision", lambda s: (s == "APPROVED").mean()),
                  "Trung vị ngày quyết định": ("days_to_decision", "median")}).reset_index())
    fig = px.bar(ch, x="Kênh", y="Tỷ lệ duyệt", text="Tỷ lệ duyệt", title="Tỷ lệ duyệt theo kênh nộp",
                 color="Kênh", color_discrete_sequence=[lib.BLUE, lib.ORANGE], hover_data=["Hồ sơ"])
    fig.update_traces(texttemplate="%{text:.1%}", textposition="outside")
    fig.update_yaxes(tickformat=".0%", range=[0, 1])
    fig.update_layout(bargap=0.6)
    lib.show(fig, height=300, legend=False)
with b:
    t = f[f["decision"] == "APPROVED"].copy()
    t["Tỷ lệ duyệt/xin"] = t["approved_limit"].astype(float) / t["requested_limit"].astype(float)
    order = [x for x in ["Classic", "Gold", "Platinum"] if x in set(t["card_tier"])]
    fig = px.box(t, x="card_tier", y="Tỷ lệ duyệt/xin", category_orders={"card_tier": order},
                 title="Hạn mức được duyệt so với hạn mức xin, theo hạng thẻ",
                 labels={"card_tier": ""}, color_discrete_sequence=[lib.BLUE])
    fig.update_yaxes(tickformat=".0%")
    lib.show(fig, height=300, legend=False)

rej = f[f["decision"] == "REJECTED"]
st.caption(f"{len(rej):,} hồ sơ bị từ chối, trong đó {int(rej['is_known_customer'].sum()):,} hồ sơ của khách đã có thẻ "
           "(khớp theo họ tên + ngày sinh); số còn lại là người chưa có trong kho nên customer_key = -1.")
lib.table_toggle(f.drop(columns=["Kênh", "Quyết định"]))
