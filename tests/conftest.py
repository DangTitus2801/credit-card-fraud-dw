import os

import pytest


@pytest.fixture(scope="session")
def db_ready():
    """Kiểm tra CSDL đã chạy và kho đã nạp; chỉ dùng cho các test cần CSDL.

    Mặc định bỏ qua (skip) kèm lý do khi CSDL chưa sẵn sàng; đặt CCDW_REQUIRE_DB=1 để báo lỗi (fail) thay vì skip.
    """
    require = os.environ.get("CCDW_REQUIRE_DB") == "1"
    stop = pytest.fail if require else pytest.skip
    try:
        from ccdw.db import connect, scalar
        with connect("admin") as c:
            n = scalar(c, "SELECT count(*) FROM dw.fact_card_transaction")
    except Exception as e:
        stop(f"CSDL chưa sẵn sàng (container ccdw-imp-db chưa chạy hoặc sai cấu hình kết nối): {e}")
    if not n:
        stop("Kho rỗng: chạy `python -m ccdw run-all` trước")
