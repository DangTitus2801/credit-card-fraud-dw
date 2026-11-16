"""Thí nghiệm hiệu năng: E1 phân vùng, E2 index, E3 tổng hợp trước, E4 (với --x3) lặp lại trên dữ liệu ×3.

Quy trình: VACUUM ANALYZE; mỗi cấu hình 3 lần khởi động + `repeat` lần đo (perf_counter); thứ tự cấu hình
xáo bằng rng(SEED); EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) một lần; so checksum kết quả giữa các cấu hình.
Chạy bằng role admin vì cần tạo/xóa bảng và index trong schema perf.
"""
import hashlib
import json
import os
import platform
import statistics
import time
from datetime import date, timedelta

import numpy as np

from ccdw.config import RESULTS_DIR, SEED
from ccdw.db import connect

WARMUP = 3

FACT_INDEXES = ["(card_key, txn_ts)", "(date_key)", "(category_key, date_key)"]


# ---------------------------------------------------------------- tiện ích đo

def _p95(xs):
    return float(np.percentile(xs, 95))


def _plan_summary(plan: dict) -> dict:
    """Rút gọn kế hoạch: thời gian, buffer, các nút quét và số partition bị quét."""
    root = plan["Plan"]
    scans, nodes = [], []

    def walk(n):
        nodes.append(n["Node Type"])
        if "Relation Name" in n:
            scans.append({"node": n["Node Type"], "relation": n["Relation Name"],
                          "index": n.get("Index Name"), "rows": n.get("Actual Rows"),
                          "loops": n.get("Actual Loops")})
        for ch in n.get("Plans", []):
            walk(ch)
    walk(root)
    rels = {s["relation"] for s in scans}
    return {
        "planning_ms": plan.get("Planning Time"), "execution_ms": plan.get("Execution Time"),
        "shared_hit": root.get("Shared Hit Blocks"), "shared_read": root.get("Shared Read Blocks"),
        "temp_written": root.get("Temp Written Blocks"),
        "partitions_scanned": sorted(r for r in rels if r.startswith(("fact_card_transaction_", "fact_txn_x3_"))),
        "scan_nodes": scans, "node_types": sorted(set(nodes)),
    }


def _explain(cur, sql, params=None) -> dict:
    cur.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql, params)
    return _plan_summary(cur.fetchone()[0][0])


def _checksum(cur, sql, params=None) -> str:
    cur.execute(f"SELECT md5(coalesce(string_agg(x::text, '|' ORDER BY x::text), '')) FROM ({sql}) x", params)
    return cur.fetchone()[0]


def _time(fn, repeat: int) -> list[float]:
    for _ in range(WARMUP):
        fn()
    out = []
    for _ in range(repeat):
        t0 = time.perf_counter()
        fn()
        out.append((time.perf_counter() - t0) * 1000)
    return out


def _run_configs(cur, configs: dict, repeat: int, rng) -> dict:
    """configs: tên → dict(setup=callable|None, run=callable, explain=(sql, params), checksum=callable)."""
    order = list(configs)
    rng.shuffle(order)
    res = {}
    for name in order:
        cfg = configs[name]
        if cfg.get("setup"):
            cfg["setup"]()
        # "lần đầu": đo ngay sau khi dựng cấu hình, trước các lần khởi động làm ấm buffer
        t0 = time.perf_counter()
        cfg["run"]()
        cold_ms = (time.perf_counter() - t0) * 1000
        times = _time(cfg["run"], repeat)
        res[name] = {"cold_ms": round(cold_ms, 3),
                     "median_ms": round(statistics.median(times), 3), "p95_ms": round(_p95(times), 3),
                     "min_ms": round(min(times), 3), "runs_ms": [round(t, 3) for t in times],
                     "checksum": cfg["checksum"](), "plan": _explain(cur, *cfg["explain"]),
                     **cfg.get("extra", dict)()}
    sums = {r["checksum"] for r in res.values()}
    return {"order": order, "configs": res, "checksums_equal": len(sums) == 1}


# ---------------------------------------------------------------- chuẩn bị bảng perf

def _prepare_nopart(cur, src="dw.fact_card_transaction", dst="perf.fact_txn_nopart") -> None:
    cur.execute(f"DROP TABLE IF EXISTS {dst}")
    cur.execute(f"CREATE TABLE {dst} AS SELECT * FROM {src} ORDER BY txn_ts")
    _create_fact_indexes(cur, dst)


