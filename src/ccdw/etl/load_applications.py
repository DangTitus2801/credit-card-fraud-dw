"""Nạp fact_card_application (accumulating snapshot) từ hồ sơ mở thẻ S3.

Mỗi batch: chuẩn hóa dòng stg (R4 giới tính 1/0, R5 ngày dd/mm/yyyy), tra khóa dimension, rồi INSERT hồ sơ mới hoặc
điền thêm các mốc vừa xảy ra vào hồ sơ đã có. Không bao giờ xóa mốc đã ghi, nên chạy lại batch cũ không làm lùi
trạng thái.
Thẻ ghi nhận trễ ở S2: hồ sơ đã phát hành nhưng thẻ chưa có trong kho giữ card_key = -1 và được gắn lại ở batch sau.
"""
from ccdw.etl.load_facts import AGE_BAND, INCOME_BAND, SCORE_BAND

STATUS = """CASE WHEN f.activated_date_key <> -1 THEN 'ACTIVATED' WHEN f.issued_date_key <> -1 THEN 'ISSUED'
                 WHEN f.decision = 'REJECTED' THEN 'REJECTED' WHEN f.decision = 'APPROVED' THEN 'APPROVED'
                 ELSE 'SUBMITTED' END"""


def _key_of(col: str) -> str:
    return f"coalesce(to_char({col}, 'YYYYMMDD')::int, -1)"


def _day(key: str) -> str:
    return f"CASE WHEN {key} = -1 THEN NULL ELSE to_date({key}::text, 'YYYYMMDD') END"


def _resolve(src: str) -> str:
    """Tra card_key, customer_key, profile_key cho các hồ sơ trong `src`.

    `src` cần các cột: application_no, card_id, sub, iss (date), applicant_name, dob.
    Thẻ và khách lấy phiên bản có hiệu lực cuối ngày phát hành (chưa phát hành: ngày nộp); nếu ngày đó còn trước
    phiên bản đầu tiên (thẻ ghi nhận trễ) thì lấy phiên bản đầu tiên. Hồ sơ không có thẻ khớp khách theo
    họ tên + ngày sinh.
    """
    anchor = "(coalesce(s.iss, s.sub) + time '23:59:59')"
    return f"""
        SELECT s.*, coalesce(k.card_key, -1) AS card_key, coalesce(cu.customer_key, -1) AS customer_key,
               coalesce(p.profile_key, -1) AS profile_key
        FROM ({src}) s
        LEFT JOIN LATERAL (
            SELECT k.card_key, k.customer_id FROM dw.dim_card k
            WHERE s.card_id IS NOT NULL AND s.iss IS NOT NULL AND k.card_id = s.card_id AND NOT k.is_inferred
            ORDER BY ({anchor} >= k.valid_from AND {anchor} < k.valid_to) DESC, k.valid_from LIMIT 1) k ON true
        LEFT JOIN LATERAL (
            SELECT c.customer_key, c.customer_id, c.date_of_birth FROM dw.dim_customer c
            WHERE c.customer_key > 0 AND NOT c.is_inferred
              AND CASE WHEN k.customer_id IS NOT NULL THEN c.customer_id = k.customer_id
                       ELSE c.full_name = s.applicant_name AND c.date_of_birth = s.dob END
            ORDER BY ({anchor} >= c.valid_from AND {anchor} < c.valid_to) DESC, c.valid_from LIMIT 1) cu ON true
        LEFT JOIN dw.customer_credit_monthly cm
               ON cm.customer_id = cu.customer_id AND cm.month_key = to_char(coalesce(s.iss, s.sub), 'YYYYMM')::int
        LEFT JOIN dw.dim_customer_profile p
               ON cm.customer_id IS NOT NULL AND cu.date_of_birth IS NOT NULL
              AND p.age_band = {AGE_BAND.format(a="date_part('year', age(coalesce(s.iss, s.sub), cu.date_of_birth))")}
              AND p.income_band = {INCOME_BAND.format(i='cm.annual_income')}
              AND p.credit_score_band = {SCORE_BAND.format(s='cm.credit_score')}"""


