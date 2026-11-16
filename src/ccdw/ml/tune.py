"""Chọn cấu hình fraud_gbm chỉ trên dữ liệu 2019 – không chạm giai đoạn chấm điểm/báo cáo 2020.

Hai fold kiểu "rolling origin", mỗi fold mô phỏng đúng lịch của một phiên bản mô hình (train_end = mốc nhãn − 1 tháng,
mô hình dùng từ mốc nhãn):

    fold | huấn luyện (nhãn: resolved < mốc) | mốc nhãn   | kiểm định (nhãn: resolved < 2020-01-01)
    F1   | 2019-01-01 → 2019-05-31           | 2019-07-01 | 2019-07-01 → 2019-08-31
    F2   | 2019-01-01 → 2019-07-31           | 2019-09-01 | 2019-09-01 → 2019-10-31

Giao dịch kiểm định muộn nhất (31/10) có 62 ngày ≥ LABEL_MATURITY_DAYS để nhãn về. Mỗi cấu hình được huấn luyện bằng
đúng thủ tục của pipeline (`train.fit_gbm`: early stopping theo thời gian rồi huấn luyện lại), ngưỡng = phân vị
điểm trên cửa sổ huấn luyện như `train.train`.

Quy tắc chọn (cố định trước khi chạy):
  1. Chỉ số chính: AP trung bình hai fold. Ứng viên có AP cao nhất chỉ thay cấu hình tham chiếu khi khoảng tin cậy
     95% (bootstrap theo thẻ, ghép cặp, N_BOOT lần) của chênh lệch AP so với tham chiếu nằm hẳn trên 0; nếu không,
     giữ tham chiếu (khác biệt không phân biệt được với nhiễu).
     Bước 1 – siêu tham số và thủ tục (huấn luyện lại hay không), tham chiếu = cấu hình đang dùng + huấn luyện lại.
     Bước 2 – bộ feature với cấu hình bước 1, tham chiếu = bộ feature của pipeline (util_last_statement NaN khi
     chưa có sao kê).
  2. Ngân sách cảnh báo: mức có F1 (gộp hai fold, ngưỡng theo phân vị điểm huấn luyện) cao nhất.
"""
import json
import time
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import average_precision_score
from sklearn.pipeline import Pipeline

from ccdw.config import ALERT_RATE_TARGET, GBM_PARAMS, GBM_REFIT, LABEL_MATURITY_DAYS, RESULTS_DIR, SCORING_START, SEED
from ccdw.db import connect, read_df
from ccdw.ml.features import CATEGORICAL_FEATURES, FEATURE_LIST, compute_features, prepare, training_medians
from ccdw.ml.train import fit_gbm, make_prep

FOLDS = [
    {"name": "F1", "train_start": date(2019, 1, 1), "train_end": date(2019, 6, 1), "label_cutoff": date(2019, 7, 1),
     "eval_start": date(2019, 7, 1), "eval_end": date(2019, 9, 1)},
    {"name": "F2", "train_start": date(2019, 1, 1), "train_end": date(2019, 8, 1), "label_cutoff": date(2019, 9, 1),
     "eval_start": date(2019, 9, 1), "eval_end": date(2019, 11, 1)},
]
EVAL_LABEL_CUTOFF = date(2020, 1, 1)   # nhãn của giai đoạn kiểm định: hồ sơ CONFIRMED có resolved_date < mốc này
BUDGETS = (0.0025, 0.005, 0.0075, 0.01)
N_BOOT = 300


def _hp(lr, leaves, l2, msl):
    return {"learning_rate": lr, "max_leaf_nodes": leaves, "l2_regularization": l2, "min_samples_leaf": msl}


