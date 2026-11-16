"""Nạp dimension: merchant (SCD1), customer (SCD2 + SCD1), card (SCD2 + SCD1 + SCD3), inferred member.

Thứ tự trong batch: dim_merchant → dim_customer → dim_card → inferred member từ S1.
Phiên bản SCD2 lấy mốc thời gian nghiệp vụ (valid_from của dòng lịch sử nguồn), không dùng now().
Thay đổi SCD2 đến muộn (valid_from ≤ phiên bản hiện tại) không chèn vào giữa lịch sử mà ghi cảnh báo DQ11.
"""
import json

from ccdw.db import fetch_dicts

POP_BAND = """CASE WHEN {p} IS NULL THEN NULL WHEN {p} < 10000 THEN '<10K' WHEN {p} < 100000 THEN '10K-100K'
                   WHEN {p} < 1000000 THEN '100K-1M' ELSE '>1M' END"""
GENDER_S2 = "CASE {g} WHEN 'Nam' THEN 'M' WHEN 'Nữ' THEN 'F' WHEN 'M' THEN 'M' WHEN 'F' THEN 'F' ELSE 'U' END"
ADDR = ["street", "city", "state", "zip", "lat", "long", "city_pop"]


def load_merchants(cur, batch_id: int) -> int:
    cur.execute("""
        INSERT INTO dw.dim_merchant (merchant_code, merchant_name, merchant_name_raw, first_seen_date,
                                     source_system, batch_id)
        SELECT DISTINCT ON (merchant_code) merchant_code, merchant_name, merchant_name_raw, txn_ts::date, 's1', %s
        FROM tmp_s1 ORDER BY merchant_code, txn_ts
        ON CONFLICT (merchant_code) DO NOTHING""", (batch_id,))
    return cur.rowcount


# ---------------- customer ----------------

