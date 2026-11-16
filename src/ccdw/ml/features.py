"""Gọi ml.compute_features và chuẩn bị ma trận feature.

Không dùng các cột gây rò rỉ nhãn: merchant_name, merchant_key, trans_num, card_token, cột của fact_fraud_case / S5.
"""
from datetime import date, datetime

import numpy as np
import pandas as pd

from ccdw.db import copy_query_df

NUMERIC_FEATURES = ["log_amount", "amt_ratio_30d", "txn_cnt_1h", "txn_cnt_24h", "amt_sum_24h",
                    "secs_since_prev_txn", "hour", "day_of_week", "distance_km", "customer_age",
                    "util_last_statement", "credit_limit",
                    "amt_z_30d", "amt_max_24h", "night_cnt_24h", "hi_amt_cnt_24h"]
CATEGORICAL_FEATURES = ["category_code", "card_tier"]
BINARY_FEATURES = ["is_night", "is_online", "is_new_merchant", "has_statement"]
FEATURE_LIST = NUMERIC_FEATURES + CATEGORICAL_FEATURES + BINARY_FEATURES
FORBIDDEN = {"merchant_name", "merchant_key", "trans_num", "card_token", "cc_num", "is_fraud"}
# Cột được để trống (NaN) khi chưa có thông tin; HistGradientBoosting học riêng nhánh cho giá trị thiếu
MISSING_AS_NAN = {"util_last_statement"}   # NULL = thẻ chưa có sao kê nào trước ngày giao dịch

_BOOL = {"t": 1, "f": 0, "true": 1, "false": 0}


def _ts(x) -> str:
    if isinstance(x, datetime):
        return x.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(x, date):
        return x.isoformat()
    raise TypeError("p_from/p_to phải là date hoặc datetime")


def compute_features(conn, p_from, p_to) -> pd.DataFrame:
    """Feature của mọi giao dịch có txn_ts ∈ [p_from, p_to)."""
    sql = f"SELECT * FROM ml.compute_features('{_ts(p_from)}'::timestamp, '{_ts(p_to)}'::timestamp)"
    df = copy_query_df(conn, sql, dtype={"trans_num": str, "card_id": str, "category_code": str,
                                          "card_tier": str})
    for c in BINARY_FEATURES:
        df[c] = df[c].map(_BOOL).astype("int8")
    df["txn_ts"] = pd.to_datetime(df["txn_ts"])
    return df


def prepare(df: pd.DataFrame, medians: dict, features: list[str] | None = None) -> pd.DataFrame:
    """Điền giá trị thiếu theo trung vị huấn luyện; trả bảng chỉ gồm các cột feature (mặc định FEATURE_LIST).

    Cột trong MISSING_AS_NAN giữ NaN (thiếu có nghĩa riêng, không điền).
    """
    features = list(FEATURE_LIST if features is None else features)
    assert not FORBIDDEN & set(features)
    X = df[features].copy()
    for c in ["distance_km", "credit_limit"]:
        if c in X:
            X[c] = X[c].astype(float).fillna(medians[c])
    for c in features:
        if c not in CATEGORICAL_FEATURES:
            X[c] = X[c].astype(float)
    if "card_tier" in X:
        X["card_tier"] = X["card_tier"].fillna("Unknown").astype(str)
    if "category_code" in X:
        X["category_code"] = X["category_code"].astype(str)
    return X


def training_medians(df: pd.DataFrame) -> dict:
    return {c: float(np.nanmedian(df[c].astype(float))) for c in ["distance_km", "credit_limit"]}
