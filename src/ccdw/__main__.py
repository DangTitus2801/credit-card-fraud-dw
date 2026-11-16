"""CLI: python -m ccdw <lệnh>."""
import argparse
import sys
import time
from datetime import date


def _d(s: str) -> date:
    return date.fromisoformat(s)


def cmd_init_db(args):
    from ccdw.initdb import init_db
    init_db(drop=args.drop)


def cmd_generate(args):
    from ccdw.generate import run_generate
    run_generate()


def cmd_load_history(args):
    from ccdw.etl.batch import load_history
    load_history(force=args.force)


def cmd_train(args):
    from ccdw.ml.train import train
    train(args.version)


def cmd_tune(args):
    from ccdw.ml.tune import run_tune
    run_tune()


def cmd_run_daily(args):
    from ccdw.etl.batch import run_daily
    run_daily(_d(args.date_from), _d(args.date_to), force=args.force)


def cmd_run_s5_tail(args):
    from ccdw.etl.batch import run_s5_tail
    run_s5_tail(force=args.force)


def cmd_refresh_marts(args):
    from ccdw.etl.batch import rebuild_marts
    rebuild_marts()


def cmd_test(args):
    from ccdw.checks import run_all_checks
    ok = run_all_checks(only=args.only)
    sys.exit(0 if ok else 1)


def cmd_bench(args):
    from ccdw.perf.benchmark import run_bench
    run_bench(x3=args.x3, repeat=args.repeat)


def cmd_dictionary(args):
    from ccdw.dictionary import export_dictionary
    export_dictionary()


def cmd_queries(args):
    from ccdw.rules_demo import export_queries
    export_queries()


def cmd_run_all(args):
    from datetime import timedelta

    from ccdw.config import DATA_END, MODEL_SCHEDULE
    from ccdw.etl.batch import load_history, rebuild_marts, run_daily, run_s5_tail
    from ccdw.generate import run_generate
    from ccdw.initdb import init_db
    from ccdw.ml.train import train

    t0 = time.perf_counter()
    init_db(drop=True)
    run_generate()
    load_history()
    train("v1")
    v2_start = MODEL_SCHEDULE["v2"]["valid_from"]
    run_daily(MODEL_SCHEDULE["v1"]["valid_from"], v2_start - timedelta(days=1))
    train("v2")
    run_daily(v2_start, DATA_END)
    run_s5_tail()
    rebuild_marts()
    from ccdw.dictionary import export_dictionary
    from ccdw.rules_demo import export_queries
    export_dictionary()
    export_queries()
    from ccdw.checks import run_all_checks
    ok = run_all_checks()
    print(f"[run-all] xong sau {(time.perf_counter() - t0) / 60:.1f} phút; kiểm thử {'ĐẠT' if ok else 'CÓ LỖI'}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m ccdw",
                                description="Kho dữ liệu thẻ tín dụng tích hợp phát hiện gian lận")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init-db", help="Tạo schema, bảng, seed (chạy sql/00–60)")
    s.add_argument("--drop", action="store_true", help="Xóa và tạo lại toàn bộ schema")
    s.set_defaults(func=cmd_init_db)

    s = sub.add_parser("generate", help="Sinh dữ liệu nguồn S1–S5, nạp src_core, ghi manifest")
    s.set_defaults(func=cmd_generate)

    s = sub.add_parser("load-history", help="12 batch HISTORY_MONTH của 2019")
    s.add_argument("--force", action="store_true")
    s.set_defaults(func=cmd_load_history)

    s = sub.add_parser("train", help="Huấn luyện fraud_gbm và đăng ký dim_model")
    s.add_argument("--version", required=True, choices=["v1", "v2"])
    s.set_defaults(func=cmd_train)

    s = sub.add_parser("tune", help="Chọn siêu tham số/feature/ngân sách cảnh báo trên dữ liệu 2019")
    s.set_defaults(func=cmd_tune)

    s = sub.add_parser("run-daily", help="Batch DAILY từng ngày")
    s.add_argument("--from", dest="date_from", required=True)
    s.add_argument("--to", dest="date_to", required=True)
    s.add_argument("--force", action="store_true")
    s.set_defaults(func=cmd_run_daily)

    s = sub.add_parser("run-s5-tail", help="Batch S5_TAIL 2021-01-01 → 2021-03-31")
    s.add_argument("--force", action="store_true")
    s.set_defaults(func=cmd_run_s5_tail)

    s = sub.add_parser("refresh-marts", help="Batch REBUILD_MART")
    s.set_defaults(func=cmd_refresh_marts)

    s = sub.add_parser("run-all", help="Chạy toàn bộ chuỗi (trừ bench và dashboard)")
    s.set_defaults(func=cmd_run_all)

    s = sub.add_parser("test", help="Kiểm thử T01–T11")
    s.add_argument("--only", nargs="*", help="Chỉ chạy các mã, ví dụ T01 T05")
    s.set_defaults(func=cmd_test)

    s = sub.add_parser("bench", help="Thí nghiệm hiệu năng E1–E3 (+E4)")
    s.add_argument("--x3", action="store_true", help="Thêm E4 trên dữ liệu ×3")
    s.add_argument("--repeat", type=int, default=10)
    s.set_defaults(func=cmd_bench)

    s = sub.add_parser("dictionary", help="Xuất từ điển dữ liệu markdown")
    s.set_defaults(func=cmd_dictionary)

    s = sub.add_parser("queries", help="Chạy sql/queries/*.sql, ghi minh chứng trước/sau R1–R9")
    s.set_defaults(func=cmd_queries)

    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
