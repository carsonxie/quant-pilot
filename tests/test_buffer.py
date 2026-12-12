"""P1.6-M3 buffer band 测试（不压制明确清零）。"""

from __future__ import annotations

from datetime import date, timedelta

import polars as pl

from backtest.custom_loop import run_custom_backtest


def _days() -> list[date]:
    return [date(2024, 1, 2) + timedelta(days=i) for i in range(4)]


def _ohlcv(days: list[date]) -> pl.DataFrame:
    return pl.DataFrame({
        "symbol": ["X"] * len(days),
        "date": days,
        "open": [10.0] * len(days),
        "high": [10.2] * len(days),
        "low": [9.8] * len(days),
        "close": [10.0] * len(days),
        "amount": [1e8] * len(days),
    })


def _run(days: list[date], targets: pl.DataFrame, buffer_band: float):
    return run_custom_backtest(
        _ohlcv(days), targets,
        settlement={"X": "T+1"},
        initial_cash=100_000.0,
        settings={"trading_cost": {
            "commission_rate": 0.0,
            "slippage_base": 0.0,
            "impact_coefficient": 0.0,
        }},
        buffer_band=buffer_band,
    )


def test_buffer_skips_small_rebalance():
    days = _days()
    targets = pl.DataFrame({
        "date": [days[0], days[1]],
        "symbol": ["X", "X"],
        "weight": [1.0, 0.95],
    })
    no_buffer = _run(days, targets, 0.0)
    buffered = _run(days, targets, 0.10)
    assert len(no_buffer.trades) == 2   # 买入 + 卖出 5%
    assert len(buffered.trades) == 1    # 5% 偏离 ≤ 10% → 不调


def test_buffer_never_keeps_explicit_zero():
    days = _days()
    targets = pl.DataFrame({
        "date": [days[0], days[1]],
        "symbol": ["X", "X"],
        "weight": [0.20, 0.0],
    })
    result = _run(days, targets, 0.10)
    sides = [trade.side for trade in result.trades]
    assert "SELL" in sides
    assert not result.nav.filter(
        pl.col("date") == days[3],
    )["position_value"][0]
