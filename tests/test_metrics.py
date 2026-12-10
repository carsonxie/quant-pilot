"""P1.6-M1 指标与日权重导出测试（手工期望值）。"""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import polars as pl
import pytest

from backtest.custom_loop import Trade, run_custom_backtest
from backtest.metrics import (
    annual_return,
    annual_volatility,
    calmar_ratio,
    contribution_summary,
    cost_drag,
    daily_contributions,
    drawdown_stats,
    holding_period_days,
    max_drawdown,
    performance_summary,
    sharpe_ratio,
    turnover_ratio,
    yearly_returns,
)


def _nav_frame(values: list[float], start: date = date(2024, 1, 2)) -> pl.DataFrame:
    days = [start + timedelta(days=i) for i in range(len(values))]
    return pl.DataFrame({"date": days, "total_nav": values})


class TestMetrics:
    def test_annual_return_one_year(self):
        values = [100.0 * (1.1 ** (i / 252)) for i in range(253)]
        assert annual_return(values) == pytest.approx(0.10, rel=1e-9)

    def test_volatility_zero_for_constant_return(self):
        values = [100.0 * (1.001 ** i) for i in range(50)]
        assert annual_volatility(values) == pytest.approx(0.0, abs=1e-12)

    def test_sharpe_hand_value(self):
        nav = [100.0]
        for ret in (0.01, 0.02, -0.01):
            nav.append(nav[-1] * (1 + ret))
        returns = np.array([0.01, 0.02, -0.01])
        expected = returns.mean() / returns.std(ddof=1) * np.sqrt(252)
        assert sharpe_ratio(nav) == pytest.approx(expected)

    def test_max_drawdown_negative(self):
        assert max_drawdown([100.0, 120.0, 90.0, 110.0]) == pytest.approx(-0.25)

    def test_drawdown_stats(self):
        days = [date(2024, 1, 2) + timedelta(days=i) for i in range(4)]
        nav = pl.DataFrame({"date": days, "total_nav": [100.0, 120.0, 90.0, 110.0]})
        stats = drawdown_stats(nav)
        assert stats["max_drawdown"] == pytest.approx(-0.25)
        assert stats["peak_date"] == days[1]
        assert stats["trough_date"] == days[2]
        assert stats["recovery_date"] is None
        assert stats["max_drawdown_days"] == 1
        assert stats["recovery_days"] is None
        assert stats["longest_drawdown_days"] == 2

    def test_calmar(self):
        nav = [100.0 * (1.1 ** (i / 252)) for i in range(253)]
        nav[100] = nav[99] * 0.8
        expected_mdd = max_drawdown(nav)
        assert calmar_ratio(nav) == pytest.approx(annual_return(nav) / abs(expected_mdd))

    def test_turnover(self):
        assert turnover_ratio(50.0, 100.0) == pytest.approx(0.5)
        assert turnover_ratio(50.0, 100.0, double_sided=False) == pytest.approx(0.25)

    def test_holding_period_lot_weighted(self):
        days = [date(2024, 1, 2) + timedelta(days=i) for i in range(4)]
        trades = [
            Trade(days[0], "X", "BUY", 100, 10.0, 1000.0, 0.0, 0.0, days[1]),
            Trade(days[2], "X", "SELL", 50, 10.0, 500.0, 0.0, 0.0, days[2]),
            Trade(days[3], "X", "SELL", 50, 10.0, 500.0, 0.0, 0.0, days[3]),
        ]
        assert holding_period_days(trades, days) == pytest.approx(2.5)

    def test_yearly_returns(self):
        nav = pl.DataFrame({
            "date": [date(2023, 12, 28), date(2023, 12, 29),
                     date(2024, 12, 30), date(2024, 12, 31)],
            "total_nav": [100.0, 105.0, 110.0, 121.0],
        })
        yearly = yearly_returns(nav)
        assert yearly[2023] == pytest.approx(0.05)
        assert yearly[2024] == pytest.approx(0.10)

    def test_daily_contributions(self):
        weights = pl.DataFrame({
            "date": [date(2024, 1, 2), date(2024, 1, 3)],
            "symbol": ["A", "A"],
            "weight": [0.5, 0.5],
        })
        returns = pl.DataFrame({
            "date": [date(2024, 1, 3)],
            "symbol": ["A"],
            "return": [0.10],
        })
        daily = daily_contributions(weights, returns)
        assert daily.height == 1
        assert daily["contribution"][0] == pytest.approx(0.05)

    def test_contribution_summary(self):
        weights = pl.DataFrame({
            "date": [date(2024, 1, 2), date(2024, 1, 3),
                     date(2024, 1, 2), date(2024, 1, 3)],
            "symbol": ["A", "A", "B", "B"],
            "weight": [0.5, 0.5, 0.5, 0.5],
        })
        returns = pl.DataFrame({
            "date": [date(2024, 1, 3), date(2024, 1, 3)],
            "symbol": ["A", "B"],
            "return": [0.10, -0.10],
        })
        summary = contribution_summary(weights, returns)
        assert summary["total"] == pytest.approx(0.0)
        assert summary["by_symbol"]["A"] == pytest.approx(0.05)
        assert summary["by_symbol"]["B"] == pytest.approx(-0.05)

    def test_cost_drag(self):
        result = cost_drag([100.0, 110.0], [100.0, 105.0])
        assert result["final_drag"] == pytest.approx(110.0 / 105.0 - 1.0)

    def test_performance_summary(self):
        nav = _nav_frame([100.0, 110.0, 105.0, 120.0])
        summary = performance_summary(nav)
        assert summary["status"] == "ok"
        assert summary["max_drawdown"] == pytest.approx(105.0 / 110.0 - 1.0)
        assert summary["final_nav"] == pytest.approx(120.0)

    def test_cross_check_with_nav_metrics(self):
        from backtest.portfolio_compare import nav_metrics

        nav = _nav_frame([100.0, 110.0, 105.0, 120.0, 118.0])
        summary = performance_summary(nav)
        legacy = nav_metrics(
            nav, "total_nav", fees=0.0, traded_amount=0.0, trades_count=0,
        )
        assert summary["annual_return"] == pytest.approx(legacy["annual_return"])
        assert summary["annual_vol"] == pytest.approx(legacy["annual_vol"])
        assert summary["max_drawdown"] == pytest.approx(legacy["max_drawdown"])


