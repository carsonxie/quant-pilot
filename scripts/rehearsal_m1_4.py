"""P1-M1-04 状态化 ATR 回测对照演练 (真实 510300; 不写库).

对照:
  - 关闭 (默认): 买入持有, 应保持 510300 年化偏差 <1% (既有验收);
  - 开启: T 日收盘触发 → T+1 开盘卖出; 记录止损次数/首笔;
  - 对齐: 从首次买入日独立回放 `update_position_states` 至首个触发日,
    核对 stop_price / high_water / atr 与引擎记录一致。

输出: data/backups/rehearsal_m1_4_report.json
Usage:
    uv run python scripts/rehearsal_m1_4.py
"""

from __future__ import annotations

import json
import sys
from datetime import date, datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import polars as pl  # noqa: E402
import yaml  # noqa: E402

from backtest.custom_loop import run_custom_backtest  # noqa: E402
from data_pipeline.duckdb_manager import DuckDBManager  # noqa: E402
from strategies.risk_manager import RiskManager  # noqa: E402
from strategies.strategy_states import PositionState, update_position_states  # noqa: E402

SYMBOL = "510300"
REPORT_PATH = PROJECT_ROOT / "data" / "backups" / "rehearsal_m1_4_report.json"


def _bench_annual(dates: list[date], df: pl.DataFrame) -> float:
    entry_date = dates[1] if len(dates) > 1 else dates[0]
    entry_price = float(df.filter(pl.col("date") == entry_date)["open"][0])
    exit_price = float(df.filter(pl.col("date") == dates[-1])["close"][0])
    years = max(len(dates) - 1, 1) / 252.0
    return (exit_price / entry_price) ** (1.0 / years) - 1.0


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    with open(PROJECT_ROOT / "config" / "settings.yaml", encoding="utf-8") as fh:
        settings = yaml.safe_load(fh)
    db = DuckDBManager(str(PROJECT_ROOT / settings["storage"]["db_path"]))
    try:
        df = db.get_ohlcv(symbols=[SYMBOL])
        meta = db.get_etf_metadata(symbols=[SYMBOL])
    finally:
        db.close()
    if df.is_empty():
        raise SystemExit("510300 无行情")

    settlement_type = "T+1"
    if not meta.is_empty() and "settlement_type" in meta.columns:
        settlement_type = str(meta["settlement_type"][0])

    dates = sorted(df["date"].to_list())
    targets = pl.DataFrame({
        "date": [dates[0]], "symbol": [SYMBOL], "weight": [1.0],
    })
    common = {
        "settlement": {SYMBOL: settlement_type},
        "initial_cash": float(settings.get("backtest", {}).get("initial_cash", 100_000.0)),
        "settings": settings,
    }
    off = run_custom_backtest(df, targets, stateful_atr=False, **common)
    on = run_custom_backtest(df, targets, stateful_atr=True, **common)
    bench = _bench_annual(dates, df)
    gap_off = abs(off.metrics["annual_return"] - bench)

    stops = [t for t in on.trades if t.note == "状态化ATR止损"]
    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "symbol": SYMBOL,
        "settlement": settlement_type,
        "dates": {"start": str(dates[0]), "end": str(dates[-1])},
        "benchmark_annual": bench,
        "off": {
            "annual_return": off.metrics["annual_return"],
            "final_nav": off.metrics["final_nav"],
            "gap": gap_off,
            "stop_events": len(off.stop_events),
            "trades": len(off.trades),
        },
        "on": {
            "annual_return": on.metrics["annual_return"],
            "final_nav": on.metrics["final_nav"],
            "stop_events": len(on.stop_events),
            "stop_trades": len(stops),
            "first_stop_trade": (
                {
                    "date": str(stops[0].trade_date), "shares": stops[0].shares,
                    "price": stops[0].price,
                } if stops else None
            ),
        },
        "alignment": None,
        "ok": False,
    }

    if on.stop_events:
        first = on.stop_events[0]
        signal_date = date.fromisoformat(first["signal_date"])
        first_buy = next(t for t in on.trades if t.side == "BUY")
        entry_date = first_buy.trade_date
        risk_cfg = settings.get("risk_management", {})
        rm = RiskManager(
            atr_period=int(risk_cfg.get("atr_period", 14)),
            atr_multiplier=float(risk_cfg.get("atr_multiplier", 2.0)),
        )
        states = {
            SYMBOL: PositionState(
                symbol=SYMBOL, has_position=True, entry_date=entry_date,
            )
        }
        triggered: list[str] = []
        for day in [d for d in dates if entry_date <= d <= signal_date]:
            states, triggered, _ = update_position_states(
                states, rm, df.filter(pl.col("date") <= day),
                held_symbols={SYMBOL}, entry_dates={SYMBOL: entry_date},
                as_of=day, cooldown_days=5,
            )
        state = states[SYMBOL]
        match = (
            SYMBOL in triggered
            and state.stop_price is not None
            and abs(state.stop_price - float(first["stop_price"])) <= 1e-9
            and state.high_water is not None
            and abs(state.high_water - float(first["high_water"])) <= 1e-9
            and state.atr is not None
            and abs(state.atr - float(first["atr"])) <= 1e-9
        )
        report["alignment"] = {
            "entry_date": str(entry_date),
            "signal_date": str(signal_date),
            "engine": {
                "stop_price": first["stop_price"],
                "high_water": first["high_water"],
                "atr": first["atr"],
            },
            "pure_replay": {
                "triggered": SYMBOL in triggered,
                "stop_price": state.stop_price,
                "high_water": state.high_water,
                "atr": state.atr,
            },
            "match": match,
        }
        report["ok"] = gap_off < 0.01 and bool(match)
        if stops:
            report["on"]["first_stop_trade_date"] = str(stops[0].trade_date)
            report["on"]["executed_at_next_open"] = (
                stops[0].trade_date > signal_date
            )

    REPORT_PATH.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    print(f"关闭: 年化 {off.metrics['annual_return']:.2%} | 基准 {bench:.2%} "
          f"| 偏差 {gap_off:.3%} (验收 <1%) | 止损 {len(off.stop_events)}")
    print(f"开启: 年化 {on.metrics['annual_return']:.2%} | 止损 {len(on.stop_events)} 次 "
          f"| 卖出 {len(stops)} 笔")
    if on.stop_events:
        first = on.stop_events[0]
        print(f"  首个触发: {first['signal_date']} stop={first['stop_price']:.3f} "
              f"high={first['high_water']:.3f} atr={first['atr']:.4f}")
        print(f"  独立回放对齐: {report['alignment']['match']}")
    print(f"结果: {'OK' if report['ok'] else 'FAILED'}")
    print(f"报告: {REPORT_PATH}")
    if not report["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
