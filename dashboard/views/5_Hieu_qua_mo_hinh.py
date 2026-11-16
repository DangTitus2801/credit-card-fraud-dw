"""Trang 5 – Hiệu quả mô hình: precision/recall/alert rate theo tháng cho v1, v2, r1; tháng chưa mature."""
import pandas as pd
import plotly.express as px
import streamlit as st

import lib
from ccdw.config import ALERT_RATE_TARGET, LABEL_MATURITY_DAYS

lib.header("Hiệu quả mô hình phát hiện gian lận",
           "Mô hình bắt được bao nhiêu phần gian lận, cảnh báo sai bao nhiêu, và phát hiện sớm hơn khiếu nại của "
           "khách bao lâu.")
f = lib.filters(applies=("month",))
w, p = lib.where(f, "pm.month_key")
pm = lib.q(f"""
    SELECT m.model_name || ' ' || m.model_version AS model, pm.*
    FROM mart.mart_model_performance_monthly pm JOIN dw.dim_model m USING (model_key) {w}
    ORDER BY pm.month_key, pm.model_key""", p)
if pm.empty:
    if lib.q("SELECT count(*) AS n FROM mart.mart_model_performance_monthly")["n"].iloc[0]:
        st.info("Không có tháng nào khớp bộ lọc: mô hình chỉ chấm giao dịch năm 2020. Mở rộng khoảng tháng hoặc bấm "
                "Đặt lại.")
    else:
        st.info("Chưa có kết quả đánh giá mô hình. Chạy batch năm 2020 rồi `python -m ccdw refresh-marts`.")
    st.stop()
pm["tháng"] = lib.month_dt(pm["month_key"])
as_of = pm["as_of_date"].max()
mature = pm[pm["is_mature"]]
summary = mature.groupby("model", as_index=False).agg(
    n_scored=("n_scored", "sum"), n_alerts=("n_alerts", "sum"), tp=("tp", "sum"), fp=("fp", "sum"),
    fn=("fn", "sum"), caught=("fraud_amount_caught", "sum"), known=("fraud_amount_known", "sum"))
summary["precision"] = summary["tp"] / (summary["tp"] + summary["fp"])
summary["recall"] = summary["tp"] / (summary["tp"] + summary["fn"])
summary["alert_rate"] = summary["n_alerts"] / summary["n_scored"]
summary["recall_amount"] = summary["caught"] / summary["known"]
lib.band([{"label": f"{r['model']}: recall", "value": f"{r['recall']:.1%}",
           "sub": f"precision {r['precision']:.1%}, alert rate {r['alert_rate']:.2%}\n"
                  f"recall theo tiền {r['recall_amount']:.1%}"}
          for _, r in summary.iterrows()],
         period=("Đánh giá tại", f"{pd.Timestamp(as_of):%d/%m/%Y}",
                 f"{mature['month_key'].nunique()} tháng đã mature"))
v2_rate = summary.loc[summary["model"].str.startswith("fraud_gbm v2"), "alert_rate"]
v2_txt = f"{v2_rate.iloc[0]:.2%}" if len(v2_rate) else "–"
st.caption("Chỉ tính hồ sơ CONFIRMED đã kết luận trước ngày đánh giá (point-in-time). Tháng chưa mature, tức chưa đủ "
           f"{LABEL_MATURITY_DAYS} ngày để nhãn về, được tô nền xám và vẽ điểm rỗng: không kết luận trên các tháng đó. "
           f"Ngân sách cảnh báo là {ALERT_RATE_TARGET:.2%} điểm huấn luyện; v2 cảnh báo thực tế {v2_txt} vì phân bố "
           "gian lận của giai đoạn chấm khác giai đoạn huấn luyện, nên ngưỡng theo phân vị điểm tự co lại khi rủi ro "
           "giảm.")


PAD = pd.Timedelta(days=15)


def chart(metric: str, title: str, fmt: str):
    fig = px.line(pm, x="tháng", y=metric, color="model", markers=True, color_discrete_map=lib.MODEL_COLOR,
                  title=title, labels={metric: "", "tháng": "", "model": ""})
    fig.update_yaxes(tickformat=fmt)
    fig.update_xaxes(tickformat="%m/%y", dtick="M3")
    imm = pm.loc[~pm["is_mature"], "tháng"]
    if len(imm):
        fig.add_vrect(x0=imm.min() - PAD, x1=imm.max() + PAD, fillcolor="rgba(128, 128, 128, 0.16)",
                      line_width=0, annotation_text="chưa mature", annotation_position="top left")
    for tr in fig.data:
        sub = pm[pm["model"] == tr.name]
        tr.marker.symbol = ["circle" if m else "circle-open" for m in sub["is_mature"]]
    fig.update_traces(hovertemplate="%{x|%m/%Y} · %{fullData.name}: %{y:" + fmt + "}<extra></extra>")
    return fig


