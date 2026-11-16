"""Kiểm thử đơn vị không cần CSDL cho phần ML: feature, early stopping, AP bootstrap, chọn cấu hình."""
from datetime import date

import numpy as np
import pandas as pd
import pytest
from sklearn.metrics import average_precision_score

from ccdw.checks import _last_util, _month_end
from ccdw.ml.features import FEATURE_LIST, MISSING_AS_NAN, prepare
from ccdw.ml.train import es_split
from ccdw.ml.tune import (
    REJECTED_FEATURES,
    ROUND3_FEATURES,
    _reference_hp,
    ap_sorter,
    budget_metrics,
    select,
    variant_features,
    weighted_ap,
)


def test_feature_list_includes_has_statement_and_nan_policy():
    assert "has_statement" in FEATURE_LIST and "util_last_statement" in FEATURE_LIST
    assert {"util_last_statement"} == MISSING_AS_NAN
    row = dict.fromkeys(FEATURE_LIST, 1) | {
        "distance_km": np.nan, "credit_limit": None, "card_tier": None, "category_code": "travel",
        "util_last_statement": np.nan, "has_statement": 0,
    }
    X = prepare(pd.DataFrame([row]), {"distance_km": 42.0, "credit_limit": 5000.0})
    assert X.loc[0, "distance_km"] == 42.0 and X.loc[0, "credit_limit"] == 5000.0
    assert np.isnan(X.loc[0, "util_last_statement"]) and X.loc[0, "has_statement"] == 0


def test_last_util_is_nan_without_statement():
    empty = pd.DataFrame({"statement_date": [], "utilization_ratio": []})
    assert np.isnan(_last_util({"st_before": empty}))
    st = pd.DataFrame({"statement_date": [date(2019, 1, 31), date(2019, 2, 28)],
                       "utilization_ratio": [0.2, 0.4]})
    assert _last_util({"st_before": st}) == pytest.approx(0.4)


def test_es_split_uses_matured_validation_window():
    ts = pd.Series(pd.date_range("2019-01-01", "2019-12-31", freq="D"))
    fit, val, (vs, ve) = es_split(ts, date(2019, 1, 1), date(2020, 1, 1), date(2020, 2, 1))
    assert (vs, ve) == (date(2019, 11, 3), date(2019, 12, 3))
    assert not (fit & val).any()
    assert ts[fit].max() < pd.Timestamp(vs) and ts[val].min() >= pd.Timestamp(vs)
    assert ts[val].max() < pd.Timestamp(ve)
    with pytest.raises(ValueError):
        es_split(ts, date(2019, 1, 1), date(2019, 2, 1), date(2019, 3, 1))


def test_weighted_ap_matches_sklearn_with_unit_weights():
    rng = np.random.default_rng(7)
    y = rng.integers(0, 2, size=200)
    y[0] = 1
    s = np.round(rng.random(200), 1)          # nhiều điểm bằng nhau để kiểm tra gộp ngưỡng
    got = weighted_ap(ap_sorter(y, s), np.ones(len(y)))
    assert got == pytest.approx(average_precision_score(y, s), abs=1e-12)


def test_select_requires_positive_ci():
    res = {"ref": {"ap": 0.80}, "a": {"ap": 0.81}}
    boot = {"ref": {"ci95": [0.0, 0.0], "ap_diff_vs_ref": 0.0},
            "a": {"ci95": [0.001, 0.02], "ap_diff_vs_ref": 0.01}}
    assert select(res, "ref", boot)[0] == "a"
    boot["a"]["ci95"] = [-0.01, 0.02]
    assert select(res, "ref", boot)[0] == "ref"


def test_variant_features_shapes():
    assert len(variant_features("pipeline")) == len(FEATURE_LIST)
    assert set(ROUND3_FEATURES) <= set(FEATURE_LIST)
    assert len(variant_features("bo_4_feature_vong3")) == len(FEATURE_LIST) - 4
    assert set(REJECTED_FEATURES) <= set(variant_features("them_2_feature_bi_loai"))
    assert _reference_hp().startswith("lr")


def test_budget_metrics_threshold_on_train_scores():
    per_fold = [{"s_tr": np.array([0.0, 0.5, 1.0]), "s_ev": np.array([0.1, 0.9]),
                 "y_ev": np.array([0, 1])}]
    r = budget_metrics(per_fold, 0.5)
    assert r == {"alert_rate": 0.5, "precision": 1.0, "recall": 1.0, "f1": 1.0,
                 "alerts": 1, "tp": 1, "pos": 1}


def test_month_end_vectorized():
    got = _month_end(pd.Series([202001, 202002, 202012]))
    assert list(got.dt.strftime("%Y-%m-%d")) == ["2020-01-31", "2020-02-29", "2020-12-31"]