def load_customers(conn, cur, batch_id: int, apply_scd1: bool = True) -> dict:
    stats = {"new": 0, "inferred_completed": 0, "scd2_versions": 0, "scd1_updates": 0, "late_scd2_warnings": 0}
    # 1) khách mới từ S2: hoàn thiện inferred member hoặc INSERT phiên bản 1.
    #    Khách inferred mang mã 'INF-' + 6 ký tự đầu token thẻ; tìm qua thẻ của khách trong stg (thẻ cùng cửa sổ)
    #    hoặc thẻ inferred đã được hoàn thiện ở batch trước (khách đến kho sau thẻ).
    cur.execute(f"""
        CREATE TEMP TABLE tmp_new_cust ON COMMIT DROP AS
        SELECT c.customer_id, c.full_name, {GENDER_S2.format(g='c.gender')} AS gender, c.date_of_birth,
               c.created_at,
               (SELECT j.job FROM stg.s2_customer_job_history j WHERE j.customer_id = c.customer_id
                ORDER BY j.valid_from LIMIT 1) AS job,
               a.street, a.city, a.state, a.zip, a.lat, a.long, a.city_pop,
               (SELECT d.customer_id FROM dw.dim_customer d
                 WHERE d.is_inferred
                   AND d.customer_id IN (SELECT 'INF-' || left(k.pan_token, 6) FROM stg.s2_card k
                                         WHERE k.customer_id = c.customer_id
                                         UNION ALL
                                         SELECT 'INF-' || left(dc.card_token, 6) FROM dw.dim_card dc
                                         WHERE dc.customer_id = c.customer_id AND dc.was_inferred)
                 LIMIT 1) AS inferred_id
        FROM stg.s2_customer c
        LEFT JOIN LATERAL (SELECT * FROM stg.s2_customer_address_history a
                           WHERE a.customer_id = c.customer_id ORDER BY a.valid_from LIMIT 1) a ON true
        WHERE NOT EXISTS (SELECT 1 FROM dw.dim_customer d WHERE d.customer_id = c.customer_id)""")
    cur.execute(f"""
        UPDATE dw.dim_customer d
        SET customer_id = n.customer_id, full_name = n.full_name, gender = n.gender,
            date_of_birth = n.date_of_birth, job = n.job, street = n.street, city = n.city, state = n.state,
            zip = n.zip, lat = n.lat, long = n.long, city_pop = n.city_pop,
            city_pop_band = {POP_BAND.format(p='n.city_pop')},
            is_inferred = false, was_inferred = true, source_system = 's2', batch_id = %s, load_ts = now()
        FROM tmp_new_cust n
        WHERE n.inferred_id IS NOT NULL AND d.customer_id = n.inferred_id""", (batch_id,))
    stats["inferred_completed"] = cur.rowcount
    cur.execute(f"""
        INSERT INTO dw.dim_customer (customer_id, full_name, gender, date_of_birth, job, street, city, state, zip,
                                     lat, long, city_pop, city_pop_band, valid_from, valid_to, is_current, version,
                                     source_system, batch_id)
        SELECT customer_id, full_name, gender, date_of_birth, job, street, city, state, zip, lat, long, city_pop,
               {POP_BAND.format(p='city_pop')}, created_at, '9999-12-31', true, 1, 's2', %s
        FROM tmp_new_cust WHERE inferred_id IS NULL""", (batch_id,))
    stats["new"] = cur.rowcount

    # 2) SCD1: tên, giới tính, ngày sinh thay đổi → ghi đè mọi phiên bản
    #    (bỏ qua khi chạy lại batch cũ: giá trị trong stg cũ hơn giá trị đang có trong kho)
    if apply_scd1:
        cur.execute(f"""
            UPDATE dw.dim_customer d
            SET full_name = c.full_name, gender = {GENDER_S2.format(g='c.gender')}, date_of_birth = c.date_of_birth,
                batch_id = %s
            FROM stg.s2_customer c
            WHERE d.customer_id = c.customer_id
              AND (d.full_name, d.gender, d.date_of_birth)
                  IS DISTINCT FROM (c.full_name, {GENDER_S2.format(g='c.gender')}, c.date_of_birth)""", (batch_id,))
        stats["scd1_updates"] = cur.rowcount

    # 3) SCD2: các dòng lịch sử địa chỉ / nghề, xử lý theo valid_from tăng dần
    changes = fetch_dicts(conn, """
        SELECT customer_id, valid_from, 'address' AS kind, street, city, state, zip, lat, long, city_pop,
               NULL::varchar AS job, address_id AS src_id
        FROM stg.s2_customer_address_history
        UNION ALL
        SELECT customer_id, valid_from, 'job', NULL, NULL, NULL, NULL, NULL, NULL, NULL, job, job_hist_id
        FROM stg.s2_customer_job_history
        ORDER BY customer_id, valid_from, kind""")
    if changes:
        ids = sorted({c["customer_id"] for c in changes})
        cur_rows = fetch_dicts(conn, """
            SELECT * FROM dw.dim_customer WHERE is_current AND customer_id = ANY(%s)""", (ids,))
        current = {r["customer_id"]: r for r in cur_rows}
        for ch in changes:
            cv = current.get(ch["customer_id"])
            if cv is None:
                continue
            new_vals = {k: ch[k] for k in ADDR} if ch["kind"] == "address" else {"job": ch["job"]}
            vf = ch["valid_from"]
            if vf <= cv["valid_from"]:
                # không chèn phiên bản vào giữa lịch sử; cảnh báo nếu chưa khớp phiên bản có hiệu lực tại vf
                src = ("src_core.customer_address_history" if ch["kind"] == "address"
                       else "src_core.customer_job_history")
                stats["late_scd2_warnings"] += _late_scd2(cur, batch_id, "dw.dim_customer", "customer_id", cv,
                                                          new_vals, vf, ch["kind"], src, ch["src_id"])
                continue
            if all(_same(cv[k], v) for k, v in new_vals.items()):
                continue                                    # không có thay đổi thực sự
            if _version_exists(cur, "dw.dim_customer", "customer_id", ch["customer_id"], vf):
                continue                                    # idempotent khi chạy lại
            nv = dict(cv)
            nv.update(new_vals)
            cur.execute("""UPDATE dw.dim_customer SET valid_to = %s, is_current = false, batch_id = %s
                           WHERE customer_key = %s""", (vf, batch_id, cv["customer_key"]))
            cur.execute(f"""
                INSERT INTO dw.dim_customer (customer_id, full_name, gender, date_of_birth, job, street, city, state,
                                             zip, lat, long, city_pop, city_pop_band, is_inferred, was_inferred,
                                             valid_from, valid_to, is_current, version, source_system, batch_id)
                VALUES (%(customer_id)s, %(full_name)s, %(gender)s, %(date_of_birth)s, %(job)s, %(street)s, %(city)s,
                        %(state)s, %(zip)s, %(lat)s, %(long)s, %(city_pop)s,
                        {POP_BAND.format(p='%(city_pop)s::int')}, false, %(was_inferred)s,
                        %(vf)s, '9999-12-31', true, %(version)s, 's2', %(batch)s)
                RETURNING customer_key""",
                        {**nv, "vf": vf, "version": int(cv["version"]) + 1, "batch": batch_id})
            nv["customer_key"] = cur.fetchone()[0]
            nv["valid_from"], nv["version"] = vf, int(cv["version"]) + 1
            current[ch["customer_id"]] = nv
            stats["scd2_versions"] += 1
    return stats


