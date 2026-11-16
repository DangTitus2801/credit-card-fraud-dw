"""Cấu hình chung: đường dẫn, biến môi trường, hằng số sinh dữ liệu ."""
import os
import sys
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

_REQUIRED = [
    "PGHOST", "PGPORT", "PGDATABASE", "PG_ADMIN_USER", "PG_ADMIN_PASSWORD",
    "ETL_USER", "ETL_PASSWORD", "ANALYST_USER", "ANALYST_PASSWORD", "TOKEN_SALT", "SEED",
]


def env(name: str) -> str:
    """Đọc biến môi trường bắt buộc; thiếu thì báo lỗi rõ ràng."""
    val = os.getenv(name)
    if val is None or val == "":
        raise RuntimeError(f"Thiếu biến môi trường {name} – sao chép .env.example thành .env và điền giá trị")
    return val


_SAMPLE_SALTS = {"change_me_salt_32_chars_minimum__", "doi_thanh_chuoi_ngau_nhien_toi_thieu_32_ky_tu"}


def check_env() -> None:
    missing = [k for k in _REQUIRED if not os.getenv(k)]
    if missing:
        raise RuntimeError(f"Thiếu biến môi trường: {', '.join(missing)} (xem .env.example)")
    # Cảnh báo (không chặn) khi TOKEN_SALT là giá trị mẫu hoặc quá ngắn
    salt = os.getenv("TOKEN_SALT", "")
    if salt in _SAMPLE_SALTS or len(salt) < 32:
        print("CẢNH BÁO: TOKEN_SALT đang là giá trị mẫu hoặc ngắn hơn 32 ký tự; card_token có thể bị dò ngược. "
              "Hãy tạo salt mới bằng: python -c 'import secrets; print(secrets.token_hex(32))'", file=sys.stderr)


def _raw_dir() -> Path:
    p = Path(os.getenv("RAW_DIR", "data/raw"))
    if not p.is_absolute():
        p = (ROOT / p).resolve()
    return p


# ---- đường dẫn ----
RAW_DIR = _raw_dir()
GEN_DIR = ROOT / "data" / "generated"
S1_DIR = GEN_DIR / "s1_auth"
S4_DIR = GEN_DIR / "s4_billing"
S5_DIR = GEN_DIR / "s5_disputes"
S5_FILE = S5_DIR / "dispute_events.csv"
S3_FILE = GEN_DIR / "s3_applications.xlsx"
MANIFEST = GEN_DIR / "manifest.json"
SQL_DIR = ROOT / "sql"
MODELS_DIR = ROOT / "models"
RESULTS_DIR = ROOT / "docs" / "results"

# ---- hằng số sinh dữ liệu và mô hình ----
SEED = int(os.getenv("SEED", "2026"))
DATA_START, DATA_END = date(2019, 1, 1), date(2020, 12, 31)
HISTORY_END = date(2019, 12, 31)
DISPUTE_TAIL_END = date(2021, 3, 31)
NIGHT_HOURS = {22, 23, 0, 1, 2, 3}
MOVE_RATE = 0.08
JOB_CHANGE_RATE = 0.03
LIMIT_INCREASE_RATE = 0.25
TIER_UPGRADE_RATE = 0.05
LATE_S2_CARDS = 5
STATEMENT_DUE_DAYS = 25
MONTHLY_INTEREST = 0.02
LATE_FEE = 25.00
MIN_PAYMENT_RATE, MIN_PAYMENT_FLOOR = 0.05, 25.00
FALSE_CLAIM_RATIO = 0.10
CHARGEBACK_SUCCESS = 0.90
S3_REJECT_RATIO = 0.20           # số hồ sơ bị từ chối = 20% số thẻ
S3_REJECT_EXISTING_SHARE = 0.25  # phần hồ sơ bị từ chối là của khách đã có thẻ (nộp thêm)
S3_BAD_DATE_ROWS = 10            # số hồ sơ bị bơm ngày sai định dạng (DQ09)
ALERT_RATE_TARGET = 0.0075  # tỷ lệ giao dịch được cảnh báo (ngưỡng = phân vị 99,25% điểm huấn luyện)
LABEL_MATURITY_DAYS = 60

