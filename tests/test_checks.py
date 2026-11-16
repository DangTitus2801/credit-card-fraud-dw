"""pytest gọi lại đúng các hàm T01–T11 của ccdw.checks."""
import pytest

from ccdw.checks import CHECKS

# Mọi test trong file này cần CSDL đã nạp
pytestmark = pytest.mark.usefixtures("db_ready")


@pytest.mark.parametrize("code", [c for c in CHECKS if c != "T03"])
def test_check(code):
    ok, detail = CHECKS[code][1]()
    assert ok, detail


@pytest.mark.slow
def test_t03_idempotent():
    """Chạy lại 3 batch bằng --force – chậm và ghi vào kho, chỉ chạy khi gọi `pytest -m slow`."""
    ok, detail = CHECKS["T03"][1]()
    assert ok, detail
