"""Tầng tổng hợp: L1 cập nhật theo batch, L2/L3 refresh cuối tháng."""
import time

# thứ tự refresh: mart_portfolio_quarterly đọc từ các MV phía trước
MVS = ["mart.agg_portfolio_monthly", "mart.mart_credit_risk_monthly", "mart.mart_vintage",
       "mart.mart_roll_rate_monthly", "mart.mart_fraud_monthly", "mart.mart_portfolio_quarterly"]


def update_l1(cur, batch_id: int, key_from: int, key_to: int) -> dict:
    """Tính lại L1 cho các ngày của batch từ dw (DELETE rồi INSERT nên chạy lại batch không nhân đôi)."""
    cur.execute("DELETE FROM mart.agg_card_daily WHERE date_key BETWEEN %s AND %s", (key_from, key_to))
    cur.execute("""
        INSERT INTO mart.agg_card_daily (card_id, date_key, txn_count, amount_sum, amount_max, night_txn_count,
                                         online_txn_count, batch_id)
        SELECT c.card_id, f.date_key, count(*), sum(f.amount_usd), max(f.amount_usd),
               count(*) FILTER (WHERE t.is_night), count(*) FILTER (WHERE f.is_online), %s
        FROM dw.fact_card_transaction f
        JOIN dw.dim_card c ON c.card_key = f.card_key
        JOIN dw.dim_time t ON t.time_key = f.time_key
        WHERE f.date_key BETWEEN %s AND %s
        GROUP BY c.card_id, f.date_key""", (batch_id, key_from, key_to))
    n1 = cur.rowcount
    # bang không xác định (khách -1) ghi '??' – CTE ac của mart.agg_portfolio_monthly dùng cùng quy ước
    cur.execute("DELETE FROM mart.agg_category_daily WHERE date_key BETWEEN %s AND %s", (key_from, key_to))
    cur.execute("""
        INSERT INTO mart.agg_category_daily (date_key, category_key, customer_state, txn_count, amount_sum,
                                             active_cards, batch_id)
        SELECT f.date_key, f.category_key, coalesce(cu.state, '??'), count(*), sum(f.amount_usd),
               count(DISTINCT c.card_id), %s
        FROM dw.fact_card_transaction f
        JOIN dw.dim_card c ON c.card_key = f.card_key
        JOIN dw.dim_customer cu ON cu.customer_key = f.customer_key
        WHERE f.date_key BETWEEN %s AND %s
        GROUP BY f.date_key, f.category_key, coalesce(cu.state, '??')""", (batch_id, key_from, key_to))
    return {"agg_card_daily": n1, "agg_category_daily": cur.rowcount}


def refresh_mvs(cur) -> float:
    t0 = time.perf_counter()
    for mv in MVS:
        cur.execute(f"REFRESH MATERIALIZED VIEW CONCURRENTLY {mv}")
    return time.perf_counter() - t0