# Lưới siêu tham số: cấu hình đang dùng, cấu hình cũ (≈ mặc định sklearn) và các lựa chọn đổi từng chiều quanh đó
HP_GRID = {
    "lr0.03_15la_l2-1_msl200": _hp(0.03, 15, 1.0, 200),
    "lr0.1_31la_l2-0_msl20": _hp(0.1, 31, 0.0, 20),
    "lr0.05_31la_l2-1_msl200": _hp(0.05, 31, 1.0, 200),
    "lr0.03_31la_l2-1_msl200": _hp(0.03, 31, 1.0, 200),
    "lr0.03_7la_l2-1_msl200": _hp(0.03, 7, 1.0, 200),
    "lr0.1_15la_l2-1_msl200": _hp(0.1, 15, 1.0, 200),
    "lr0.01_15la_l2-1_msl200": _hp(0.01, 15, 1.0, 200),
    "lr0.03_15la_l2-0_msl200": _hp(0.03, 15, 0.0, 200),
    "lr0.03_15la_l2-10_msl200": _hp(0.03, 15, 10.0, 200),
    "lr0.03_15la_l2-1_msl50": _hp(0.03, 15, 1.0, 50),
    "lr0.03_15la_l2-1_msl500": _hp(0.03, 15, 1.0, 500),
}
ROUND3_FEATURES = ["amt_z_30d", "amt_max_24h", "night_cnt_24h", "hi_amt_cnt_24h"]
REJECTED_FEATURES = ["cat_amt_ratio_90d", "card_age_days"]
FEATURE_VARIANTS = {
    "pipeline": "22 feature của pipeline; util_last_statement = NaN khi chưa có sao kê",
    "util_dien_0": "như pipeline nhưng util_last_statement thiếu → 0 (cách cũ)",
    "bo_4_feature_vong3": "bỏ amt_z_30d, amt_max_24h, night_cnt_24h, hi_amt_cnt_24h (18 feature cũ)",
    "them_2_feature_bi_loai": "thêm cat_amt_ratio_90d và card_age_days (2 feature vòng 3 đã loại)",
}


def _reference_hp() -> str:
    for k, v in HP_GRID.items():
        if v == GBM_PARAMS:
            return k
    raise RuntimeError("GBM_PARAMS không có trong HP_GRID")


def check_no_2020() -> None:
    """Bảo đảm thiết kế không dùng giao dịch hay nhãn của giai đoạn chấm điểm."""
    assert EVAL_LABEL_CUTOFF <= SCORING_START
    for f in FOLDS:
        assert f["train_start"] < f["train_end"] < f["label_cutoff"] <= f["eval_start"] < f["eval_end"]
        assert f["eval_end"] - timedelta(days=1) + timedelta(days=LABEL_MATURITY_DAYS) <= EVAL_LABEL_CUTOFF
        assert f["eval_end"] <= SCORING_START


# ---------- AP có trọng số (bootstrap nhanh) ----------
def ap_sorter(y: np.ndarray, s: np.ndarray):
    """Sắp sẵn điểm giảm dần và vị trí cuối mỗi nhóm điểm bằng nhau để tính AP nhiều lần với trọng số khác nhau."""
    o = np.argsort(-s, kind="stable")
    ss = s[o]
    last = np.r_[np.flatnonzero(np.diff(ss) != 0), len(ss) - 1]
    return o, np.asarray(y)[o].astype(float), last


def weighted_ap(sorter, w: np.ndarray) -> float:
    """AP với trọng số mẫu, cùng định nghĩa average_precision_score (điểm bằng nhau gộp thành một ngưỡng)."""
    o, ys, last = sorter
    ws = np.asarray(w, dtype=float)[o]
    tp = np.cumsum(ws * ys)[last]
    tot = np.cumsum(ws)[last]
    if tp[-1] <= 0:
        return float("nan")
    prec = np.divide(tp, tot, out=np.zeros_like(tp), where=tot > 0)
    return float(np.sum(np.diff(np.r_[0.0, tp / tp[-1]]) * prec))


def paired_bootstrap(results: dict, ref: str, cards: list[np.ndarray], n_boot: int = N_BOOT) -> dict:
    """Chênh lệch AP trung bình (ứng viên − tham chiếu) và khoảng tin cậy 95%, bootstrap theo thẻ (cụm), ghép cặp."""
    codes, uniq = pd.factorize(np.concatenate(cards))
    splits = np.cumsum([len(c) for c in cards])[:-1]
    fold_codes = np.split(codes, splits)
    sorters = {k: [ap_sorter(y, s) for y, s in r["eval_scores"]] for k, r in results.items()}
    rng = np.random.default_rng([SEED, 2019])
    draws = {k: np.empty(n_boot) for k in results}
    for b in range(n_boot):
        mult = np.bincount(rng.integers(0, len(uniq), len(uniq)), minlength=len(uniq)).astype(float)
        ws = [mult[fc] for fc in fold_codes]
        for k, srt in sorters.items():
            draws[k][b] = np.mean([weighted_ap(s, w) for s, w in zip(srt, ws, strict=True)])
    out = {}
    for k in results:
        d = draws[k] - draws[ref]
        out[k] = {"ap_diff_vs_ref": round(float(results[k]["ap"] - results[ref]["ap"]), 5),
                  "ci95": [round(float(np.quantile(d, 0.025)), 5), round(float(np.quantile(d, 0.975)), 5)]}
    return out


