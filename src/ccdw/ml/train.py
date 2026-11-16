"""Huấn luyện fraud_gbm (HistGradientBoostingClassifier) và đăng ký phiên bản vào dw.dim_model.

Chỉ đọc dữ liệu trong kho; nhãn = hồ sơ CONFIRMED có resolved_date trước mốc label_cutoff của phiên bản.
Số vòng boosting chọn bằng early stopping trên một tập kiểm định theo thời gian nằm trong cửa sổ huấn luyện,
rồi huấn luyện lại trên toàn cửa sổ với đúng số vòng đó (fit_gbm).
"""
import json
import time
from datetime import date, timedelta

import joblib
import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.inspection import permutation_importance
from sklearn.metrics import average_precision_score, roc_auc_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OrdinalEncoder

from ccdw.config import (
    ALERT_RATE_TARGET,
    ES_VAL_DAYS,
    GBM_MAX_ITER,
    GBM_N_ITER_NO_CHANGE,
    GBM_PARAMS,
    GBM_REFIT,
    LABEL_MATURITY_DAYS,
    MODEL_SCHEDULE,
    MODELS_DIR,
    RESULTS_DIR,
    SEED,
)
from ccdw.db import connect, read_df, scalar
from ccdw.ml.features import CATEGORICAL_FEATURES, FEATURE_LIST, compute_features, prepare, training_medians

MODEL_NAME = "fraud_gbm"
ALGORITHM = "HistGradientBoostingClassifier"


def make_prep(features: list[str] | None = None) -> ColumnTransformer:
    """Mã hóa thứ tự cho cột phân loại (giá trị lạ → NaN = thiếu); số và nhị phân đưa thẳng vào cây."""
    features = list(FEATURE_LIST if features is None else features)
    cats = [c for c in features if c in CATEGORICAL_FEATURES]
    rest = [c for c in features if c not in CATEGORICAL_FEATURES]
    return ColumnTransformer([
        ("cat", OrdinalEncoder(handle_unknown="use_encoded_value", unknown_value=np.nan,
                               encoded_missing_value=np.nan), cats),
        ("num", "passthrough", rest),
    ], verbose_feature_names_out=False)


def make_classifier(params: dict | None = None, *, max_iter: int, early_stopping: bool,
                    n_cat: int = len(CATEGORICAL_FEATURES)) -> HistGradientBoostingClassifier:
    """Bộ phân loại với siêu tham số GBM_PARAMS (hoặc params); cột phân loại nằm ở n_cat cột đầu."""
    p = dict(GBM_PARAMS if params is None else params)
    return HistGradientBoostingClassifier(max_iter=max_iter, early_stopping=early_stopping,
                                          n_iter_no_change=GBM_N_ITER_NO_CHANGE, scoring="loss",
                                          categorical_features=list(range(n_cat)), random_state=SEED, **p)


def build_pipeline(params: dict | None = None, max_iter: int = GBM_MAX_ITER,
                   features: list[str] | None = None) -> Pipeline:
    """Pipeline số vòng cố định, không early stopping (dùng sau khi đã chọn số vòng)."""
    features = list(FEATURE_LIST if features is None else features)
    n_cat = sum(c in CATEGORICAL_FEATURES for c in features)
    return Pipeline([("prep", make_prep(features)),
                     ("clf", make_classifier(params, max_iter=max_iter, early_stopping=False, n_cat=n_cat))])


def es_split(ts: pd.Series, train_start: date, train_end: date, label_cutoff: date):
    """Tách cửa sổ huấn luyện thành phần khớp và tập kiểm định theo thời gian cho early stopping.

    Tập kiểm định = ES_VAL_DAYS ngày, kết thúc LABEL_MATURITY_DAYS ngày trước label_cutoff để nhãn (lấy theo cùng
    label_cutoff) đã chín; phần khớp = mọi giao dịch trước tập kiểm định. Giao dịch từ cuối tập kiểm định tới
    train_end (nhãn chưa chín) không dùng ở bước này nhưng vẫn vào lần huấn luyện lại.
    Trả (mask_khớp, mask_kiểm_định, (val_start, val_end)).
    """
    val_end = label_cutoff - timedelta(days=LABEL_MATURITY_DAYS)
    val_start = val_end - timedelta(days=ES_VAL_DAYS)
    if val_end > train_end or val_start <= train_start:
        raise ValueError(f"Cửa sổ [{train_start}, {train_end}) với mốc nhãn {label_cutoff} không chứa được "
                         f"tập kiểm định [{val_start}, {val_end})")
    t = pd.Series(pd.to_datetime(ts))
    t0, vs, ve, t1 = (pd.Timestamp(x) for x in (train_start, val_start, val_end, train_end))
    if (t < t0).any() or (t >= t1).any():
        raise ValueError("Có giao dịch nằm ngoài cửa sổ huấn luyện")
    fit_mask = (t < vs).to_numpy()
    val_mask = ((t >= vs) & (t < ve)).to_numpy()
    return fit_mask, val_mask, (val_start, val_end)


