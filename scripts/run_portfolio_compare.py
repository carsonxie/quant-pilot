"""P1-M4 组合对照 CLI：B0/B1/A/消融/F1/F2 + 实验落库.

默认 dry-run（只算 + 写报告）；`--apply` 才写 `experiments`。
期间默认 2019-01-02–2024-12-31（开发+验证；不使用 2025+ 测试集）。

Usage:
    uv run python scripts/run_portfolio_compare.py
    uv run python scripts/run_portfolio_compare.py --apply
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import polars as pl  # noqa: E402
import yaml  # noqa: E402

from backtest.portfolio_compare import run_comparison  # noqa: E402
from data_pipeline.duckdb_manager import DuckDBManager  # noqa: E402


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="P1-M4/M5 组合对照")
    parser.add_argument("--apply", action="store_true", help="写 experiments 表")
    parser.add_argument("--start", default="2020-01-02")
    parser.add_argument("--end", default="2024-12-31")
    parser.add_argument("--data-start", default="2019-01-02")
    parser.add_argument("--factors", nargs="*", default=["F1", "F2"])
    parser.add_argument("--milestone", default="P1M4")
    parser.add_argument("--tag", default="", help="运行标签 (如 -STRESS2X)")
    parser.add_argument("--purpose", default=None)
    parser.add_argument("--only", nargs="*", default=None, help="仅运行指定策略名")
    parser.add_argument("--factor-top-n", type=int, default=5)
    parser.add_argument("--out", default=None)
    parser.add_argument("--db", default=None)
    args = parser.parse_args()

    settings = yaml.safe_load(
        (PROJECT_ROOT / "config" / "settings.yaml").read_text(encoding="utf-8")
    )
    db_path = args.db or str(PROJECT_ROOT / settings["storage"]["db_path"])
    out_root = Path(args.out) if args.out else (
        PROJECT_ROOT / "data" / "backtests" / "portfolio_compare"
    )
    start = date.fromisoformat(args.start)
    end = date.fromisoformat(args.end)
    data_start = date.fromisoformat(args.data_start)

    db = DuckDBManager(db_path)
    try:
        result = run_comparison(
            db, settings, start, end, out_root,
            factors=tuple(args.factors), data_start=data_start,
            milestone=args.milestone, run_tag=args.tag,
            purpose=args.purpose,
            only=tuple(args.only) if args.only else None,
            factor_top_n=args.factor_top_n,
        )
        comparison = result["comparison"]
        print(f"run: {result['run_id']} | {start} → {end}")
        print(f"{'strategy':14s} {'annual':>9s} {'vol':>9s} {'mdd':>9s} "
              f"{'turnover':>9s} {'fees':>10s} {'final_nav':>12s}")
        for name, m in comparison["strategies"].items():
            print(
                f"{name:14s} {m['annual_return']:9.2%} {m['annual_vol']:9.2%} "
                f"{m['max_drawdown']:9.2%} {m['turnover']:9.2f} "
                f"{m['fees']:10.2f} {m['final_nav']:12.2f}"
            )
        if args.apply:
            records = result["experiments"]
            before = db.get_table_count("experiments")
            with db.transaction():
                db.upsert_experiment(pl.DataFrame(records, infer_schema_length=None))
            after = db.get_table_count("experiments")
            print(f"experiments: {before} → {after} (本次 {len(records)} 条)")
        else:
            print(f"[dry-run] 未写 experiments; 报告: {result['out_dir']}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
