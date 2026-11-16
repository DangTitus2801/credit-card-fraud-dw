"""Tiện ích chung cho dashboard: kết nối analyst, cache truy vấn, bộ lọc, khung trang, dải tóm tắt, kiểu biểu đồ."""
import html
import sys
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
ASSETS = Path(__file__).resolve().parent / "assets"
sys.path.insert(0, str(ROOT / "src"))

from sqlalchemy import text  # noqa: E402

from ccdw.db import engine  # noqa: E402

# ---- màu: mỗi thực thể (kênh, mô hình…) giữ cố định một màu trên mọi biểu đồ ----
BLUE, ORANGE, AQUA, YELLOW, MAGENTA, GREEN, VIOLET, RED = (
    "#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948")
CATEGORICAL = [BLUE, ORANGE, AQUA, YELLOW, MAGENTA, GREEN, VIOLET, RED]
SEQ_BLUE = ["#cde2fb", "#9ec5f4", "#6da7ec", "#3987e5", "#256abf", "#184f95", "#0d366b"]
CHANNEL_COLOR = {"Trực tuyến": BLUE, "Tại điểm bán": ORANGE}
MODEL_COLOR = {"fraud_gbm v1": BLUE, "fraud_gbm v2": ORANGE, "rule_baseline r1": AQUA}
# màu trạng thái chỉ dùng khi màu mang nghĩa tốt/xấu, luôn đi kèm nhãn chữ
STATUS = {"good": "#0ca30c", "warning": "#fab219", "serious": "#ec835a", "critical": "#d03b3b"}
GRID_LINE = "rgba(128, 128, 128, 0.22)"   # đọc được trên cả nền sáng và nền tối
FONT = "Be Vietnam Pro, Segoe UI, sans-serif"
PLOT_CONFIG = {"scrollZoom": False, "displaylogo": False}   # cuộn trang không bị biểu đồ/bản đồ "nuốt"

# định dạng cột bảng: có dấu phân cách hàng nghìn
MONEY_COL = {"format": "dollar"}
COUNT_COL = {"format": "localized"}


@st.cache_resource
def _engine():
    return engine("analyst")


@st.cache_data(ttl=600, show_spinner=False)
def q(sql: str, params: dict | None = None) -> pd.DataFrame:
    with _engine().connect() as c:
        return pd.read_sql(text(sql), c, params=params or {})


# ---------------------------------------------------------------- khung trang

CSS = """
[data-testid="stMainBlockContainer"] { padding-top: 2.4rem; padding-bottom: 4rem; max-width: 1360px; }
h1 { letter-spacing: -0.02em; }
h3 { margin-top: 1.9rem; padding-top: 1rem; border-top: 1px solid rgba(128, 128, 128, 0.22); }
.ccdw-lead { margin: -0.4rem 0 1.1rem; max-width: 76ch; opacity: 0.72; line-height: 1.55; }
.ccdw-chart-title { font-weight: 600; font-size: 0.98rem; margin: 0.2rem 0 -0.2rem; }

/* dải tóm tắt kiểu đầu bản sao kê: kỳ báo cáo bên trái, các chỉ số bên phải */
.ccdw-band { display: flex; flex-wrap: wrap; background: #16304f; color: #f3f6fa; border-radius: 10px;
             margin: 0.4rem 0 1.4rem; overflow: hidden; }
.ccdw-band > div { padding: 1rem 1.4rem 1.05rem; min-width: 150px; }
.ccdw-band .period { background: #10253e; flex: 0 0 auto; display: flex; flex-direction: column;
                     justify-content: center; }
.ccdw-band .kpi { flex: 1 1 0; border-left: 1px solid rgba(255, 255, 255, 0.12); }
.ccdw-band .period + .kpi { border-left: none; }
.ccdw-band .lbl { font-size: 0.8rem; color: #b8c6d9; line-height: 1.3; }
.ccdw-band .val { font-size: 1.75rem; font-weight: 600; letter-spacing: -0.015em; line-height: 1.2;
                  margin-top: 0.3rem; color: #ffffff; white-space: nowrap; }
.ccdw-band .period .val { font-size: 1.15rem; }
.ccdw-band .sub { font-size: 0.78rem; color: #93a8c2; margin-top: 0.15rem; line-height: 1.35; }
.ccdw-band .spark { display: flex; align-items: flex-end; gap: 2px; height: 24px; max-width: 150px;
                    margin-top: 0.55rem; }
.ccdw-band .spark i { flex: 1 1 0; background: #4f7bb0; border-radius: 1px 1px 0 0; }
.ccdw-band .spark i:last-child { background: #cfe0f6; }
@media (max-width: 760px) {
  .ccdw-band .kpi { flex: 1 1 45%; border-left: none; border-top: 1px solid rgba(255, 255, 255, 0.12); }
  .ccdw-band .period { flex: 1 1 100%; }
  .ccdw-band .val { font-size: 1.4rem; }
}
"""


