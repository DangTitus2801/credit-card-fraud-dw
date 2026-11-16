"""Quy tắc tích hợp R1–R9: chuẩn hóa dữ liệu S1 trước khi nạp kho.

Mỗi quy tắc có bản Python thuần (dùng cho kiểm thử) và biểu thức SQL tương ứng
dùng khi dựng bảng tạm tmp_s1 trong batch.
"""
import hashlib
import math
import re
from datetime import date, datetime, timedelta

# ---------------- Python thuần ----------------


def r1_txn_ts(trans_date_trans_time: str) -> datetime:
    """R1: thời điểm giao dịch lấy từ trans_date_trans_time, không dùng unix_time."""
    return datetime.strptime(trans_date_trans_time, "%Y-%m-%d %H:%M:%S")


def r1_unix_consistent(trans_date_trans_time: str, unix_time: int) -> bool:
    """R1: unix_time (UTC) + 7 năm lịch phải trùng txn_ts."""
    u = datetime(1970, 1, 1) + timedelta(seconds=int(unix_time))
    try:
        shifted = u.replace(year=u.year + 7)
    except ValueError:                       # 29/02 → 28/02 như PostgreSQL
        shifted = u.replace(year=u.year + 7, day=28)
    return shifted == r1_txn_ts(trans_date_trans_time)


def r2_merchant(raw: str) -> tuple[str, str]:
    """R2: bỏ tiền tố fraud_, gộp khoảng trắng; trả (merchant_name, merchant_code)."""
    name = re.sub(r"\s+", " ", re.sub(r"^fraud_", "", raw.strip()))
    return name, name.upper()


def r3_token(cc_num: str, salt: str) -> str:
    return hashlib.sha256((salt + cc_num).encode("utf-8")).hexdigest()


def r3_mask(cc_num: str) -> str:
    return cc_num[:6] + "*" * (len(cc_num) - 10) + cc_num[-4:]


MAESTRO_PREFIXES = ("0604", "5018", "5020", "5038", "56", "57", "58", "6304", "6390", "6759", "6761", "6762", "6763")


def r3_brand(cc_num: str) -> str:
    """R3: thương hiệu theo tiền tố và độ dài PAN; thứ tự xét giống hệt bản SQL trong SQL_CONFORM_S1."""
    n, p2, p3, p4 = len(cc_num), cc_num[:2], cc_num[:3], cc_num[:4]
    if p2 in ("34", "37") and n == 15:
        return "Amex"
    if p2 in ("30", "36", "38") and n == 14:
        return "Diners Club"
    if (p2 == "35" and n == 16) or (p4 in ("2131", "1800") and n == 15):
        return "JCB"
    if cc_num[:1] == "4" and n in (13, 16, 19):
        return "Visa"
    if ("51" <= p2 <= "55" or "2221" <= p4 <= "2720") and n == 16:
        return "Mastercard"
    if (p4 == "6011" or "644" <= p3 <= "649" or p2 == "65") and n == 16:
        return "Discover"
    # Maestro 12–19 số; tiền tố 0604 mất số 0 đầu khi nguồn lưu PAN dạng số → 11 số bắt đầu bằng 604
    if (cc_num.startswith(MAESTRO_PREFIXES) and 12 <= n <= 19) or (p3 == "604" and n == 11):
        return "Maestro"
    return "Other"


def r4_gender(value) -> str:
    v = str(value).strip() if value is not None else ""
    return {"M": "M", "F": "F", "Nam": "M", "Nữ": "F", "1": "M", "0": "F"}.get(v, "U")


def r5_date(value: str, dayfirst: bool = False) -> date:
    fmt = "%d/%m/%Y" if dayfirst else "%Y-%m-%d"
    return datetime.strptime(value.strip(), fmt).date()


def r5_date_key(d: date) -> int:
    return d.year * 10000 + d.month * 100 + d.day


def r6_cents(cents) -> float:
    return round(int(cents) / 100.0, 2)


CATEGORY_MAP = {
    "entertainment": ("Giải trí", "CARD_PRESENT"), "food_dining": ("Ăn uống", "CARD_PRESENT"),
    "gas_transport": ("Xăng dầu & di chuyển", "CARD_PRESENT"), "grocery_net": ("Thực phẩm", "ONLINE"),
    "grocery_pos": ("Thực phẩm", "CARD_PRESENT"), "health_fitness": ("Sức khỏe & thể thao", "CARD_PRESENT"),
    "home": ("Nhà cửa", "CARD_PRESENT"), "kids_pets": ("Trẻ em & thú cưng", "CARD_PRESENT"),
    "misc_net": ("Khác", "ONLINE"), "misc_pos": ("Khác", "CARD_PRESENT"),
    "personal_care": ("Chăm sóc cá nhân", "CARD_PRESENT"), "shopping_net": ("Mua sắm", "ONLINE"),
    "shopping_pos": ("Mua sắm", "CARD_PRESENT"), "travel": ("Du lịch", "CARD_PRESENT"),
}