# Số hiệu bộ sinh ngẫu nhiên con của từng module (đổi một module không ảnh hưởng module khác)
RNG_S1, RNG_S2, RNG_S3, RNG_S4, RNG_S5, RNG_INJECT = 1, 2, 3, 4, 5, 6

# Hạn mức tối thiểu theo hạng thẻ
TIER_MIN = {"Classic": 1000.0, "Gold": 5000.0, "Platinum": 15000.0}
TIER_NEXT = {"Classic": "Gold", "Gold": "Platinum"}

# Ngày lễ liên bang Mỹ 2016–2021 (dùng cho dim_date.is_us_holiday)
US_HOLIDAYS = [
    # 2016
    "2016-01-01", "2016-01-18", "2016-02-15", "2016-05-30", "2016-07-04", "2016-09-05",
    "2016-10-10", "2016-11-11", "2016-11-24", "2016-12-26",
    # 2017
    "2017-01-02", "2017-01-16", "2017-02-20", "2017-05-29", "2017-07-04", "2017-09-04",
    "2017-10-09", "2017-11-10", "2017-11-23", "2017-12-25",
    # 2018
    "2018-01-01", "2018-01-15", "2018-02-19", "2018-05-28", "2018-07-04", "2018-09-03",
    "2018-10-08", "2018-11-12", "2018-11-22", "2018-12-25",
    # 2019
    "2019-01-01", "2019-01-21", "2019-02-18", "2019-05-27", "2019-07-04", "2019-09-02",
    "2019-10-14", "2019-11-11", "2019-11-28", "2019-12-25",
    # 2020
    "2020-01-01", "2020-01-20", "2020-02-17", "2020-05-25", "2020-07-03", "2020-09-07",
    "2020-10-12", "2020-11-11", "2020-11-26", "2020-12-25",
    # 2021
    "2021-01-01", "2021-01-18", "2021-02-15", "2021-05-31", "2021-06-18", "2021-07-05",
    "2021-09-06", "2021-10-11", "2021-11-11", "2021-11-25", "2021-12-24",
]

# Lịch huấn luyện từng phiên bản mô hình: cửa sổ train, mốc nhãn, ngày bắt đầu hiệu lực
MODEL_SCHEDULE = {
    "v1": {"train_start": date(2019, 1, 1), "train_end": date(2019, 12, 1),
           "label_cutoff": date(2020, 1, 1), "valid_from": date(2020, 1, 1),
           # v1 vẫn chấm song song (shadow) với v2 đến hết 2020 để so sánh hai phiên bản trên cùng giao dịch
           "score_until": date(2021, 1, 1)},
    "v2": {"train_start": date(2019, 1, 1), "train_end": date(2020, 6, 1),
           "label_cutoff": date(2020, 7, 1), "valid_from": date(2020, 7, 1)},
}
SCORING_START = date(2020, 1, 1)

# ---- mô hình fraud_gbm (cấu hình chọn bằng `python -m ccdw tune`, chỉ trên dữ liệu 2019; xem model_tuning.md) ----
GBM_PARAMS = {"learning_rate": 0.03, "max_leaf_nodes": 15, "l2_regularization": 1.0, "min_samples_leaf": 200}
GBM_MAX_ITER = 2000         # trần số vòng; số vòng thật do early stopping theo thời gian quyết định
GBM_N_ITER_NO_CHANGE = 50   # dừng khi log-loss trên tập kiểm định theo thời gian không giảm sau 50 vòng
ES_VAL_DAYS = 30            # độ dài tập kiểm định theo thời gian (kết thúc LABEL_MATURITY_DAYS ngày trước label_cutoff)
GBM_REFIT = True            # sau khi chọn số vòng: huấn luyện lại trên toàn cửa sổ với đúng số vòng đó
