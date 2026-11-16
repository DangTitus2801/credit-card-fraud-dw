"""Kiểm thử đơn vị không cần CSDL: quy tắc tích hợp R1–R9 và luật r1."""
from datetime import date, datetime

import pandas as pd
import pytest

from ccdw.etl import conform


def test_r1_timestamp_and_unix():
    assert conform.r1_txn_ts("2019-01-01 00:00:18") == datetime(2019, 1, 1, 0, 0, 18)
    assert conform.r1_unix_consistent("2019-01-01 00:00:18", 1325376018)


def test_r2_merchant_prefix():
    name, code = conform.r2_merchant("fraud_Rippin, Kub and Mann")
    assert name == "Rippin, Kub and Mann" and code == "RIPPIN, KUB AND MANN"


def test_r3_token_mask():
    pan = "2703186189652095"
    assert len(conform.r3_token(pan, "salt")) == 64
    assert conform.r3_token(pan, "salt") != conform.r3_token(pan, "other")
    m = conform.r3_mask(pan)
    assert m.startswith("270318") and m.endswith("2095") and pan not in m


def test_r4_r5_r6():
    assert conform.r4_gender("Nữ") == "F" and conform.r4_gender("M") == "M"
    assert conform.r5_date_key(date(2020, 3, 15)) == 20200315
    assert conform.r6_cents(12345) == 123.45


def test_r9_haversine_zero():
    assert conform.r9_haversine(10, 20, 10, 20) == pytest.approx(0)


def test_rule_baseline_bits():
    from ccdw.ml.rules import apply_rules
    df = pd.DataFrame({"amount_usd": [5.0, 900.0], "amt_ratio_30d": [1.0, 8.0], "is_night": [0, 1],
                       "txn_cnt_1h": [0, 6], "category_code": ["grocery_pos", "shopping_net"],
                       "is_online": [0, 1], "log_amount": [1.8, 6.8], "txn_cnt_24h": [1, 10],
                       "amt_sum_24h": [5.0, 3000.0], "is_new_merchant": [0, 1]})
    r = apply_rules(df)
    assert not r["alert_flag"].iloc[0] and r["alert_flag"].iloc[1]


def test_r4_r5_s3_formats():
    """S3: giới tính 1/0, ngày dd/mm/yyyy; ngày không tồn tại hoặc sai định dạng thì báo lỗi (DQ09)."""
    assert [conform.r4_gender(v) for v in ("1", "0", "X")] == ["M", "F", "U"]
    assert conform.r5_date("05/03/2019", dayfirst=True) == date(2019, 3, 5)
    for bad in ("31/02/2019", "2019-03-05"):
        with pytest.raises(ValueError):
            conform.r5_date(bad, dayfirst=True)