def _create_fact_indexes(cur, table) -> None:
    name = table.split(".")[1]
    cur.execute(f"CREATE UNIQUE INDEX {name}_uq ON {table} (trans_num, txn_ts)")
    for i, cols in enumerate(FACT_INDEXES):
        cur.execute(f"CREATE INDEX {name}_ix{i} ON {table} {cols}")


def _drop_secondary(cur, table) -> None:
    """Bỏ mọi index (kể cả unique) để cấu hình 'không index' thực sự quét tuần tự."""
    name = table.split(".")[1]
    cur.execute(f"DROP INDEX IF EXISTS perf.{name}_uq")
    for i in range(len(FACT_INDEXES)):
        cur.execute(f"DROP INDEX IF EXISTS perf.{name}_ix{i}")
    cur.execute(f"DROP INDEX IF EXISTS perf.{name}_brin")


def _prepare_x3(cur) -> None:
    """perf.fact_txn_x3 (phân vùng theo tháng như dw) và bản không phân vùng; bản sao có trans_num hậu tố -2, -3."""
    cur.execute("DROP TABLE IF EXISTS perf.fact_txn_x3")
    cur.execute("CREATE TABLE perf.fact_txn_x3 (LIKE dw.fact_card_transaction INCLUDING DEFAULTS) "
                "PARTITION BY RANGE (txn_ts)")
    cur.execute("ALTER TABLE perf.fact_txn_x3 ALTER COLUMN trans_num TYPE varchar(40)")   # hậu tố -2, -3
    m = date(2019, 1, 1)
    while m < date(2021, 1, 1):
        nxt = (m.replace(day=28) + timedelta(days=4)).replace(day=1)
        cur.execute(f"CREATE TABLE perf.fact_txn_x3_{m:%Y%m} PARTITION OF perf.fact_txn_x3 "
                    f"FOR VALUES FROM ('{m}') TO ('{nxt}')")
        m = nxt
    cols = ("transaction_key, trans_num, txn_ts, date_key, time_key, customer_key, card_key, merchant_key, "
            "category_key, amount_usd, distance_km, customer_age, secs_since_prev_txn, is_online, source_system, "
            "source_row_id, batch_id, load_ts")
    sel = cols.replace("trans_num,", "trans_num || s.suffix,")
    cur.execute(f"""INSERT INTO perf.fact_txn_x3 ({cols})
                    SELECT {sel} FROM dw.fact_card_transaction
                    CROSS JOIN (VALUES (''), ('-2'), ('-3')) s(suffix)""")
    _create_fact_indexes(cur, "perf.fact_txn_x3")
    _prepare_nopart(cur, "perf.fact_txn_x3", "perf.fact_txn_x3_nopart")


# ---------------------------------------------------------------- thí nghiệm

E1_SQL = """
SELECT f.category_key, count(*) AS txn_count, sum(f.amount_usd) AS amount_sum, count(DISTINCT c.card_id) AS active_cards
FROM {t} f JOIN dw.dim_card c ON c.card_key = f.card_key
WHERE f.txn_ts >= '2020-03-01' AND f.txn_ts < '2020-04-01'
GROUP BY f.category_key"""


def e1(cur, repeat, rng, part="dw.fact_card_transaction", nopart="perf.fact_txn_nopart") -> dict:
    def cfg(t):
        sql = E1_SQL.format(t=t)
        return {"run": lambda: cur.execute(sql).fetchall(), "explain": (sql, None),
                "checksum": lambda: _checksum(cur, sql)}
    out = _run_configs(cur, {"a_partitioned": cfg(part), "b_no_partition": cfg(nopart)}, repeat, rng)
    out["query"] = E1_SQL.format(t="<bảng>").strip()
    return out


E2_SQL = """
SELECT trans_num, txn_cnt_24h, amt_sum_24h FROM (
    SELECT trans_num, txn_ts,
           count(*) OVER w AS txn_cnt_24h, coalesce(sum(amount_usd) OVER w, 0) AS amt_sum_24h
    FROM {t}
    WHERE card_key = ANY(%(keys)s) AND txn_ts >= %(d0)s AND txn_ts < %(d2)s
    WINDOW w AS (ORDER BY txn_ts RANGE BETWEEN INTERVAL '24 hours' PRECEDING AND CURRENT ROW EXCLUDE GROUP)
) x WHERE txn_ts >= %(d1)s"""


