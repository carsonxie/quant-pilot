"""把已核验权益事件应用到指定账户 (P1-M1-03).

默认 dry-run (只规划 + 报告); `--apply` 才写账户账本。
真实账户 (mode=real) 需 `--allow-real` 显式授权; 建议先在 paper/backtest 账户验证。

Usage:
    uv run python scripts/apply_equity_to_account.py --account SIM-M13
    uv run python scripts/apply_equity_to_account.py --account SIM-M13 --apply
    uv run python scripts/apply_equity_to_account.py --account REAL-1 --apply --allow-real
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import yaml  # noqa: E402

from data_pipeline.accounting import AccountError  # noqa: E402
from data_pipeline.duckdb_manager import DuckDBManager  # noqa: E402
from data_pipeline.equity_accounting import apply_equity_events  # noqa: E402


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="权益事件入账 (P1-M1-03)")
    parser.add_argument("--db", default=None)
    parser.add_argument("--account", required=True)
    parser.add_argument("--apply", action="store_true", help="写账户账本 (默认 dry-run)")
    parser.add_argument(
        "--allow-real", action="store_true",
        help="允许真实账户写入 (需用户明确启用)",
    )
    parser.add_argument("--report", default=None)
    args = parser.parse_args()

    with open(PROJECT_ROOT / "config" / "settings.yaml", encoding="utf-8") as fh:
        settings = yaml.safe_load(fh)
    db_path = args.db or str(PROJECT_ROOT / settings["storage"]["db_path"])

    db = DuckDBManager(db_path)
    try:
        if args.apply and args.allow_real:
            print("⚠️ 已启用真实账户写入 (--allow-real); 请确认账户与授权。")
        report = apply_equity_events(
            db, args.account,
            apply=args.apply, allow_real=args.allow_real,
            report_path=args.report,
        )
    except AccountError as exc:
        print(f"[ERROR] {exc}")
        raise SystemExit(1) from None
    finally:
        db.close()

    print(f"账户: {report['account_id']} ({report['account_mode']}) | applied={report['applied']}")
    print(f"已核验事件: {report['equity_events_verified']} | 计划: {report['planned']}")
    print(f"新增: {report['inserted']} | 去重: {report['skipped_existing']}")
    print(f"现金: {report['cash_before']:.2f} → {report['cash_after']:.2f}")
    print(f"应收: {report['receivable_before']:.2f} → {report['receivable_after']:.2f}")
    print("持仓变化:")
    symbols = sorted(set(report["positions_before"]) | set(report["positions_after"]))
    for symbol in symbols:
        before = report["positions_before"].get(symbol, 0.0)
        after = report["positions_after"].get(symbol, 0.0)
        print(f"  {symbol}: {before:.4f} → {after:.4f}")
    if report["skipped"]:
        print(f"跳过 {len(report['skipped'])} 项 (示例: {report['skipped'][0]})")
    print(f"报告: {report['report_path']}")


if __name__ == "__main__":
    main()