def select(results: dict, ref: str, boot: dict) -> tuple[str, str]:
    """Quy tắc 1: AP cao nhất, chỉ thay tham chiếu khi CI95 của chênh lệch nằm hẳn trên 0."""
    best = max(results, key=lambda k: (results[k]["ap"], k == ref))
    if best == ref:
        return ref, f"{ref} có AP cao nhất"
    lo = boot[best]["ci95"][0]
    if lo > 0:
        return best, f"{best} hơn tham chiếu {boot[best]['ap_diff_vs_ref']:+.4f} AP, CI95 dưới {lo:+.4f} > 0"
    return ref, (f"{best} cao nhất (+{boot[best]['ap_diff_vs_ref']:.4f} AP) nhưng CI95 dưới {lo:+.4f} ≤ 0 "
                 f"→ giữ tham chiếu {ref}")


# ---------- dữ liệu ----------
def add_rejected_features(df: pd.DataFrame, issue: pd.DataFrame) -> pd.DataFrame:
    """Hai feature đã thử ở vòng 3: tỷ lệ số tiền so với trung bình 90 ngày trước của cùng thẻ trong cùng ngành
    (không có lịch sử → 1) và tuổi thẻ tính bằng ngày từ ngày phát hành. Chỉ dùng dữ liệu trước giao dịch."""
    d = df[["card_id", "category_code", "txn_ts", "amount_usd"]].copy()
    d["amount_usd"] = d["amount_usd"].astype(float)
    d["_i"] = np.arange(len(d))
    d = d.sort_values(["card_id", "category_code", "txn_ts", "_i"], kind="stable")
    m = (d.groupby(["card_id", "category_code"], sort=False)
         .rolling("90D", on="txn_ts", closed="left")["amount_usd"].mean())
    # d đã sắp theo (thẻ, ngành, thời điểm) nên kết quả rolling (nối các nhóm theo thứ tự xuất hiện) khớp từng dòng
    d["avg90"] = m.to_numpy()
    d = d.sort_values("_i")
    out = df.copy()
    out["cat_amt_ratio_90d"] = (d["amount_usd"] / d["avg90"]).replace([np.inf, -np.inf], np.nan).fillna(1.0).to_numpy()
    iss = out["card_key"].map(issue.set_index("card_key")["issue_date"])
    out["card_age_days"] = (out["txn_ts"].dt.normalize() - pd.to_datetime(iss)).dt.days.astype(float)
    return out


def load_2019(conn) -> tuple[pd.DataFrame, pd.DataFrame]:
    check_no_2020()
    t_from = min(f["train_start"] for f in FOLDS)
    t_to = max(f["eval_end"] for f in FOLDS)
    df = compute_features(conn, t_from, t_to)
    assert df["txn_ts"].max() < pd.Timestamp(SCORING_START)
    df = df.sort_values(["txn_ts", "trans_num"], kind="stable").reset_index(drop=True)
    lab = read_df(conn, """
        SELECT c.trans_num, min(r.full_date) AS resolved_date FROM dw.fact_fraud_case c
        JOIN dw.dim_date r ON r.date_key = c.resolved_date_key
        WHERE c.is_confirmed AND r.full_date < %s GROUP BY c.trans_num""", (EVAL_LABEL_CUTOFF,))
    lab["resolved_date"] = pd.to_datetime(lab["resolved_date"])
    issue = read_df(conn, "SELECT card_key, issue_date FROM dw.dim_card")
    return add_rejected_features(df, issue), lab


def variant_features(variant: str) -> list[str]:
    if variant == "bo_4_feature_vong3":
        return [c for c in FEATURE_LIST if c not in ROUND3_FEATURES]
    if variant == "them_2_feature_bi_loai":
        return FEATURE_LIST + REJECTED_FEATURES
    return list(FEATURE_LIST)


def variant_matrix(df: pd.DataFrame, variant: str, medians: dict) -> pd.DataFrame:
    X = prepare(df, medians, variant_features(variant))
    if variant == "util_dien_0":
        X["util_last_statement"] = X["util_last_statement"].fillna(0.0)
    return X


# ---------- huấn luyện một ứng viên ----------
def _fit_old_procedure(X, y, params: dict):
    """Thủ tục trước đây: 300 vòng, early stopping tách ngẫu nhiên 10% (không kích hoạt trong thực tế)."""
    cats = [c for c in X.columns if c in CATEGORICAL_FEATURES]
    clf = HistGradientBoostingClassifier(max_iter=300, n_iter_no_change=30, categorical_features=list(range(len(cats))),
                                         random_state=SEED, **params)
    return Pipeline([("prep", make_prep(list(X.columns))), ("clf", clf)]).fit(X, y), {"n_iter": None}