def _staged_proba(clf: HistGradientBoostingClassifier, X, n_iter: int) -> np.ndarray:
    """Xác suất lớp dương của mô hình sau đúng n_iter vòng đầu."""
    for i, p in enumerate(clf.staged_predict_proba(X), start=1):
        if i == n_iter:
            return p[:, 1]
    raise ValueError(f"Mô hình chỉ có {clf.n_iter_} vòng < {n_iter}")


def fit_gbm(X: pd.DataFrame, y, ts: pd.Series, train_start: date, train_end: date, label_cutoff: date,
            params: dict | None = None, refit: bool = GBM_REFIT) -> tuple[Pipeline, dict]:
    """Chọn số vòng bằng early stopping theo thời gian, rồi huấn luyện mô hình cuối với đúng số vòng đó.

    refit=True: mô hình cuối học trên toàn cửa sổ; False: chỉ trên phần khớp (tức mô hình early stopping cắt
    đúng ở vòng tốt nhất). Cùng dữ liệu, cùng thứ tự dòng → cùng mô hình (không có bước ngẫu nhiên).
    """
    y = np.asarray(y)
    fit_m, val_m, (vs, ve) = es_split(ts, train_start, train_end, label_cutoff)
    if y[fit_m].sum() == 0 or y[val_m].sum() == 0:
        raise RuntimeError(f"Phần khớp hoặc tập kiểm định [{vs}, {ve}) không có nhãn dương")
    features = list(X.columns)
    n_cat = sum(c in CATEGORICAL_FEATURES for c in features)
    prep = make_prep(features)
    Xf = prep.fit_transform(X[fit_m])
    Xv = prep.transform(X[val_m])
    es = make_classifier(params, max_iter=GBM_MAX_ITER, early_stopping=True, n_cat=n_cat)
    es.fit(Xf, y[fit_m], X_val=Xv, y_val=y[val_m])
    # validation_score_[i] = −log-loss kiểm định sau i vòng (phần tử 0: trước vòng đầu)
    best = max(int(np.argmax(es.validation_score_)), 1)
    p_val = _staged_proba(es, Xv, best)
    info = {
        "es_val_window": [str(vs), str(ve)],
        "es_fit_n": int(fit_m.sum()), "es_val_n": int(val_m.sum()), "es_val_pos": int(y[val_m].sum()),
        "es_iters_run": int(es.n_iter_), "es_best_iter": best,
        "es_val_logloss": round(float(-es.validation_score_[best]), 6),
        "es_val_ap": round(float(average_precision_score(y[val_m], p_val)), 5),
        "es_val_auc": round(float(roc_auc_score(y[val_m], p_val)), 5),
        "refit_full_window": bool(refit), "n_iter": best,
    }
    final = build_pipeline(params, max_iter=best, features=features)
    if refit:
        final.fit(X, y)
    else:
        final.fit(X[fit_m], y[fit_m])
    return final, info


def feature_importance(pipe: Pipeline, X, y, n: int = 60000) -> dict:
    """Permutation importance (giảm AP khi xáo một feature) trên mẫu tập huấn luyện."""
    rng = np.random.default_rng([SEED, 13])
    idx = rng.choice(len(X), size=min(n, len(X)), replace=False)
    r = permutation_importance(pipe, X.iloc[idx], y[idx], scoring="average_precision", n_repeats=3,
                               random_state=SEED)
    return dict(sorted(((c, round(float(v), 4)) for c, v in zip(X.columns, r.importances_mean, strict=True)),
                       key=lambda kv: -kv[1]))


def confirmed_labels(conn, cutoff: date) -> set[str]:
    df = read_df(conn, """
        SELECT c.trans_num FROM dw.fact_fraud_case c
        JOIN dw.dim_date r ON r.date_key = c.resolved_date_key
        WHERE c.is_confirmed AND r.full_date < %s""", (cutoff,))
    return set(df["trans_num"])


