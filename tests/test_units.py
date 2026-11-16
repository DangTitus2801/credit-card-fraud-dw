"""Kiểm thử đơn vị không cần CSDL: tiện ích batch, sinh billing S4, luật r1, chuẩn bị feature."""
from datetime import date

import numpy as np
import pandas as pd
import pytest

from ccdw.etl.batch import ReconcileError, StepTimer, _month_ranges, _reconcile
from ccdw.etl.extract import days, is_month_end, s2_window, s4_month
from ccdw.generate.s4_billing import _min_due
from ccdw.ml.features import FEATURE_LIST, FORBIDDEN, prepare
from ccdw.ml.rules import apply_rules


def test_step_timer_accumulates():
    t = StepTimer()
    with t("a"):
        pass
    with t("a"):
        pass
    with t("b"):
        pass
    assert set(t.secs) == {"a", "b"} and all(v >= 0 for v in t.secs.values())


def test_step_timer_records_on_error():
    t = StepTimer()
    with pytest.raises(ValueError), t("x"):
        raise ValueError
    assert "x" in t.secs


def test_month_ranges_cover_year_without_gaps():
    r = list(_month_ranges(date(2019, 1, 1), date(2019, 12, 31)))
    assert len(r) == 12 and r[0] == (date(2019, 1, 1), date(2019, 1, 31)) and r[1][1] == date(2019, 2, 28)
    assert all((b - a).days >= 0 for a, b in r)
    assert all((r[i + 1][0] - r[i][1]).days == 1 for i in range(11))


def test_reconcile_detects_lost_rows():
    ok = {"tx": {"in": 10, "inserted": 7, "existing": 3}, "app": {"in": 2}, "n_conformed": 10, "n_reject": 1,
          "n_reject_s3": 0}
    _reconcile({"s1": 11, "s3": 2}, ok)
    with pytest.raises(ReconcileError):
        _reconcile({"s1": 12, "s3": 2}, ok)
    with pytest.raises(ReconcileError):
        _reconcile({"s1": 11, "s3": 3}, ok)


def test_extract_windows():
    assert list(days(date(2020, 2, 27), date(2020, 3, 1)))[-1] == date(2020, 3, 1)
    assert is_month_end(date(2020, 2, 29)) and not is_month_end(date(2019, 2, 27))
    assert s4_month(date(2020, 2, 29)) == "202002" and s4_month(date(2020, 2, 28)) is None
    assert s2_window(date(2019, 1, 1), date(2019, 1, 31)) == ("-infinity", "2019-02-01")
    assert s2_window(date(2020, 5, 3), date(2020, 5, 3)) == ("2020-05-03", "2020-05-04")


def test_min_due_rules():
    assert _min_due(0, 100_000) == 0
    assert _min_due(10_000, 100_000) == 2_500                 # sàn 25 USD
    assert _min_due(200_000, 1_000_000) == 10_000             # 5% dư nợ
    assert _min_due(120_000, 100_000) == 6_000 + 20_000       # 5% + toàn bộ phần vượt hạn mức


def test_rule_baseline_bits():
    df = pd.DataFrame({"amount_usd": ["600", "10"], "amt_ratio_30d": [6.0, 1.0], "is_night": [1, 0],
                       "txn_cnt_1h": [5, 0], "is_online": [1, 0]})
    r = apply_rules(df)
    assert r["rule_hits"].tolist() == [15, 0]
    assert r["alert_flag"].tolist() == [True, False] and r["score"].tolist() == [1.0, 0.0]


def test_prepare_fills_and_never_uses_forbidden_columns():
    assert not FORBIDDEN & set(FEATURE_LIST)
    row = dict.fromkeys(FEATURE_LIST, 1) | {"distance_km": np.nan, "credit_limit": None, "card_tier": None,
                                               "category_code": "travel", "merchant_name": "x"}
    X = prepare(pd.DataFrame([row]), {"distance_km": 42.0, "credit_limit": 5000.0})
    assert list(X.columns) == FEATURE_LIST
    assert X.loc[0, "distance_km"] == 42.0 and X.loc[0, "credit_limit"] == 5000.0
    assert X.loc[0, "card_tier"] == "Unknown"