def run_candidate(df, lab, variant: str, hp: str, procedure: str) -> dict:
    """procedure: 'es_refit' | 'es_khong_refit' | 'cu_300_vong'. Trả điểm kiểm định, điểm huấn luyện, thông tin ES."""
    t0 = time.perf_counter()
    per_fold = []
    for f in FOLDS:
        ts = df["txn_ts"]
        tr = ((ts >= pd.Timestamp(f["train_start"])) & (ts < pd.Timestamp(f["train_end"]))).to_numpy()
        ev = ((ts >= pd.Timestamp(f["eval_start"])) & (ts < pd.Timestamp(f["eval_end"]))).to_numpy()
        pos_tr = set(lab.loc[lab["resolved_date"] < pd.Timestamp(f["label_cutoff"]), "trans_num"])
        pos_ev = set(lab["trans_num"])
        d_tr, d_ev = df[tr].reset_index(drop=True), df[ev].reset_index(drop=True)
        y_tr = d_tr["trans_num"].isin(pos_tr).astype(int).to_numpy()
        y_ev = d_ev["trans_num"].isin(pos_ev).astype(int).to_numpy()
        med = training_medians(d_tr)
        X_tr, X_ev = variant_matrix(d_tr, variant, med), variant_matrix(d_ev, variant, med)
        if procedure == "cu_300_vong":
            pipe, info = _fit_old_procedure(X_tr, y_tr, HP_GRID[hp])
        else:
            pipe, info = fit_gbm(X_tr, y_tr, d_tr["txn_ts"], f["train_start"], f["train_end"], f["label_cutoff"],
                                 params=HP_GRID[hp], refit=(procedure == "es_refit"))
        per_fold.append({"fold": f["name"], "y_ev": y_ev, "s_ev": pipe.predict_proba(X_ev)[:, 1],
                         "s_tr": pipe.predict_proba(X_tr)[:, 1], "cards": d_ev["card_id"].to_numpy(),
                         "n_iter": info.get("n_iter"), "es_val_ap": info.get("es_val_ap"),
                         "es_iters_run": info.get("es_iters_run")})
    aps = [float(average_precision_score(p["y_ev"], p["s_ev"])) for p in per_fold]
    res = {"variant": variant, "hp": hp, "procedure": procedure, "ap": float(np.mean(aps)),
           "ap_folds": [round(a, 5) for a in aps], "n_iter_folds": [p["n_iter"] for p in per_fold],
           "es_val_ap_folds": [p["es_val_ap"] for p in per_fold], "secs": round(time.perf_counter() - t0, 1),
           "eval_scores": [(p["y_ev"], p["s_ev"]) for p in per_fold], "_folds": per_fold}
    res.update({f"{k}_at_{ALERT_RATE_TARGET:g}": v for k, v in budget_metrics(per_fold, ALERT_RATE_TARGET).items()})
    return res


def budget_metrics(per_fold: list[dict], budget: float) -> dict:
    """Gộp hai fold: ngưỡng mỗi fold = phân vị (1 − budget) điểm trên cửa sổ huấn luyện của fold đó."""
    n = a = tp = pos = 0
    for p in per_fold:
        thr = float(np.quantile(p["s_tr"], 1 - budget))
        alert = p["s_ev"] >= thr
        n += len(alert)
        a += int(alert.sum())
        tp += int((alert & (p["y_ev"] == 1)).sum())
        pos += int(p["y_ev"].sum())
    prec, rec = tp / max(a, 1), tp / max(pos, 1)
    return {"alert_rate": round(a / n, 5), "precision": round(prec, 4), "recall": round(rec, 4),
            "f1": round(2 * prec * rec / (prec + rec), 4) if prec + rec else 0.0, "alerts": a, "tp": tp, "pos": pos}


def _public(r: dict) -> dict:
    return {k: (round(v, 5) if isinstance(v, float) else v) for k, v in r.items()
            if k not in ("eval_scores", "_folds")}


def _key(variant: str, hp: str, procedure: str) -> str:
    return f"{hp}|{variant}|{procedure}"