def r7_category(code: str) -> tuple[str, str]:
    return CATEGORY_MAP[code]


def r9_haversine(lat1, lon1, lat2, lon2) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


# ---------------- SQL ----------------

SQL_BRAND = f"""CASE
            WHEN left(s.cc_num, 2) IN ('34', '37') AND length(s.cc_num) = 15 THEN 'Amex'
            WHEN left(s.cc_num, 2) IN ('30', '36', '38') AND length(s.cc_num) = 14 THEN 'Diners Club'
            WHEN (left(s.cc_num, 2) = '35' AND length(s.cc_num) = 16)
              OR (left(s.cc_num, 4) IN ('2131', '1800') AND length(s.cc_num) = 15) THEN 'JCB'
            WHEN left(s.cc_num, 1) = '4' AND length(s.cc_num) IN (13, 16, 19) THEN 'Visa'
            WHEN (left(s.cc_num, 2) BETWEEN '51' AND '55' OR left(s.cc_num, 4) BETWEEN '2221' AND '2720')
             AND length(s.cc_num) = 16 THEN 'Mastercard'
            WHEN (left(s.cc_num, 4) = '6011' OR left(s.cc_num, 3) BETWEEN '644' AND '649' OR left(s.cc_num, 2) = '65')
             AND length(s.cc_num) = 16 THEN 'Discover'
            WHEN ((left(s.cc_num, 4) IN ({", ".join(f"'{p}'" for p in MAESTRO_PREFIXES if len(p) == 4)})
                   OR left(s.cc_num, 2) IN ({", ".join(f"'{p}'" for p in MAESTRO_PREFIXES if len(p) == 2)}))
                  AND length(s.cc_num) BETWEEN 12 AND 19)
              OR (left(s.cc_num, 3) = '604' AND length(s.cc_num) = 11) THEN 'Maestro'
            ELSE 'Other' END"""

COORD_OK = """(CASE WHEN s.{lat} ~ '^-?[0-9]+(\\.[0-9]+)?$' AND s.{lon} ~ '^-?[0-9]+(\\.[0-9]+)?$'
   THEN s.{lat}::numeric BETWEEN -90 AND 90 AND s.{lon}::numeric BETWEEN -180 AND 180 ELSE false END)"""

SQL_CONFORM_S1 = f"""
CREATE TEMP TABLE tmp_s1 ON COMMIT DROP AS
SELECT s.trans_num,
       s.trans_date_trans_time::timestamp                                   AS txn_ts,       -- R1
       encode(sha256(convert_to(current_setting('ccdw.token_salt') || s.cc_num, 'UTF8')), 'hex') AS card_token, -- R3
       repeat('*', length(s.cc_num) - 4) || right(s.cc_num, 4) AS pan_masked,
       {SQL_BRAND}                                                          AS brand,         -- R3
       s.merchant                                                           AS merchant_name_raw,
       regexp_replace(regexp_replace(trim(s.merchant), '^fraud_', ''), '\\s+', ' ', 'g') AS merchant_name, -- R2
       upper(regexp_replace(regexp_replace(trim(s.merchant), '^fraud_', ''), '\\s+', ' ', 'g')) AS merchant_code,
       k.category_key, (k.channel = 'ONLINE') AS is_online,                -- R7
       s.amt::numeric(14,2)                                                  AS amount_usd,
       s.first, s.last,
       CASE s.gender WHEN 'M' THEN 'M' WHEN 'F' THEN 'F' ELSE 'U' END       AS gender, -- R4
       s.street, s.city, s.state, s.zip,
       CASE WHEN {COORD_OK.format(lat='lat', lon='long')} THEN s.lat::numeric(9,6) END AS lat,
       CASE WHEN {COORD_OK.format(lat='lat', lon='long')} THEN s.long::numeric(9,6) END AS long,
       nullif(s.city_pop, '')::int AS city_pop, s.job, s.dob::date AS dob,  -- R5
       CASE WHEN {COORD_OK.format(lat='lat', lon='long')} AND {COORD_OK.format(lat='merch_lat', lon='merch_long')}
            THEN round((2 * 6371 * asin(sqrt(
                    power(sin(radians(s.merch_lat::float8 - s.lat::float8) / 2), 2)
                  + cos(radians(s.lat::float8)) * cos(radians(s.merch_lat::float8))
                  * power(sin(radians(s.merch_long::float8 - s.long::float8) / 2), 2))))::numeric, 2)
       END                                                                  AS distance_km, -- R9
       s.source_file, s.source_row_no,
       s.source_file || ':' || s.source_row_no                              AS source_row_id
FROM stg.s1_transactions s
JOIN dw.dim_category k ON k.category_code = s.category AND k.category_key > 0
"""
