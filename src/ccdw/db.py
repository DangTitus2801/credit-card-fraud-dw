"""Kết nối CSDL theo role, chạy file SQL, nạp/đọc dữ liệu nhanh bằng COPY."""
import io
import re
from pathlib import Path

import pandas as pd
import psycopg
from sqlalchemy import create_engine

from ccdw.config import check_env, env

_ROLES = {
    "admin": ("PG_ADMIN_USER", "PG_ADMIN_PASSWORD"),
    "etl": ("ETL_USER", "ETL_PASSWORD"),
    "analyst": ("ANALYST_USER", "ANALYST_PASSWORD"),
}


def conninfo(role: str = "etl") -> str:
    check_env()
    u, p = _ROLES[role]
    return (f"host={env('PGHOST')} port={env('PGPORT')} dbname={env('PGDATABASE')} "
            f"user={env(u)} password={env(p)} application_name=ccdw_{role} connect_timeout=10")


def connect(role: str = "etl", autocommit: bool = False) -> psycopg.Connection:
    return psycopg.connect(conninfo(role), autocommit=autocommit)


def engine(role: str = "analyst"):
    check_env()
    u, p = _ROLES[role]
    url = (f"postgresql+psycopg://{env(u)}:{env(p)}@{env('PGHOST')}:{env('PGPORT')}/{env('PGDATABASE')}")
    # thời gian chờ kết nối giới hạn: CSDL tắt thì báo lỗi ngay thay vì treo
    return create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 10})


def _sql_literal_body(v: str) -> str:
    """Nội dung của literal '...': nhân đôi dấu nháy đơn."""
    return v.replace("'", "''")


def _sql_ident(v: str) -> str:
    """Định danh SQL: giữ nguyên nếu là tên thường (chữ thường, số, _), ngược lại bọc nháy kép."""
    if re.fullmatch(r"[a-z_][a-z0-9_$]*", v):
        return v
    return '"' + v.replace('"', '""') + '"'


def render_sql(text: str) -> str:
    """Thay {{BIẾN}} bằng giá trị trong .env (tên role, mật khẩu).

    '{{BIẾN}}' nằm trong nháy đơn là literal (thoát dấu nháy); {{BIẾN}} đứng trần là định danh (tên role).
    """
    def sub(m: re.Match) -> str:
        if m.group(1):
            return "'" + _sql_literal_body(env(m.group(1))) + "'"
        return _sql_ident(env(m.group(2)))

    # một lượt thay duy nhất: giá trị đã chèn (có thể chứa "{{") không bị thay tiếp
    return re.sub(r"'\{\{(\w+)\}\}'|\{\{(\w+)\}\}", sub, text)


def run_sql_file(conn: psycopg.Connection, path: Path) -> None:
    """Chạy cả file SQL (nhiều câu lệnh, không tham số) – giao thức simple query."""
    sql = render_sql(Path(path).read_text(encoding="utf-8"))
    with conn.cursor() as cur:
        cur.execute(sql.encode("utf-8"))


def read_df(conn: psycopg.Connection, sql: str, params=None) -> pd.DataFrame:
    with conn.cursor() as cur:
        cur.execute(sql, params)
        cols = [d.name for d in cur.description]
        return pd.DataFrame(cur.fetchall(), columns=cols)


def scalar(conn: psycopg.Connection, sql: str, params=None):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        row = cur.fetchone()
        return None if row is None else row[0]


def copy_df(conn: psycopg.Connection, df: pd.DataFrame, table: str, columns=None) -> int:
    """Nạp DataFrame bằng COPY ... FROM STDIN (CSV). Trả số dòng."""
    columns = list(columns or df.columns)
    buf = io.StringIO()
    df[columns].to_csv(buf, index=False, header=False, na_rep="\\N")
    buf.seek(0)
    cols = ", ".join(columns)
    with conn.cursor() as cur, cur.copy(f"COPY {table} ({cols}) FROM STDIN WITH (FORMAT csv, NULL '\\N')") as cp:
        while chunk := buf.read(1 << 20):
            cp.write(chunk)
    return len(df)


def copy_file(conn: psycopg.Connection, path: Path, table: str, columns: list[str]) -> int:
    """COPY một file CSV có header vào bảng; trả số dòng nạp."""
    cols = ", ".join(columns)
    with conn.cursor() as cur:
        with (cur.copy(f"COPY {table} ({cols}) FROM STDIN WITH (FORMAT csv, HEADER true)") as cp,
              open(path, "rb") as f):
            while chunk := f.read(1 << 20):
                cp.write(chunk)
        return cur.rowcount


def fetch_dicts(conn: psycopg.Connection, sql: str, params=None) -> list[dict]:
    """Trả list[dict] với kiểu Python gốc (không qua pandas/numpy – an toàn khi đưa lại làm tham số)."""
    from psycopg.rows import dict_row
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def copy_query_df(conn: psycopg.Connection, sql: str, dtype=None) -> pd.DataFrame:
    """Đọc kết quả truy vấn lớn qua COPY ... TO STDOUT (nhanh, ít bộ nhớ hơn fetchall).
    Truy vấn không được chứa tham số – chỉ chèn giá trị đã kiểm soát (ngày)."""
    buf = io.BytesIO()
    with conn.cursor() as cur, cur.copy(f"COPY ({sql}) TO STDOUT WITH (FORMAT csv, HEADER true)") as cp:
        for data in cp:
            buf.write(data)
    buf.seek(0)
    return pd.read_csv(buf, dtype=dtype, keep_default_na=True)
