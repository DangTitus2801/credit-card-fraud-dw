"""Extract: xác định file và dòng nguồn thuộc cửa sổ thời gian của batch."""
import calendar
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

import pandas as pd

from ccdw.config import DATA_START, S1_DIR, S3_FILE, S4_DIR, S5_FILE


def days(d_from: date, d_to: date):
    d = d_from
    while d <= d_to:
        yield d
        d += timedelta(days=1)


def s1_files(d_from: date, d_to: date) -> list[Path]:
    """File S1 theo ngày trong cửa sổ (bỏ qua ngày không có file, ví dụ 2020-02-29)."""
    out = []
    for d in days(d_from, d_to):
        p = S1_DIR / f"txn_{d:%Y%m%d}.csv"
        if p.exists():
            out.append(p)
    return out


def is_month_end(d: date) -> bool:
    return d.day == calendar.monthrange(d.year, d.month)[1]


def s4_month(d_to: date) -> str | None:
    """Batch chứa ngày cuối tháng → nhận file S4 của tháng đó."""
    return f"{d_to:%Y%m}" if is_month_end(d_to) else None


def s4_frame(kind: str, ym: str) -> tuple[pd.DataFrame, str] | None:
    name = f"{kind}_{ym}.csv"
    p = S4_DIR / name
    if not p.exists():
        return None
    df = pd.read_csv(p, dtype=str, keep_default_na=False)
    df["source_row_no"] = range(1, len(df) + 1)
    return df, name


@lru_cache(maxsize=1)
def _s5_all() -> pd.DataFrame:
    df = pd.read_csv(S5_FILE, dtype=str, keep_default_na=False)
    df["source_row_no"] = range(1, len(df) + 1)
    return df


def s5_frame(d_from: date, d_to: date) -> pd.DataFrame:
    df = _s5_all()
    m = (df["event_date"] >= d_from.isoformat()) & (df["event_date"] <= d_to.isoformat())
    return df[m]


S3_DATES = ["submitted_date", "decision_date", "issued_date", "activated_date"]


def _dmy(s: pd.Series) -> pd.Series:
    return pd.to_datetime(s.where(s.str.fullmatch(r"\d{2}/\d{2}/\d{4}")), format="%d/%m/%Y", errors="coerce")


@lru_cache(maxsize=1)
def _s3_all() -> tuple[pd.DataFrame, dict[str, pd.Series]]:
    """Đọc file S3 một lần cho cả lượt chạy; trả (bảng gốc, các cột mốc ngày đã đọc thành datetime)."""
    df = pd.read_excel(S3_FILE, sheet_name="applications", dtype=str, keep_default_na=False)
    df["source_row_no"] = range(1, len(df) + 1)
    return df, {c: _dmy(df[c]) for c in S3_DATES}


def s3_frame(d_from: date, d_to: date) -> pd.DataFrame:
    """Hồ sơ S3 có ít nhất một mốc trong cửa sổ batch, chỉ giữ các mốc đã xảy ra đến d_to.

    File Excel là bản xuất trạng thái cuối cùng; che các mốc sau d_to để batch thấy đúng trạng thái tại ngày
    nghiệp vụ. Batch đầu tiên không có cận dưới; hồ sơ không đọc được ngày nào cũng vào batch đầu để bị DQ09 loại.
    """
    base, parsed = _s3_all()
    df = base.copy()
    hi, lo = pd.Timestamp(d_to), pd.Timestamp(d_from)
    first = d_from <= DATA_START
    in_win = pd.Series(False, index=df.index)
    for p in parsed.values():
        in_win |= (p <= hi) & (first | (p >= lo))
    if first:
        in_win |= pd.concat(parsed.values(), axis=1).isna().all(axis=1)
    for c, p in parsed.items():
        df.loc[p > hi, c] = ""
    df.loc[df["decision_date"] == "", ["decision", "approved_limit"]] = ""
    df.loc[df["issued_date"] == "", "card_id"] = ""
    return df[in_win]


def s2_window(d_from: date, d_to: date) -> tuple[str, str]:
    """Cửa sổ batch S2 [lo, hi); batch đầu tiên không có cận dưới (thẻ có thể phát hành từ 2017).

    Bảng SCD1 lọc theo created_at/updated_at; bảng lịch sử SCD2 lọc theo khoảng hiệu lực valid_from/valid_to.
    """
    lo = "-infinity" if d_from <= DATA_START else d_from.isoformat()
    hi = (d_to + timedelta(days=1)).isoformat()
    return lo, hi


# Bảng S2 → (bảng stg, câu SELECT với %(lo)s, %(hi)s)
S2_QUERIES = {
    # khách mới (created_at) và khách có thay đổi (updated_at) – thay đổi SCD1 sau ngày tạo cũng vào kho;
    # vẫn giữ created_at vì updated_at của khách đã đổi địa chỉ/nghề nằm sau ngày tạo
    "customer": ("stg.s2_customer", """
        SELECT c.*, %(batch)s FROM src_core.customer c
        WHERE c.created_at < %(hi)s
          AND (c.created_at >= %(lo)s OR (c.updated_at >= %(lo)s AND c.updated_at < %(hi)s))"""),
    # Lịch sử SCD2: lấy mọi phiên bản có hiệu lực trong cửa sổ (kể cả dòng bị đóng tại mốc trong cửa sổ).
    # Chỉ lọc updated_at sẽ bỏ sót dòng INITIAL khi nó bị đóng ở tương lai và dòng đóng khi chạy lại batch.
    "customer_address_history": ("stg.s2_customer_address_history", """
        SELECT a.*, %(batch)s FROM src_core.customer_address_history a
        WHERE a.valid_from < %(hi)s
          AND (a.valid_to IS NULL OR a.valid_to > %(lo)s)"""),
    "customer_job_history": ("stg.s2_customer_job_history", """
        SELECT j.*, %(batch)s FROM src_core.customer_job_history j
        WHERE j.valid_from < %(hi)s
          AND (j.valid_to IS NULL OR j.valid_to > %(lo)s)"""),
    "customer_credit_profile": ("stg.s2_customer_credit_profile", """
        SELECT p.*, %(batch)s FROM src_core.customer_credit_profile p
        WHERE p.updated_at >= %(lo)s AND p.updated_at < %(hi)s"""),
    # thẻ mới (NEW) và thẻ đổi trạng thái (STATUS) – trạng thái lấy theo nhật ký tại cuối cửa sổ
    "card": ("stg.s2_card", """
        WITH st AS (
            SELECT DISTINCT ON (card_id) card_id, status, changed_at
            FROM src_core.card_status_event WHERE changed_at < %(hi)s
            ORDER BY card_id, changed_at DESC
        )
        SELECT c.card_id, c.customer_id, c.pan_token, c.pan_masked, c.card_tier, c.credit_limit, c.issue_date,
               coalesce(st.status, 'ACTIVE'), c.created_at,
               greatest(c.created_at, st.changed_at),
               CASE WHEN c.created_at >= %(lo)s THEN 'NEW' ELSE 'STATUS' END, %(batch)s
        FROM src_core.card c
        LEFT JOIN st ON st.card_id = c.card_id
        WHERE c.created_at < %(hi)s
          AND (c.created_at >= %(lo)s OR (st.changed_at >= %(lo)s AND st.changed_at < %(hi)s))"""),
    "credit_limit_history": ("stg.s2_credit_limit_history", """
        SELECT l.*, %(batch)s FROM src_core.credit_limit_history l
        WHERE l.valid_from < %(hi)s
          AND (l.valid_to IS NULL OR l.valid_to > %(lo)s)"""),
}