class TestWeightsExport:
    def test_custom_loop_weights(self):
        days = [date(2024, 1, 2) + timedelta(days=i) for i in range(4)]
        ohlcv = pl.DataFrame({
            "symbol": ["X"] * 4,
            "date": days,
            "open": [10.0] * 4,
            "close": [10.0] * 4,
            "amount": [1e8] * 4,
        })
        targets = pl.DataFrame({
            "date": [days[0]],
            "symbol": ["X"],
            "weight": [1.0],
        })
        result = run_custom_backtest(
            ohlcv, targets,
            settlement={"X": "T+1"},
            initial_cash=100_000.0,
            settings={"trading_cost": {
                "commission_rate": 0.0,
                "slippage_base": 0.0,
                "impact_coefficient": 0.0,
            }},
            export_weights=True,
        )
        assert set(result.weights.columns) == {
            "date", "symbol", "shares", "price", "value", "weight",
        }
        assert result.weights.height >= 2
        assert result.weights["weight"].to_list() == pytest.approx([1.0] * result.weights.height)
        # 关闭时保持空表
        result_off = run_custom_backtest(
            ohlcv, targets,
            settlement={"X": "T+1"},
            initial_cash=100_000.0,
            settings={"trading_cost": {
                "commission_rate": 0.0,
                "slippage_base": 0.0,
                "impact_coefficient": 0.0,
            }},
        )
        assert result_off.weights.is_empty()