def _same(a, b) -> bool:
    if a is None or b is None:
        return a is None and b is None
    try:
        return float(a) == float(b)
    except (TypeError, ValueError):
        return str(a) == str(b)


def _version_exists(cur, table, key_col, key, vf) -> bool:
    cur.execute(f"SELECT 1 FROM {table} WHERE {key_col} = %s AND valid_from = %s", (key, vf))
    return cur.fetchone() is not None


DQ11_DESC = "thay đổi SCD2 đến muộn (valid_from ≤ phiên bản hiện tại) bị bỏ qua"


def _late_scd2(cur, batch_id: int, table: str, key_col: str, cv: dict, new_vals: dict, vf, kind: str,
               src_table: str, src_id: int) -> int:
    """DQ11: thay đổi SCD2 đến muộn bị bỏ qua → ghi audit.dq_warning; trả số cảnh báo mới (0/1).

    Không cảnh báo khi giá trị đã khớp phiên bản có hiệu lực tại vf (dòng lịch sử ban đầu, dòng cũ được đóng
    lại, chạy lại batch). Khóa (nguồn, bảng nguồn, id dòng nguồn, DQ11) giữ cảnh báo không trùng khi chạy lại.
    """
    cols = list(new_vals)
    cur.execute(f"""SELECT {', '.join(cols)} FROM {table}
                    WHERE {key_col} = %s AND valid_from <= %s AND %s < valid_to""", (cv[key_col], vf, vf))
    row = cur.fetchone()
    eff = None if row is None else dict(zip(cols, row, strict=True))
    changed = [c for c in cols if eff is None or not _same(eff[c], new_vals[c])]
    if not changed:
        return 0
    payload = {"table": table, key_col: cv[key_col], "kind": kind, "changed_columns": changed,
               "valid_from_new": vf, "valid_from_current": cv["valid_from"]}
    cur.execute("""
        INSERT INTO audit.dq_warning (batch_id, source_system, source_file, source_row_no, rule_code, rule_desc,
                                      payload)
        VALUES (%s, 's2', %s, %s, 'DQ11', %s, %s)
        ON CONFLICT DO NOTHING""", (batch_id, src_table, src_id, DQ11_DESC, json.dumps(payload, default=str)))
    return cur.rowcount


# ---------------- card ----------------