def train(version: str) -> dict:
    t0 = time.perf_counter()
    cfg = MODEL_SCHEDULE[version]
    with connect("etl") as conn:
        loaded_to = scalar(conn, "SELECT last_value FROM audit.watermark WHERE source_system = 's1'")
        need = cfg["label_cutoff"] - timedelta(days=1)
        if loaded_to is None or date.fromisoformat(loaded_to) < need:
            raise RuntimeError(f"Kho mới nạp tới {loaded_to}; cần nạp xong {need} trước khi train {version}")
        if loaded_to and date.fromisoformat(loaded_to) > need:
            print(f"[train {version}] cảnh báo: kho đã nạp tới {loaded_to} > {need}; "
                  "feature và nhãn vẫn lọc theo mốc nên không rò rỉ")
        df = compute_features(conn, cfg["train_start"], cfg["train_end"])
        # thứ tự dòng cố định để kết quả không phụ thuộc thứ tự Postgres trả về (đổi theo kế hoạch thực thi)
        df = df.sort_values(["txn_ts", "trans_num"], kind="stable").reset_index(drop=True)
        pos = confirmed_labels(conn, cfg["label_cutoff"])
        y = df["trans_num"].isin(pos).astype(int).to_numpy()
        medians = training_medians(df)
        X = prepare(df, medians)
        pipe, es_info = fit_gbm(X, y, df["txn_ts"], cfg["train_start"], cfg["train_end"], cfg["label_cutoff"])
        p = pipe.predict_proba(X)[:, 1]
        thr = float(np.quantile(p, 1 - ALERT_RATE_TARGET))
        alert = p >= thr
        tp = int((alert & (y == 1)).sum())
        # auc, ap, *_at_thr, alert_rate: trên chính tập huấn luyện (in-sample); es_*: tập kiểm định theo thời gian
        metrics = {
            "auc": round(float(roc_auc_score(y, p)), 5),
            "ap": round(float(average_precision_score(y, p)), 5),
            "precision_at_thr": round(tp / max(int(alert.sum()), 1), 5),
            "recall_at_thr": round(tp / max(int(y.sum()), 1), 5),
            "alert_rate": round(float(alert.mean()), 5),
            "n_train": int(len(y)), "n_pos": int(y.sum()),
            **es_info,
        }
        MODELS_DIR.mkdir(parents=True, exist_ok=True)
        artifact = MODELS_DIR / f"{MODEL_NAME}_{version}.joblib"
        joblib.dump({"pipeline": pipe, "medians": medians, "threshold": thr, "version": version}, artifact)

        with conn.cursor() as cur:
            cur.execute("SELECT model_key FROM dw.dim_model WHERE model_name = %(name)s AND model_version = %(v)s",
                        {"name": MODEL_NAME, "v": version})
            if cur.fetchone():
                # huấn luyện lại cùng phiên bản (chạy lại): cập nhật thông số, giữ nguyên khoảng hiệu lực
                cur.execute("""
                    UPDATE dw.dim_model SET threshold = %(thr)s, train_metrics = %(m)s, artifact_path = %(a)s,
                                            algorithm = %(alg)s, load_ts = now()
                    WHERE model_name = %(name)s AND model_version = %(v)s""",
                            {"thr": round(thr, 5), "m": json.dumps(metrics), "a": f"models/{artifact.name}",
                             "alg": ALGORITHM, "name": MODEL_NAME, "v": version})
            else:
                vf = cfg["valid_from"]
                cur.execute("""
                    UPDATE dw.dim_model SET valid_to = %(vf)s, is_current = false
                    WHERE model_name = %(name)s AND is_current""", {"vf": vf, "name": MODEL_NAME})
                cur.execute("SELECT coalesce(max(version), 0) + 1 FROM dw.dim_model WHERE model_name = %(name)s",
                            {"name": MODEL_NAME})
                ver_no = cur.fetchone()[0]
                cur.execute("""
                    INSERT INTO dw.dim_model (model_name, model_version, algorithm, train_window_start,
                        train_window_end, label_cutoff, threshold, feature_list, train_metrics, artifact_path,
                        valid_from, valid_to, score_until, is_current, version)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, '9999-12-31', %s, true, %s)""",
                            (MODEL_NAME, version, ALGORITHM, cfg["train_start"], cfg["train_end"], cfg["label_cutoff"],
                             round(thr, 5), FEATURE_LIST, json.dumps(metrics), f"models/{artifact.name}", vf,
                             cfg.get("score_until"), ver_no))
        conn.commit()

    importance = feature_importance(pipe, X, y)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out = {"model": MODEL_NAME, "algorithm": ALGORITHM, "version": version,
           "train_window": [str(cfg["train_start"]), str(cfg["train_end"])],
           "label_cutoff": str(cfg["label_cutoff"]), "threshold": round(thr, 6),
           "params": {**GBM_PARAMS, "n_iter": es_info["n_iter"], "max_iter_cap": GBM_MAX_ITER,
                      "n_iter_no_change": GBM_N_ITER_NO_CHANGE, "es_val_days": ES_VAL_DAYS},
           "train_metrics": metrics, "medians": medians,
           "permutation_importance_ap": importance}
    (RESULTS_DIR / f"model_{version}.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    print(f"[train {version}] n={metrics['n_train']:,} pos={metrics['n_pos']:,} vòng={metrics['n_iter']} "
          f"(kiểm định {es_info['es_val_window'][0]}→{es_info['es_val_window'][1]}: ap={metrics['es_val_ap']}) "
          f"ap_train={metrics['ap']} thr={thr:.4f} ({time.perf_counter() - t0:.1f}s)")
    return out