a, b, c = st.columns(3, gap="large")
with a:
    lib.show(chart("precision", "Precision", ".0%"), height=300)
with b:
    lib.show(chart("recall", "Recall", ".0%"), height=300)
with c:
    lib.show(chart("alert_rate", "Alert rate", ".1%"), height=300)
st.caption("v1 là mô hình chính 01–06/2020 và chạy song song (shadow) với v2 trong 07–12/2020; v2 là mô hình chính "
           "07–12/2020; r1 chấm cả năm. Dải tóm tắt ở trên cộng mọi tháng mature của từng mô hình nên các mô hình "
           "không cùng kỳ; so sánh trực tiếp xem bảng dưới.")

lib.section("So sánh trên cùng giao dịch",
            "Chỉ lấy các tháng mature mà mọi mô hình đều chấm, nên các mô hình được đo trên đúng cùng một tập giao "
            "dịch và cùng nhãn.")
cnt = mature.groupby("month_key")["model"].nunique()
common = cnt[cnt == mature["model"].nunique()].index
h2h = mature[mature["month_key"].isin(common)].groupby("model", as_index=False).agg(
    n_scored=("n_scored", "sum"), n_alerts=("n_alerts", "sum"), tp=("tp", "sum"), fp=("fp", "sum"),
    fn=("fn", "sum"), caught=("fraud_amount_caught", "sum"), known=("fraud_amount_known", "sum"))
if h2h.empty:
    st.info("Trong khoảng tháng đang lọc không có tháng nào mọi mô hình cùng chấm.")
else:
    h2h["precision"] = h2h["tp"] / (h2h["tp"] + h2h["fp"])
    h2h["recall"] = h2h["tp"] / (h2h["tp"] + h2h["fn"])
    h2h["alert_rate"] = h2h["n_alerts"] / h2h["n_scored"]
    h2h["recall_amount"] = h2h["caught"] / h2h["known"]
    st.caption(f"Kỳ so sánh: {lib.month_label(min(common))} – {lib.month_label(max(common))} "
               f"({len(common)} tháng).")
    st.dataframe(h2h[["model", "n_scored", "n_alerts", "tp", "fp", "fn", "alert_rate", "precision", "recall",
                      "recall_amount"]], hide_index=True, width="stretch",
                 column_config={"model": "Mô hình", "n_scored": "Giao dịch", "n_alerts": "Cảnh báo",
                                "tp": "TP", "fp": "FP", "fn": "FN",
                                "alert_rate": st.column_config.NumberColumn("Alert rate", format="percent"),
                                "precision": st.column_config.NumberColumn("Precision", format="percent"),
                                "recall": st.column_config.NumberColumn("Recall", format="percent"),
                                "recall_amount": st.column_config.NumberColumn("Recall theo tiền",
                                                                               format="percent")})

lib.section("Phát hiện sớm hơn khiếu nại",
            "Trung vị số ngày từ giao dịch tới lúc khách báo, tính trên các vụ mô hình bắt được. Cảnh báo phát ra "
            "ngay trong ngày giao dịch nên sớm hơn khiếu nại đúng bằng khoảng này.")
lead = pm.pivot_table(index="month_key", columns="model", values="median_lead_days").reset_index()
lead["month_key"] = lead["month_key"].map(lib.month_label)
st.dataframe(lead.rename(columns={"month_key": "Tháng"}), hide_index=True, width="stretch")

lib.section("Danh mục mô hình", "dim_model lưu mỗi phiên bản một dòng (SCD2) kèm khoảng hiệu lực, ngưỡng và chỉ số "
                                "lúc huấn luyện.")
dm = lib.q("""SELECT model_key, model_name, model_version, algorithm, train_window_start, train_window_end,
                     label_cutoff, threshold, valid_from, valid_to, score_until, is_current, train_metrics,
                     artifact_path
              FROM dw.dim_model WHERE model_key > 0 ORDER BY model_key""")
dm["train_metrics"] = dm["train_metrics"].astype(str)
st.dataframe(dm, hide_index=True, width="stretch")
lib.table_toggle(pm.drop(columns="tháng"), "Bảng mart_model_performance_monthly")