def _e2_pairs(cur, rng, n=20) -> list[dict]:
    """20 cặp thẻ-ngày cố định; lọc theo tập card_key của cùng card_id (SCD2)."""
    cur.execute("""SELECT k.card_id, f.date_key FROM dw.fact_card_transaction f JOIN dw.dim_card k
                   ON k.card_key = f.card_key WHERE f.txn_ts >= '2020-01-01'
                   GROUP BY 1, 2 HAVING count(*) >= 3 ORDER BY 1, 2""")
    rows = cur.fetchall()
    pick = sorted(rng.choice(len(rows), size=n, replace=False))
    pairs = []
    for i in pick:
        card_id, dk = rows[i]
        cur.execute("SELECT array_agg(card_key) FROM dw.dim_card WHERE card_id = %s", (card_id,))
        keys = cur.fetchone()[0]
        d1 = date(dk // 10000, dk // 100 % 100, dk % 100)
        pairs.append({"card_id": card_id, "keys": keys, "d0": d1 - timedelta(days=1), "d1": d1,
                      "d2": d1 + timedelta(days=1)})
    return pairs


def _index_size(cur, name) -> int | None:
    cur.execute("SELECT pg_relation_size(to_regclass(%s))", (name,))
    return cur.fetchone()[0]


def e2(cur, repeat, rng, table="perf.fact_txn_nopart") -> dict:
    pairs = _e2_pairs(cur, rng)
    sql = E2_SQL.format(t=table)
    name = table.split(".")[1]

    def run():
        for p in pairs:
            cur.execute(sql, p).fetchall()

    def checksum():
        rows = []
        for p in pairs:
            rows += [str(r) for r in cur.execute(sql, p).fetchall()]
        return hashlib.md5("|".join(sorted(rows)).encode()).hexdigest()

    def setup(kind):
        def f():
            _drop_secondary(cur, table)
            if kind == "btree":
                cur.execute(f"CREATE INDEX {name}_ix0 ON {table} (card_key, txn_ts)")
            elif kind == "brin":
                cur.execute(f"CREATE INDEX {name}_brin ON {table} USING brin (txn_ts)")
            cur.execute(f"ANALYZE {table}")
        return f

    configs = {
        "a_no_index": {"setup": setup("none"), "run": run, "checksum": checksum, "explain": (sql, pairs[0]),
                       "extra": lambda: {"index_bytes": 0}},
        "b_btree_card_ts": {"setup": setup("btree"), "run": run, "checksum": checksum, "explain": (sql, pairs[0]),
                            "extra": lambda: {"index_bytes": _index_size(cur, f"perf.{name}_ix0")}},
        "c_brin_ts": {"setup": setup("brin"), "run": run, "checksum": checksum, "explain": (sql, pairs[0]),
                      "extra": lambda: {"index_bytes": _index_size(cur, f"perf.{name}_brin")}},
    }
    out = _run_configs(cur, configs, repeat, rng)
    # trả bảng về trạng thái đủ index như dw
    _drop_secondary(cur, table)
    for i, cols in enumerate(FACT_INDEXES):
        cur.execute(f"CREATE INDEX {name}_ix{i} ON {table} {cols}")
    cur.execute(f"ANALYZE {table}")
    out["pairs"] = [{"card_id": p["card_id"], "date": str(p["d1"])} for p in pairs]
    out["unit"] = "thời gian cho cả 20 cặp thẻ-ngày"
    return out


E3_DW = """
SELECT d.month_key, f.category_key, coalesce(cu.state, '??') AS customer_state,
       count(*) AS txn_count, sum(f.amount_usd) AS amount_sum
FROM dw.fact_card_transaction f
JOIN dw.dim_date d ON d.date_key = f.date_key
JOIN dw.dim_customer cu ON cu.customer_key = f.customer_key
GROUP BY 1, 2, 3"""
E3_MART = """
SELECT month_key, category_key, customer_state, txn_count, amount_sum FROM mart.agg_portfolio_monthly"""


def e3(cur, repeat, rng) -> dict:
    configs = {
        "a_from_dw": {"run": lambda: cur.execute(E3_DW).fetchall(), "explain": (E3_DW, None),
                      "checksum": lambda: _checksum(cur, E3_DW)},
        "b_from_mart": {"run": lambda: cur.execute(E3_MART).fetchall(), "explain": (E3_MART, None),
                        "checksum": lambda: _checksum(cur, E3_MART)},
    }
    out = _run_configs(cur, configs, repeat, rng)
    refresh = []
    for _ in range(3):
        t0 = time.perf_counter()
        cur.execute("REFRESH MATERIALIZED VIEW CONCURRENTLY mart.agg_portfolio_monthly")
        refresh.append((time.perf_counter() - t0) * 1000)
    out["refresh_agg_portfolio_monthly_ms"] = {"median": round(statistics.median(refresh), 1),
                                               "runs": [round(x, 1) for x in refresh]}
    return out


# ---------------------------------------------------------------- máy và báo cáo

def _ram_gb() -> float | None:
    try:
        if platform.system() == "Windows":
            import ctypes

            class MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = MS()
            m.dwLength = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return round(m.ullTotalPhys / 2**30, 1)
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30, 1)
    except Exception:
        return None