def setup() -> None:
    """Gọi một lần mỗi lần chạy (trong Home.py): logo, CSS chung, chú thích nguồn ở thanh bên."""
    st.logo(str(ASSETS / "logo.svg"), icon_image=str(ASSETS / "icon.svg"), size="large")
    st.html(f"<style>{CSS}</style>")
    st.sidebar.caption("Đọc từ kho `dw` và `mart` bằng role chỉ đọc `analyst`; số liệu được cache 10 phút.")


def header(title: str, lead: str | None = None) -> None:
    st.title(title)
    if lead:
        st.html(f'<p class="ccdw-lead">{html.escape(lead)}</p>')


def section(title: str, lead: str | None = None) -> None:
    st.subheader(title)
    if lead:
        st.html(f'<p class="ccdw-lead">{html.escape(lead)}</p>')


def spark(values) -> str:
    """Cột xu hướng nhỏ theo tháng cho dải tóm tắt (div thuần: st.html lọc bỏ svg); cột cuối là kỳ gần nhất."""
    v = [float(x) for x in values if pd.notna(x)]
    if len(v) < 2:
        return ""
    lo, hi = min(v), max(v)
    span = (hi - lo) or 1.0
    bars = "".join(f'<i style="height:{18 + 82 * (y - lo) / span:.0f}%"></i>' for y in v)
    return f'<div class="spark" aria-hidden="true">{bars}</div>'


def band(items: list[dict], period: tuple[str, str, str | None] | None = None) -> None:
    """Dải tóm tắt đầu trang. items: {label, value, sub?, spark?}; period: (nhãn, giá trị, dòng phụ)."""
    cells = []
    if period:
        lbl, val, sub = period
        cells.append(f'<div class="period"><div class="lbl">{html.escape(lbl)}</div>'
                     f'<div class="val">{html.escape(val)}</div>'
                     + (f'<div class="sub">{html.escape(sub)}</div>' if sub else "") + "</div>")
    cells.extend(f'<div class="kpi"><div class="lbl">{html.escape(it["label"])}</div>'
                 f'<div class="val">{html.escape(str(it["value"]))}</div>'
                 + (f'<div class="sub">{html.escape(it["sub"]).replace(chr(10), "<br>")}</div>'
                    if it.get("sub") else "")
                 + (spark(it["spark"]) if it.get("spark") is not None else "") + "</div>"
                 for it in items)
    st.html(f'<div class="ccdw-band" role="group" aria-label="Tóm tắt">{"".join(cells)}</div>')