def load_applications(cur, batch_id: int) -> dict:
    cur.execute(f"""
        CREATE TEMP TABLE tmp_s3 ON COMMIT DROP AS
        {_resolve('''
            SELECT application_no, nullif(card_id, '') AS card_id, nullif(applicant_name, '') AS applicant_name,
                   stg.try_date_dmy(date_of_birth) AS dob,
                   stg.try_date_dmy(submitted_date) AS sub, stg.try_date_dmy(decision_date) AS dec,
                   stg.try_date_dmy(issued_date) AS iss, stg.try_date_dmy(activated_date) AS act,
                   coalesce(nullif(decision, ''), 'PENDING') AS decision, nullif(channel, '') AS channel,
                   CASE gender WHEN '1' THEN 'M' WHEN '0' THEN 'F' ELSE 'U' END AS gender,
                   requested_limit::numeric AS requested_limit, nullif(approved_limit, '')::numeric AS approved_limit,
                   source_file || ':' || source_row_no AS source_row_id
            FROM stg.s3_applications''')}""")
    cur.execute("SELECT count(*) FROM tmp_s3")
    n_in = cur.fetchone()[0]

    # hồ sơ mới → INSERT; hồ sơ đã có → chỉ điền những gì còn trống (-1 / PENDING / NULL)
    fill = lambda c: f"CASE WHEN f.{c} = -1 THEN excluded.{c} ELSE f.{c} END"  # noqa: E731
    cur.execute(f"""
        INSERT INTO dw.fact_card_application AS f (application_no, card_id, submitted_date_key, decision_date_key,
            issued_date_key, activated_date_key, customer_key, card_key, profile_key, channel, decision,
            application_status, applicant_gender, applicant_age, requested_limit, approved_limit,
            source_row_id, created_batch_id, updated_batch_id, updated_at)
        SELECT application_no, card_id, {_key_of('sub')}, {_key_of('dec')}, {_key_of('iss')}, {_key_of('act')},
               customer_key, card_key, profile_key, channel, decision, 'SUBMITTED', gender,
               date_part('year', age(sub, dob))::smallint, requested_limit, approved_limit,
               source_row_id, %(b)s, %(b)s, now()
        FROM tmp_s3
        ON CONFLICT (application_no) DO UPDATE SET
            card_id = coalesce(f.card_id, excluded.card_id),
            decision_date_key = {fill('decision_date_key')}, issued_date_key = {fill('issued_date_key')},
            activated_date_key = {fill('activated_date_key')}, customer_key = {fill('customer_key')},
            card_key = {fill('card_key')}, profile_key = {fill('profile_key')},
            decision = CASE WHEN f.decision = 'PENDING' THEN excluded.decision ELSE f.decision END,
            approved_limit = coalesce(f.approved_limit, excluded.approved_limit),
            updated_batch_id = excluded.updated_batch_id, updated_at = now()
        WHERE (f.decision_date_key = -1 AND excluded.decision_date_key <> -1)
           OR (f.issued_date_key = -1 AND excluded.issued_date_key <> -1)
           OR (f.activated_date_key = -1 AND excluded.activated_date_key <> -1)
           OR (f.customer_key = -1 AND excluded.customer_key <> -1)
           OR (f.card_key = -1 AND excluded.card_key <> -1)
           OR (f.profile_key = -1 AND excluded.profile_key <> -1)
           OR (f.decision = 'PENDING' AND excluded.decision <> 'PENDING')
        RETURNING (xmax = 0) AS inserted""", {"b": batch_id})
    res = [r[0] for r in cur.fetchall()]
    stats = {"in": n_in, "inserted": sum(res), "updated": len(res) - sum(res)}

    # thẻ đến kho muộn hơn hồ sơ: gắn lại card_key / customer_key / profile_key
    cur.execute(f"""
        UPDATE dw.fact_card_application f
        SET card_key = r.card_key, customer_key = r.customer_key,
            profile_key = CASE WHEN f.profile_key = -1 THEN r.profile_key ELSE f.profile_key END,
            updated_batch_id = %(b)s, updated_at = now()
        FROM ({_resolve(f'''
            SELECT application_no, card_id, {_day('submitted_date_key')} AS sub, {_day('issued_date_key')} AS iss,
                   NULL::varchar AS applicant_name, NULL::date AS dob
            FROM dw.fact_card_application WHERE card_key = -1 AND issued_date_key <> -1 AND card_id IS NOT NULL''')}
        ) r
        WHERE f.application_no = r.application_no AND r.card_key <> -1""", {"b": batch_id})
    stats["late_card_fixed"] = cur.rowcount

    # trạng thái và số ngày giữa các mốc của các hồ sơ vừa đổi
    cur.execute(f"""
        UPDATE dw.fact_card_application f
        SET application_status = {STATUS},
            days_to_decision = {_day('f.decision_date_key')} - {_day('f.submitted_date_key')},
            days_to_issue = {_day('f.issued_date_key')} - {_day('f.decision_date_key')},
            days_to_activate = {_day('f.activated_date_key')} - {_day('f.issued_date_key')}
        WHERE f.updated_batch_id = %(b)s""", {"b": batch_id})
    return stats
