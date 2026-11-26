"""P1-M1-03 权益事件入账副本演练 (不触碰真实账本).

流程:
  1. 真实库 → 副本 `data/backups/rehearsal_m1_3.duckdb` (DuckDB 原生复制)
  2. 副本中创建 paper 账户: 存入 100,000, 在 11 个标的首个权益事件前各买 1,000 份
  3. 应用 13 条已核验事件 (拆分/合并/分红) → 核对份额/现金/应收
  4. 幂等重跑 → 0 新增
  5. 报告 `data/backups/rehearsal_m1_3_report.json`

真实库只读复制, 不写入任何账户/账本事件。

Usage:
    uv run python scripts/rehearsal_m1_3.py
"""

from __future__ import annotations

import json
import sys
from datetime import date, datetime, time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from data_pipeline.accounting import AccountEvent, AccountService, make_event_id  # noqa: E402
from data_pipeline.duckdb_manager import DuckDBManager  # noqa: E402
from data_pipeline.equity_accounting import apply_equity_events  # noqa: E402

ACCOUNT = "SIM-M13"
DEPOSIT = 100_000.0
SHARES = 1_000.0
COPY_PATH = PROJECT_ROOT / "data" / "backups" / "rehearsal_m1_3.duckdb"
REPORT_PATH = PROJECT_ROOT / "data" / "backups" / "rehearsal_m1_3_report.json"
REAL_DB = PROJECT_ROOT / "data" / "quant_pilot.duckdb"

# 每个标的首个权益事件日 (用于在事件前建仓; 512480/512690 后续事件作用于已有持仓)
FIRST_EVENTS = [
    ("159928", date(2021, 6, 25), 4.0),
    ("512010", date(2021, 6, 28), 4.0),
    ("512690", date(2021, 5, 17), 2.0),
    ("512480", date(2021, 3, 29), 2.0),
    ("513100", date(2022, 1, 14), 5.0),
    ("513500", date(2022, 3, 30), 2.0),
    ("159941", date(2022, 7, 5), 4.0),
    ("512100", date(2022, 9, 5), 0.36555),
    ("516160", date(2024, 9, 18), 0.30912005),
    ("510500", date(2022, 8, 29), 1.14542),
    ("159995", date(2026, 7, 7), 2.0),
]
SECOND_SPLIT = ("512480", date(2026, 7, 3), 2.0)
EXPECTED_POSITIONS = {
    "159928": 4_000.0,
    "512010": 4_000.0,
    "512690": 2_000.0,
    "512480": 4_000.0,   # 2021 ×2, 2026 ×2
    "513100": 5_000.0,
    "513500": 2_000.0,
    "159941": 4_000.0,
    "512100": 365.55,
    "516160": 309.12005,
    "510500": 1_145.42,
    "159995": 2_000.0,
}
EXPECTED_DIVIDEND = 2_000.0 * 0.35  # 512690 2021-05-17 拆分后 2000 份 × 0.35


def _copy_database(src: Path, dst: Path) -> None:
    if dst.exists():
        dst.unlink()
    db = DuckDBManager(str(src))
    try:
        db.conn.execute(f"ATTACH '{dst.as_posix()}' AS _rehearsal")
        current = db.conn.execute("SELECT current_database()").fetchone()[0]
        db.conn.execute(f'COPY FROM DATABASE "{current}" TO _rehearsal')
        db.conn.execute("DETACH _rehearsal")
    finally:
        db.close()


