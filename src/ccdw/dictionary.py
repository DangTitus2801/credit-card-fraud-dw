"""Xuất từ điển dữ liệu từ audit.v_data_dictionary + COMMENT ON TABLE → docs/results/data_dictionary.md."""
from ccdw.config import RESULTS_DIR
from ccdw.db import connect, fetch_dicts

ORDER = {"dim": 0, "fact": 1, "customer": 2, "agg": 3, "mart": 4}


def _rank(table: str) -> tuple:
    return (ORDER.get(table.split("_", maxsplit=1)[0], 9), table)


def export_dictionary() -> None:
    with connect("analyst") as c:
        cols = fetch_dicts(c, """SELECT schema_name, table_name, column_name, data_type, is_nullable, meaning, source,
                                        rule, ordinal_position
                                 FROM audit.v_data_dictionary ORDER BY schema_name, table_name, ordinal_position""")
        tdesc = {(r["s"], r["t"]): r["d"] for r in fetch_dicts(c, """
            SELECT n.nspname s, cl.relname t, obj_description(cl.oid, 'pg_class') d
            FROM pg_class cl JOIN pg_namespace n ON n.oid = cl.relnamespace
            WHERE n.nspname IN ('dw', 'mart') AND cl.relkind IN ('r', 'p', 'm') AND NOT cl.relispartition""")}
    tables: dict[tuple, list] = {}
    for r in cols:
        tables.setdefault((r["schema_name"], r["table_name"]), []).append(r)

    n_missing = sum(1 for r in cols if not r["meaning"])
    out = ["# Từ điển dữ liệu", "",
           "Sinh tự động bởi `python -m ccdw dictionary` từ `COMMENT ON` trong `sql/` "
           "(view `audit.v_data_dictionary`).",
           f"Gồm {len(tables)} bảng/view, {len(cols)} cột; cột chưa có mô tả: {n_missing}.", "",
           "Quy ước COMMENT: `ý nghĩa | nguồn | quy tắc`. Bảng: `Mức hạt | Loại`.", "", "## Mục lục", ""]
    keys = sorted(tables, key=lambda k: (k[0] != "dw", _rank(k[1])))
    out += [f"- [`{s}.{t}`](#{s}{t})" for s, t in keys]
    for s, t in keys:
        out += ["", f"## `{s}.{t}`", "", f"{tdesc.get((s, t)) or '(chưa có mô tả bảng)'}", "",
                "| # | Cột | Kiểu | Null | Ý nghĩa | Nguồn | Quy tắc |", "|---|---|---|---|---|---|---|"]
        for r in tables[(s, t)]:
            out.append(f"| {r['ordinal_position']} | `{r['column_name']}` | {r['data_type']} | {r['is_nullable']} | "
                       f"{(r['meaning'] or '').replace('|', '/')} | {r['source'] or ''} | {r['rule'] or ''} |")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / "data_dictionary.md"
    path.write_text("\n".join(out) + "\n", encoding="utf-8", newline="\n")
    print(f"[dictionary] {len(tables)} bảng, {len(cols)} cột, thiếu mô tả {n_missing} → {path}")