def _machine(cur) -> dict:
    info = {"os": platform.platform(), "cpu": platform.processor(), "logical_cpus": os.cpu_count(),
            "ram_gb": _ram_gb()}
    for k, q in [("pg_version", "SELECT version()"), ("shared_buffers", "SHOW shared_buffers"),
                 ("work_mem", "SHOW work_mem"), ("max_parallel_workers_per_gather",
                                                 "SHOW max_parallel_workers_per_gather"),
                 ("fact_rows", "SELECT count(*) FROM dw.fact_card_transaction"),
                 ("fact_size", "SELECT pg_size_pretty(sum(pg_total_relation_size(inhrelid))) FROM pg_inherits "
                               "WHERE inhparent = 'dw.fact_card_transaction'::regclass")]:
        cur.execute(q)
        info[k] = str(cur.fetchone()[0])
    return info


def _md_table(exp: dict, extra_cols=()) -> list[str]:
    lines = ["| Cấu hình | Lần đầu (ms) | Trung vị (ms) | P95 (ms) | Min (ms) | Thời gian thực thi EXPLAIN (ms) "
             "| Buffer hit/read |" + "".join(f" {c} |" for c in extra_cols),
             "|---|---|---|---|---|---|---|" + "---|" * len(extra_cols)]
    for name in sorted(exp["configs"]):
        r = exp["configs"][name]
        p = r["plan"]
        lines.append(f"| {name} | {r.get('cold_ms', '')} | {r['median_ms']} | {r['p95_ms']} | {r['min_ms']} | "
                     f"{p['execution_ms']} | {p['shared_hit']}/{p['shared_read']} |"
                     + "".join(f" {r.get(c, '')} |" for c in extra_cols))
    lines.append(f"\nThứ tự chạy (xáo bằng rng): {', '.join(exp['order'])}. "
                 f"Checksum kết quả giống nhau giữa các cấu hình: **{'có' if exp['checksums_equal'] else 'KHÔNG'}**.")
    return lines


def _speedup(exp, slow, fast) -> str:
    a, b = exp["configs"][slow]["median_ms"], exp["configs"][fast]["median_ms"]
    return f"{a / b:.1f}×" if b else "–"