def _account_count(db_path: Path) -> int:
    db = DuckDBManager(str(db_path))
    try:
        return int(db.get_table_count("accounts"))
    finally:
        db.close()


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    real_accounts_before = _account_count(REAL_DB)

    _copy_database(REAL_DB, COPY_PATH)
    db = DuckDBManager(str(COPY_PATH))
    try:
        service = AccountService(db)
        service.ensure_account(ACCOUNT, name="P1-M1-03 权益入账演练", mode="paper")

        events: list[AccountEvent] = []
        event_time = datetime(2021, 1, 4, 9, 0)
        events.append(AccountEvent(
            event_id=make_event_id(ACCOUNT, "deposit", event_time),
            account_id=ACCOUNT, event_type="deposit", event_time=event_time,
            amount=DEPOSIT, source="manual",
        ))
        buys = []
        for symbol, first_event, _ratio in FIRST_EVENTS:
            row = db.conn.execute(
                "SELECT date, close FROM ohlcv_daily WHERE symbol = ? AND date < ? "
                "ORDER BY date DESC LIMIT 1",
                [symbol, first_event],
            ).fetchone()
            if row is None:
                raise SystemExit(f"{symbol} 事件前无行情")
            buy_date, close = row
            buy_time = datetime.combine(buy_date, time(9, 30))
            events.append(AccountEvent(
                event_id=make_event_id(
                    ACCOUNT, "trade", buy_time, symbol=symbol,
                    side="BUY", shares=SHARES, price=float(close),
                ),
                account_id=ACCOUNT, event_type="trade", event_time=buy_time,
                symbol=symbol, side="BUY", shares=SHARES, price=float(close),
                fee=0.0, source="manual",
            ))
            buys.append({
                "symbol": symbol, "date": str(buy_date), "price": float(close),
                "shares": SHARES, "cost": SHARES * float(close),
            })
        service.import_events(events)

        report = apply_equity_events(db, ACCOUNT, apply=True)
        state = service.current_state(ACCOUNT)
        again = apply_equity_events(db, ACCOUNT, apply=True)

        expected_cash = DEPOSIT - sum(item["cost"] for item in buys) + EXPECTED_DIVIDEND
        actual_positions = {k: round(v, 6) for k, v in state.positions_summary().items()}
        checks = {
            "positions": {
                symbol: abs(state.shares_of(symbol) - expected) <= 1e-6
                for symbol, expected in EXPECTED_POSITIONS.items()
            },
            "cash": abs(state.cash - expected_cash) <= 0.01,
            "receivable_zero": abs(state.receivable) <= 1e-9,
            "inserted": report["inserted"],
            "idempotent_inserted": again["inserted"],
            "idempotent_skipped": again["skipped_existing"],
        }
        ok = (
            all(checks["positions"].values())
            and checks["cash"]
            and checks["receivable_zero"]
            and report["inserted"] == 14
            and again["inserted"] == 0
        )
        payload = {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "real_db": str(REAL_DB),
            "copy": str(COPY_PATH),
            "account": ACCOUNT,
            "buys": buys,
            "expected": {
                "positions": EXPECTED_POSITIONS,
                "dividend": EXPECTED_DIVIDEND,
                "cash": expected_cash,
            },
            "actual": {
                "positions": actual_positions,
                "cash": state.cash,
                "receivable": state.receivable,
            },
            "planned": report["planned"],
            "inserted": report["inserted"],
            "skipped": report["skipped"],
            "idempotent": {
                "inserted": again["inserted"],
                "skipped_existing": again["skipped_existing"],
            },
            "checks": checks,
            "real_accounts_before": real_accounts_before,
            "real_accounts_after": _account_count(REAL_DB),
            "ok": ok,
        }
        REPORT_PATH.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8",
        )
        print(f"演练账户: {ACCOUNT} (paper) | 事件 {report['planned']} | 新增 {report['inserted']}")
        print(f"现金: {state.cash:.2f} (期望 {expected_cash:.2f})")
        print(f"应收: {state.receivable:.2f}")
        print("持仓:")
        for symbol in sorted(EXPECTED_POSITIONS):
            print(
                f"  {symbol}: {state.shares_of(symbol):.4f} "
                f"(期望 {EXPECTED_POSITIONS[symbol]:.4f})"
            )
        print(f"幂等重跑: inserted={again['inserted']}, skipped={again['skipped_existing']}")
        print(f"真实库账户数: {real_accounts_before} → {payload['real_accounts_after']}")
        print(f"报告: {REPORT_PATH}")
        print(f"结果: {'OK' if ok else 'FAILED'}")
        if not ok:
            raise SystemExit(1)
    finally:
        db.close()


if __name__ == "__main__":
    main()
