"""init-db: tạo CSDL bằng cách chạy sql/00–60 theo thứ tự tên file, tài khoản admin."""
import time

from ccdw.config import SQL_DIR, US_HOLIDAYS
from ccdw.db import connect, run_sql_file, scalar

SCHEMAS = ["perf", "ml", "mart", "dw", "audit", "stg", "src_core"]


def init_db(drop: bool = False) -> None:
    t0 = time.perf_counter()
    with connect("admin") as conn:
        exists = scalar(conn, "SELECT count(*) FROM pg_namespace WHERE nspname = 'dw'")
        if exists and not drop:
            print("[init-db] schema dw đã tồn tại – dùng --drop để xóa và tạo lại")
            return
        if drop:
            with conn.cursor() as cur:
                for s in SCHEMAS:
                    cur.execute(f"DROP SCHEMA IF EXISTS {s} CASCADE")
        files = sorted(p for p in SQL_DIR.glob("*.sql"))
        for f in files:
            run_sql_file(conn, f)
        with conn.cursor() as cur:
            cur.execute("UPDATE dw.dim_date SET is_us_holiday = true WHERE full_date = ANY(%s::date[])",
                        (US_HOLIDAYS,))
        conn.commit()
    print(f"[init-db] chạy {len(files)} file SQL ({time.perf_counter() - t0:.2f}s)")