def _write_md(results: dict, machine: dict) -> None:
    L = ["# Kết quả thí nghiệm hiệu năng", "",
         f"Sinh bởi `python -m ccdw bench` lúc {time.strftime('%Y-%m-%d %H:%M')}. Mỗi cấu hình 3 lần khởi động "
         f"+ {results['repeat']} lần đo; số liệu là thời gian phía client (`time.perf_counter`). "
         "\"Lần đầu\" là lần chạy ngay sau khi dựng cấu hình, trước các lần khởi động; các cột còn lại đo trên "
         "buffer đã ấm. Không thể xóa page cache của máy chủ từ trong script nên đây không phải cold cache tuyệt đối.",
         "", "## Cấu hình máy", ""]
    L += [f"- **{k}**: {v}" for k, v in machine.items()]
    if "E1" in results:
        e = results["E1"]
        L += ["", "## E1 · Phân vùng – giao dịch tháng 2020-03 theo ngành", "", "```sql", e["query"], "```", ""]
        L += _md_table(e)
        pa = e["configs"]["a_partitioned"]["plan"]["partitions_scanned"]
        L += ["", f"Partition bị quét ở (a): {len(pa)} – {', '.join(pa)}. "
                  f"Tăng tốc (b)/(a): {_speedup(e, 'b_no_partition', 'a_partitioned')}."]
    if "E2" in results:
        e = results["E2"]
        L += ["", "## E2 · Index – velocity 24h của 1 thẻ trong 1 ngày (20 cặp thẻ-ngày)", "",
              "Đo tổng thời gian cho 20 truy vấn; bảng `perf.fact_txn_nopart`.", ""]
        L += _md_table(e, extra_cols=("index_bytes",))
        for n, r in sorted(e["configs"].items()):
            nodes = ", ".join(sorted({f"{s['node']}" + (f" ({s['index']})" if s['index'] else "")
                                      for s in r["plan"]["scan_nodes"]}))
            L.append(f"- {n}: {nodes}")
        L += [f"\nTăng tốc không index / B-tree: {_speedup(e, 'a_no_index', 'b_btree_card_ts')}; "
              f"không index / BRIN: {_speedup(e, 'a_no_index', 'c_brin_ts')}."]
    if "E3" in results:
        e = results["E3"]
        L += ["", "## E3 · Tổng hợp trước – tháng × ngành × bang, cả 2 năm", ""]
        L += _md_table(e)
        L += ["", f"Tăng tốc dw / mart: {_speedup(e, 'a_from_dw', 'b_from_mart')}. Thời gian "
                  f"`REFRESH MATERIALIZED VIEW CONCURRENTLY mart.agg_portfolio_monthly` (trung vị 3 lần): "
                  f"{e['refresh_agg_portfolio_monthly_ms']['median']} ms."]
    if "E4" in results:
        e = results["E4"]
        L += ["", "## E4 · Lặp E1, E2 trên dữ liệu ×3 (`perf.fact_txn_x3`)", "", "### E1 ×3", ""]
        L += _md_table(e["E1"])
        L += ["", f"Tăng tốc: {_speedup(e['E1'], 'b_no_partition', 'a_partitioned')}", "", "### E2 ×3", ""]
        L += _md_table(e["E2"], extra_cols=("index_bytes",))
    L += ["", "Chi tiết từng lần đo và kế hoạch thực thi: `perf_E*.json`.", ""]
    (RESULTS_DIR / "perf.md").write_text("\n".join(L), encoding="utf-8", newline="\n")


def run_bench(x3: bool = False, repeat: int = 10) -> dict:
    t0 = time.perf_counter()
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng([SEED, 15])
    results = {"repeat": repeat}
    with connect("admin", autocommit=True) as conn, conn.cursor() as cur:
        print("[bench] chuẩn bị perf.fact_txn_nopart + VACUUM ANALYZE")
        _prepare_nopart(cur)
        for t in ["dw.fact_card_transaction", "perf.fact_txn_nopart", "dw.dim_card", "dw.dim_customer",
                  "dw.dim_date", "mart.agg_portfolio_monthly"]:
            cur.execute(f"VACUUM ANALYZE {t}")
        machine = _machine(cur)
        for name, fn in [("E1", lambda: e1(cur, repeat, rng)), ("E2", lambda: e2(cur, repeat, rng)),
                         ("E3", lambda: e3(cur, repeat, rng))]:
            print(f"[bench] {name} …")
            results[name] = fn()
            (RESULTS_DIR / f"perf_{name}.json").write_text(
                json.dumps(results[name], ensure_ascii=False, indent=1, default=str), encoding="utf-8",
                newline="\n")
        if x3:
            print("[bench] E4: tạo dữ liệu ×3 …")
            _prepare_x3(cur)
            for t in ["perf.fact_txn_x3", "perf.fact_txn_x3_nopart"]:
                cur.execute(f"VACUUM ANALYZE {t}")
            results["E4"] = {"E1": e1(cur, repeat, rng, "perf.fact_txn_x3", "perf.fact_txn_x3_nopart"),
                             "E2": e2(cur, repeat, rng, "perf.fact_txn_x3_nopart")}
            (RESULTS_DIR / "perf_E4.json").write_text(
                json.dumps(results["E4"], ensure_ascii=False, indent=1, default=str), encoding="utf-8",
                newline="\n")
    _write_md(results, machine)
    for k in ["E1", "E2", "E3"]:
        r = results[k]["configs"]
        print(f"[bench] {k}: " + ", ".join(f"{n} {v['median_ms']} ms" for n, v in sorted(r.items()))
              + f"; checksum giống nhau: {results[k]['checksums_equal']}")
    print(f"[bench] xong ({time.perf_counter() - t0:.0f}s) → docs/results/perf.md")
    return results