def load_cards(conn, cur, batch_id: int, apply_scd1: bool = True) -> dict:
    stats = {"new": 0, "inferred_completed": 0, "scd2_versions": 0, "status_updates": 0, "late_scd2_warnings": 0}
    cur.execute("""
        CREATE TEMP TABLE tmp_new_card ON COMMIT DROP AS
        SELECT k.card_id, k.customer_id, k.pan_token,
               -- nguồn S2 che kiểu 6 đầu + 4 cuối; kho chỉ giữ 4 số cuối
               repeat('*', length(k.pan_masked) - 4) || right(k.pan_masked, 4) AS pan_masked,
               k.issue_date, k.status,
               l.credit_limit, l.card_tier, l.valid_from,
               inf.card_key AS inferred_key, inf.card_id AS inferred_card_id
        FROM stg.s2_card k
        LEFT JOIN LATERAL (SELECT dc.card_key, dc.card_id FROM dw.dim_card dc
                           WHERE dc.card_token = k.pan_token AND dc.is_inferred LIMIT 1) inf ON true
        LEFT JOIN LATERAL (SELECT * FROM stg.s2_credit_limit_history l
                           WHERE l.card_id = k.card_id ORDER BY l.valid_from LIMIT 1) l ON true
        WHERE k.change_kind = 'NEW'
          AND NOT EXISTS (SELECT 1 FROM dw.dim_card d WHERE d.card_id = k.card_id)""")
    # hoàn thiện inferred member tại chỗ (không tạo phiên bản mới – kỹ thuật Kimball)
    cur.execute("""
        UPDATE dw.dim_card d
        SET card_id = n.card_id, customer_id = n.customer_id, card_tier = n.card_tier,
            credit_limit = n.credit_limit, issue_date = n.issue_date, card_status = n.status,
            pan_masked = coalesce(d.pan_masked, n.pan_masked),
            is_inferred = false, was_inferred = true, source_system = 's2', batch_id = %s, load_ts = now()
        FROM tmp_new_card n
        WHERE n.inferred_key IS NOT NULL AND d.card_key = n.inferred_key""", (batch_id,))
    stats["inferred_completed"] = cur.rowcount
    # đổi mã thẻ tạm sang mã thật ở các bảng phụ lưu card_id
    cur.execute("""
        UPDATE mart.agg_card_daily a SET card_id = n.card_id
        FROM tmp_new_card n
        WHERE n.inferred_key IS NOT NULL AND a.card_id = n.inferred_card_id""")
    cur.execute("""
        INSERT INTO ml.card_merchant_first_seen (card_id, merchant_key, first_ts)
        SELECT n.card_id, f.merchant_key, f.first_ts
        FROM ml.card_merchant_first_seen f JOIN tmp_new_card n ON f.card_id = n.inferred_card_id
        WHERE n.inferred_key IS NOT NULL
        ON CONFLICT (card_id, merchant_key)
        DO UPDATE SET first_ts = least(ml.card_merchant_first_seen.first_ts, excluded.first_ts)""")
    cur.execute("""
        DELETE FROM ml.card_merchant_first_seen f USING tmp_new_card n
        WHERE n.inferred_key IS NOT NULL AND f.card_id = n.inferred_card_id""")
    cur.execute("""
        INSERT INTO dw.dim_card (card_id, card_token, pan_masked, card_tier, credit_limit, issue_date, card_status,
                                 customer_id, valid_from, valid_to, is_current, version, source_system, batch_id)
        SELECT card_id, pan_token, pan_masked, card_tier, credit_limit, issue_date, status, customer_id,
               valid_from, '9999-12-31', true, 1, 's2', %s
        FROM tmp_new_card WHERE inferred_key IS NULL""", (batch_id,))
    stats["new"] = cur.rowcount

    # SCD1 trạng thái: ghi đè mọi phiên bản của card_id (không áp khi chạy lại batch cũ – xem load_customers)
    if apply_scd1:
        cur.execute("""
            UPDATE dw.dim_card d SET card_status = k.status, batch_id = %s
            FROM stg.s2_card k
            WHERE d.card_id = k.card_id AND d.card_status IS DISTINCT FROM k.status""", (batch_id,))
        stats["status_updates"] = cur.rowcount

    # SCD2 hạn mức / hạng thẻ (+ SCD3 prior_credit_limit)
    changes = fetch_dicts(conn, """
        SELECT card_id, valid_from, credit_limit, card_tier, limit_id FROM stg.s2_credit_limit_history
        ORDER BY card_id, valid_from""")
    if changes:
        ids = sorted({c["card_id"] for c in changes})
        cur_rows = fetch_dicts(conn, "SELECT * FROM dw.dim_card WHERE is_current AND card_id = ANY(%s)", (ids,))
        current = {r["card_id"]: r for r in cur_rows}
        for ch in changes:
            cv = current.get(ch["card_id"])
            if cv is None:
                continue
            vf = ch["valid_from"]
            if vf <= cv["valid_from"]:
                stats["late_scd2_warnings"] += _late_scd2(
                    cur, batch_id, "dw.dim_card", "card_id", cv,
                    {"credit_limit": ch["credit_limit"], "card_tier": ch["card_tier"]}, vf, "credit_limit",
                    "src_core.credit_limit_history", ch["limit_id"])
                continue
            if _same(cv["credit_limit"], ch["credit_limit"]) and cv["card_tier"] == ch["card_tier"]:
                continue
            if _version_exists(cur, "dw.dim_card", "card_id", ch["card_id"], vf):
                continue
            nv = dict(cv)
            nv.update({"credit_limit": ch["credit_limit"], "card_tier": ch["card_tier"],
                       "prior_credit_limit": cv["credit_limit"]})
            cur.execute("UPDATE dw.dim_card SET valid_to = %s, is_current = false, batch_id = %s WHERE card_key = %s",
                        (vf, batch_id, cv["card_key"]))
            cur.execute("""
                INSERT INTO dw.dim_card (card_id, card_token, pan_masked, brand, card_tier, credit_limit,
                                         prior_credit_limit, issue_date, card_status, customer_id, is_inferred,
                                         was_inferred, valid_from, valid_to, is_current, version, source_system,
                                         batch_id)
                VALUES (%(card_id)s, %(card_token)s, %(pan_masked)s, %(brand)s, %(card_tier)s, %(credit_limit)s,
                        %(prior_credit_limit)s, %(issue_date)s, %(card_status)s, %(customer_id)s, false,
                        %(was_inferred)s, %(vf)s, '9999-12-31', true, %(version)s, 's2', %(batch)s)
                RETURNING card_key""", {**nv, "vf": vf, "version": int(cv["version"]) + 1, "batch": batch_id})
            nv["card_key"] = cur.fetchone()[0]
            nv["valid_from"], nv["version"] = vf, int(cv["version"]) + 1
            current[ch["card_id"]] = nv
            stats["scd2_versions"] += 1
    return stats