def period_of(f: dict) -> tuple[str, str, str]:
    """Ô "Kỳ báo cáo" của dải tóm tắt theo bộ lọc tháng."""
    m0, m1 = int(f["m_from"]), int(f["m_to"])
    n = (m1 // 100 - m0 // 100) * 12 + m1 % 100 - m0 % 100 + 1
    return "Kỳ báo cáo", f"{month_label(m0)} – {month_label(m1)}", f"{n} tháng"


# ---------------------------------------------------------------- biểu đồ

def style(fig: go.Figure, height: int = 360, legend: bool = True) -> go.Figure:
    fig.update_layout(
        template="plotly_white", height=height, colorway=CATEGORICAL,
        margin=dict(l=8, r=8, t=48, b=8), font=dict(family=FONT, size=13),
        hoverlabel=dict(font=dict(family=FONT, size=13)),
        legend=dict(orientation="h", yanchor="top", y=-0.16, x=0, title=None) if legend else None,
        showlegend=legend, barcornerradius=4,
        bargap=0.32 if fig.layout.bargap is None else fig.layout.bargap,   # trang có thể đặt riêng trước khi gọi
    )
    # không ép màu chữ: để theme sáng/tối của Streamlit tự chọn cho dễ đọc
    fig.update_xaxes(showgrid=False, linecolor=GRID_LINE, title_font=dict(size=12))
    fig.update_yaxes(gridcolor=GRID_LINE, zeroline=False, title_font=dict(size=12))
    fig.update_traces(selector=dict(type="scatter"), line=dict(width=2), marker=dict(size=8))
    fig.update_traces(selector=dict(type="bar"), marker_line_width=0)
    return fig


def show(fig: go.Figure, height: int = 360, legend: bool = True) -> None:
    """Tiêu đề biểu đồ in phía trên bằng HTML (theme Streamlit tự đặt chú giải ở mép trên, đè lên tiêu đề)."""
    title = fig.layout.title.text
    if title:
        st.html(f'<div class="ccdw-chart-title">{html.escape(title)}</div>')
    fig.update_layout(title=None)
    style(fig, height=height, legend=legend)
    fig.update_layout(margin=dict(t=24))
    st.plotly_chart(fig, width="stretch", config=PLOT_CONFIG)


def month_label(mk) -> str:
    mk = int(mk)
    return f"{mk % 100:02d}/{mk // 100}"


def month_dt(s: pd.Series) -> pd.Series:
    return pd.to_datetime(s.astype(int).astype(str), format="%Y%m")


def money(x: float) -> str:
    x = float(x or 0)
    if abs(x) >= 1e6:
        return f"${x / 1e6:,.2f} triệu"
    if abs(x) >= 1e3:
        return f"${x / 1e3:,.1f} nghìn"
    return f"${x:,.2f}"


def money_cols(*names: str) -> dict:
    return {n: st.column_config.NumberColumn(**MONEY_COL) for n in names}


def count_cols(*names: str) -> dict:
    return {n: st.column_config.NumberColumn(**COUNT_COL) for n in names}


# ---------------------------------------------------------------- bộ lọc chung

@st.cache_data(ttl=600, show_spinner=False)
def _options() -> dict:
    return {
        "month": q("SELECT DISTINCT month_key FROM mart.agg_portfolio_monthly ORDER BY 1")["month_key"].tolist(),
        "state": q("SELECT DISTINCT customer_state FROM mart.agg_portfolio_monthly ORDER BY 1")
        ["customer_state"].tolist(),
        "group": q("SELECT DISTINCT category_group_vi FROM dw.dim_category WHERE category_key > 0 ORDER BY 1")
        ["category_group_vi"].tolist(),
        "channel": q("SELECT DISTINCT channel_vi FROM dw.dim_category WHERE category_key > 0 ORDER BY 1")
        ["channel_vi"].tolist(),
        "tier": q("SELECT DISTINCT card_tier FROM dw.dim_card WHERE card_key > 0 AND card_tier <> 'Unknown' "
                  "ORDER BY 1")["card_tier"].tolist(),
    }


_LABEL = {"state": "Bang", "group": "Nhóm ngành", "channel": "Kênh", "tier": "Hạng thẻ"}


def _keep(key: str) -> None:
    """Lưu giá trị bộ lọc ra khóa riêng: widget bị xóa khi đổi trang, khóa riêng thì còn."""
    st.session_state["_" + key] = st.session_state[key]


def _reset(keys: list[str], defaults: dict) -> None:
    for k in keys:
        st.session_state[k] = st.session_state["_" + k] = defaults[k]


def filters(applies: tuple = ("month", "state", "group", "channel", "tier")) -> dict:
    """Hàng bộ lọc trên đầu trang, chỉ gồm các bộ lọc trang này dùng được; giá trị giữ nguyên khi đổi trang."""
    o = _options()
    if not o["month"]:
        st.warning("Kho chưa có dữ liệu. Chạy `python -m ccdw run-all` rồi tải lại trang.")
        st.stop()
    defaults = {"f_month": (o["month"][0], o["month"][-1]), "f_state": [], "f_group": [], "f_channel": [],
                "f_tier": []}
    keys = ["f_" + a for a in applies]
    for k in keys:
        if k not in st.session_state:
            st.session_state[k] = st.session_state.get("_" + k, defaults[k])
    if keys:
        widths = [2.6 if k == "f_month" else 1.25 for k in keys] + [0.8]
        cols = st.columns(widths, vertical_alignment="bottom")
        for c, k in zip(cols, keys, strict=False):
            if k == "f_month":
                # value chỉ để widget ở chế độ khoảng (2 đầu mút); giá trị thật lấy từ session_state
                c.select_slider("Khoảng tháng", options=o["month"], value=defaults[k], format_func=month_label, key=k,
                                on_change=_keep, args=(k,))
            else:
                c.multiselect(_LABEL[k[2:]], o[k[2:]], placeholder="Tất cả", key=k, on_change=_keep, args=(k,))
        changed = any(st.session_state[k] != defaults[k] for k in keys)
        cols[-1].button("Đặt lại", on_click=_reset, args=(keys, defaults), disabled=not changed,
                        type="tertiary", icon=":material/restart_alt:", width="stretch")
    m0, m1 = st.session_state.get("f_month", defaults["f_month"])
    return {"m_from": m0, "m_to": m1, "states": st.session_state.get("f_state", []),
            "groups": st.session_state.get("f_group", []), "channels": st.session_state.get("f_channel", []),
            "tiers": st.session_state.get("f_tier", [])}


def where(f: dict, month_col="month_key", state_col=None, cat_alias=None, tier_col=None) -> tuple[str, dict]:
    """Sinh mệnh đề WHERE + tham số từ bộ lọc (chỉ các cột được truyền vào)."""
    conds = [f"{month_col} BETWEEN :m_from AND :m_to"] if month_col else []
    p = {"m_from": int(f["m_from"]), "m_to": int(f["m_to"])}
    if state_col and f["states"]:
        conds.append(f"{state_col} = ANY(:states)")
        p["states"] = list(f["states"])
    if cat_alias and f["groups"]:
        conds.append(f"{cat_alias}.category_group_vi = ANY(:groups)")
        p["groups"] = list(f["groups"])
    if cat_alias and f["channels"]:
        conds.append(f"{cat_alias}.channel_vi = ANY(:channels)")
        p["channels"] = list(f["channels"])
    if tier_col and f["tiers"]:
        conds.append(f"{tier_col} = ANY(:tiers)")
        p["tiers"] = list(f["tiers"])
    return ("WHERE " + " AND ".join(conds)) if conds else "", p


def table_toggle(df: pd.DataFrame, label="Xem bảng số liệu") -> None:
    """Bảng số liệu gốc của biểu đồ; cột số nguyên/tiền có dấu phân cách hàng nghìn."""
    cfg = {}
    for c in df.columns:
        if c.endswith("_key") or not pd.api.types.is_numeric_dtype(df[c]):
            continue
        if any(k in c for k in ("amount", "balance", "limit", "usd", "purchases")):
            cfg[c] = st.column_config.NumberColumn(**MONEY_COL)
        elif pd.api.types.is_integer_dtype(df[c]):
            cfg[c] = st.column_config.NumberColumn(**COUNT_COL)
    with st.expander(label, icon=":material/table_view:"):
        st.dataframe(df, width="stretch", hide_index=True, column_config=cfg)
