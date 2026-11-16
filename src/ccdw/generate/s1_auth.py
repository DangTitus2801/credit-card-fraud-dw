"""S1 – Hệ thống cấp phép giao dịch: đọc raw, bỏ is_fraud, ghi file theo ngày."""
import hashlib
from pathlib import Path

import numpy as np
import pandas as pd

from ccdw.config import RAW_DIR, S1_DIR

RAW_FILES = ["fraudTrain.csv", "fraudTest.csv"]
S1_COLUMNS = [
    "trans_date_trans_time", "cc_num", "merchant", "category", "amt", "first", "last", "gender",
    "street", "city", "state", "zip", "lat", "long", "city_pop", "job", "dob", "trans_num",
    "unix_time", "merch_lat", "merch_long",
]


def read_raw() -> pd.DataFrame:
    """Đọc 2 file raw dạng chuỗi (giữ nguyên biểu diễn gốc), nối và sắp theo thời điểm, trans_num."""
    frames = []
    for name in RAW_FILES:
        path = RAW_DIR / name
        if not path.exists():
            raise FileNotFoundError(f"Không thấy {path} – đặt fraudTrain.csv, fraudTest.csv vào RAW_DIR")
        df = pd.read_csv(path, dtype=str, keep_default_na=False)
        df = df.drop(columns=[df.columns[0]])          # cột chỉ số không tên
        frames.append(df)
    df = pd.concat(frames, ignore_index=True)
    df = df.sort_values(["trans_date_trans_time", "trans_num"], kind="stable").reset_index(drop=True)
    df["amt_f"] = df["amt"].astype(float)
    df["is_fraud"] = df["is_fraud"].astype(int)
    df["txn_ts"] = pd.to_datetime(df["trans_date_trans_time"])
    df["file_date"] = df["trans_date_trans_time"].str[:10]
    return df


def labels_of(df: pd.DataFrame) -> pd.DataFrame:
    """Bản nhãn giữ trong bộ nhớ để sinh S5 – không ghi ra file, để nhãn gốc không lọt vào S1."""
    return df[["trans_num", "is_fraud", "txn_ts", "amt", "amt_f", "cc_num"]].copy()


def file_name(day: str) -> str:
    return f"txn_{day.replace('-', '')}.csv"


def write_daily_files(df: pd.DataFrame) -> dict[str, dict]:
    """Ghi mỗi ngày một file (không có is_fraud); trả {tên file: {rows, sha256}}."""
    S1_DIR.mkdir(parents=True, exist_ok=True)
    for old in S1_DIR.glob("txn_*.csv"):
        old.unlink()
    out = {}
    cols = S1_COLUMNS + ["source_row_no"]
    for day, part in df.groupby("file_date", sort=True):
        name = file_name(day)
        path = S1_DIR / name
        part[cols].to_csv(path, index=False, lineterminator="\n")
        out[name] = {"rows": int(len(part)), "sha256": sha256_file(path)}
    return out


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def rng_for(seed: int, module: int) -> np.random.Generator:
    return np.random.default_rng([seed, module])