def load_inferred_from_s1(cur, batch_id: int) -> int:
    """DQ04: card_token chưa có trong dim_card → tạo inferred card + inferred customer từ thông tin chủ thẻ trong S1."""
    cur.execute("""
        CREATE TEMP TABLE tmp_inf ON COMMIT DROP AS
        SELECT DISTINCT ON (t.card_token) t.card_token, 'INF-' || left(t.card_token, 6) AS inf_id,
               t.pan_masked, t.brand, t.first || ' ' || t.last AS full_name, t.gender, t.dob, t.job,
               t.street, t.city, t.state, t.zip, t.lat, t.long, t.city_pop
        FROM tmp_s1 t
        WHERE NOT EXISTS (SELECT 1 FROM dw.dim_card c WHERE c.card_token = t.card_token)
        ORDER BY t.card_token, t.txn_ts""")
    cur.execute("""
        INSERT INTO dw.dim_card (card_id, card_token, pan_masked, brand, card_tier, credit_limit, customer_id,
                                 is_inferred, valid_from, valid_to, is_current, version, source_system, batch_id)
        SELECT inf_id, card_token, pan_masked, brand, 'Unknown', NULL, inf_id, true,
               '1900-01-01', '9999-12-31', true, 1, 's1', %s
        FROM tmp_inf""", (batch_id,))
    n = cur.rowcount
    cur.execute(f"""
        INSERT INTO dw.dim_customer (customer_id, full_name, gender, date_of_birth, job, street, city, state, zip,
                                     lat, long, city_pop, city_pop_band, is_inferred, valid_from, valid_to,
                                     is_current, version, source_system, batch_id)
        SELECT inf_id, full_name, gender, dob, job, street, city, state, zip, lat, long, city_pop,
               {POP_BAND.format(p='city_pop')}, true, '1900-01-01', '9999-12-31', true, 1, 's1', %s
        FROM tmp_inf
        WHERE NOT EXISTS (SELECT 1 FROM dw.dim_customer d WHERE d.customer_id = tmp_inf.inf_id)""", (batch_id,))
    return n


def fill_brand(cur, batch_id: int) -> int:
    """Thương hiệu thẻ chỉ suy được từ PAN trong S1 → điền khi token xuất hiện lần đầu ở batch S1."""
    cur.execute("""
        UPDATE dw.dim_card d SET brand = t.brand, pan_masked = coalesce(d.pan_masked, t.pan_masked)
        FROM (SELECT DISTINCT card_token, brand, pan_masked FROM tmp_s1) t
        WHERE d.card_token = t.card_token AND d.brand IS NULL""")
    return cur.rowcount