def run_tune(out_path=None) -> dict:
    t0 = time.perf_counter()
    ref_hp = _reference_hp()
    ref_proc = "es_refit" if GBM_REFIT else "es_khong_refit"
    with connect("etl") as conn:
        df, lab = load_2019(conn)
    print(f"[tune] {len(df):,} giao dịch {df['txn_ts'].min():%Y-%m-%d} → {df['txn_ts'].max():%Y-%m-%d}; "
          f"{len(lab):,} hồ sơ CONFIRMED resolved < {EVAL_LABEL_CUTOFF} ({time.perf_counter() - t0:.0f}s)")

    def run(variant, hp, proc, bag):
        r = run_candidate(df, lab, variant, hp, proc)
        bag[_key(variant, hp, proc)] = r
        print(f"[tune] {_key(variant, hp, proc):58s} AP={r['ap']:.4f} {r['ap_folds']} vòng={r['n_iter_folds']} "
              f"P/R@{ALERT_RATE_TARGET:g}={r[f'precision_at_{ALERT_RATE_TARGET:g}']}/"
              f"{r[f'recall_at_{ALERT_RATE_TARGET:g}']} ({r['secs']}s)", flush=True)

    # bước 1: siêu tham số × thủ tục, bộ feature của pipeline
    s1 = {}
    for hp in HP_GRID:
        for proc in ("es_refit", "es_khong_refit"):
            run("pipeline", hp, proc, s1)
    run("pipeline", ref_hp, "cu_300_vong", s1)
    ref1 = _key("pipeline", ref_hp, ref_proc)
    cards = [p["cards"] for p in s1[ref1]["_folds"]]
    boot1 = paired_bootstrap(s1, ref1, cards)
    pick1, why1 = select(s1, ref1, boot1)
    hp_sel, proc_sel = s1[pick1]["hp"], s1[pick1]["procedure"]
    print(f"[tune] bước 1 chọn {pick1}: {why1}")

    # bước 2: bộ feature với cấu hình bước 1
    s2 = {pick1: s1[pick1]}
    for v in FEATURE_VARIANTS:
        if v != "pipeline":
            run(v, hp_sel, proc_sel, s2)
    boot2 = paired_bootstrap(s2, pick1, cards)
    pick2, why2 = select(s2, pick1, boot2)
    print(f"[tune] bước 2 chọn {pick2}: {why2}")

    # bước 3: ngân sách cảnh báo
    final = s2[pick2]
    budgets = [{"budget": b, **budget_metrics(final["_folds"], b)} for b in BUDGETS]
    best_b = max(budgets, key=lambda r: (r["f1"], r["budget"] == ALERT_RATE_TARGET))
    for r in budgets:
        print(f"[tune] ngân sách {r['budget']:.2%}: alert {r['alert_rate']:.3%} P={r['precision']} R={r['recall']} "
              f"F1={r['f1']}")

    out = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "design": {
            "data": [str(min(f["train_start"] for f in FOLDS)), str(max(f["eval_end"] for f in FOLDS))],
            "eval_label_cutoff": str(EVAL_LABEL_CUTOFF), "label_maturity_days": LABEL_MATURITY_DAYS,
            "folds": [{k: str(v) for k, v in f.items()} for f in FOLDS],
            "n_boot": N_BOOT, "budgets": list(BUDGETS),
            "rules": ["AP trung bình 2 fold cao nhất; chỉ thay tham chiếu khi CI95 bootstrap (theo thẻ, ghép cặp) "
                      "của chênh lệch AP > 0", "ngân sách cảnh báo: F1 gộp 2 fold cao nhất"],
            "feature_variants": FEATURE_VARIANTS, "hp_grid": HP_GRID,
        },
        "data_summary": {
            f["name"]: {"n_train": int(len(s1[ref1]["_folds"][i]["s_tr"])),
                        "n_eval": int(len(s1[ref1]["_folds"][i]["s_ev"])),
                        "pos_eval": int(s1[ref1]["_folds"][i]["y_ev"].sum())} for i, f in enumerate(FOLDS)},
        "stage1": {"reference": ref1, "rows": {k: {**_public(r), **boot1[k]} for k, r in s1.items()},
                   "selected": pick1, "reason": why1},
        "stage2": {"reference": pick1, "rows": {k: {**_public(r), **boot2[k]} for k, r in s2.items()},
                   "selected": pick2, "reason": why2},
        "stage3_budgets": {"rows": budgets, "selected": best_b["budget"]},
        "selected": {"params": HP_GRID[hp_sel], "refit": proc_sel == "es_refit",
                     "feature_variant": final["variant"], "alert_rate_target": best_b["budget"]},
        "runtime_s": round(time.perf_counter() - t0, 1),
    }
    out_path = out_path or RESULTS_DIR / "tuning_2019.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    print(f"[tune] chọn: {out['selected']} → {out_path} ({out['runtime_s'] / 60:.1f} phút)")
    return out
