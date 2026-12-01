"""P1-M6 独立验证辅助函数测试（手工期望值 / 逐点语义）。"""

from __future__ import annotations

from datetime import date, datetime

import numpy as np
import pytest

from backtest.independent_verify import (
    compare_series,
    compare_targets,
    low_vol_20,
    momentum_12_1,
    replay_baseline_nav,
    replay_custom_nav,
    spearman_ic,
    summarize_ic,
)


class TestFactors:
    def test_momentum_exact_endpoints(self):
        values = np.array([100.0, 110.0, 121.0, 133.1])
        result = momentum_12_1(values, lookback=2, skip=1)
        assert np.isnan(result[:2]).all()
        assert result[2] == pytest.approx(110.0 / 100.0 - 1.0)
        assert result[3] == pytest.approx(121.0 / 110.0 - 1.0)

    def test_momentum_short_history_all_nan(self):
        result = momentum_12_1(np.array([100.0, 101.0]), lookback=2, skip=1)
        assert np.isnan(result).all()

    def test_low_vol_rolling_ddof1(self):
        values = np.array([100.0, 110.0, 99.0, 108.9])
        result = low_vol_20(values, window=2, min_periods=2)
        logret = np.log(values[1:] / values[:-1])
        assert np.isnan(result[0])
        # window=2 时第 2 个点起有 2 个对数收益
        assert np.isnan(result[1])
        assert result[2] == pytest.approx(np.std(logret[0:2], ddof=1))
        assert result[3] == pytest.approx(np.std(logret[1:3], ddof=1))


class TestSpearman:
    def test_perfect_positive_and_negative(self):
        x = np.array([1.0, 2.0, 3.0, 4.0])
        assert spearman_ic(x, x) == pytest.approx(1.0)
        assert spearman_ic(x, -x) == pytest.approx(-1.0)

    def test_ties_average_rank(self):
        x = np.array([1.0, 2.0, 2.0, 3.0])
        y = np.array([1.0, 2.0, 3.0, 4.0])
        # 手工: x 平均秩 [1, 2.5, 2.5, 4], y [1,2,3,4]
        assert spearman_ic(x, y) == pytest.approx(
            float(np.corrcoef([1, 2.5, 2.5, 4], [1, 2, 3, 4])[0, 1])
        )

    def test_missing_and_zero_variance(self):
        assert spearman_ic(np.array([1.0, np.nan]), np.array([1.0, 2.0])) is None
        assert spearman_ic(np.array([1.0, 1.0, 1.0]), np.array([1.0, 2.0, 3.0])) is None


class TestReplay:
    def test_custom_nav_hand_values(self):
        d1, d2 = date(2024, 1, 2), date(2024, 1, 3)
        trades = [{
            "trade_date": d1, "symbol": "X", "side": "BUY", "shares": 10,
            "price": 10.0, "amount": 100.0, "commission": 1.0,
            "slippage_cost": 0.5,
        }, {
            "trade_date": d2, "symbol": "X", "side": "SELL", "shares": 10,
            "price": 12.0, "amount": 120.0, "commission": 0.0,
            "slippage_cost": 0.0,
        }]
        closes = {"X": {d1: 11.0, d2: 12.0}}
        result = replay_custom_nav(trades, closes, [d1, d2], initial_cash=1000.0)
        assert result["nav"][0] == pytest.approx(1000.0 - 101.0 + 110.0)
        assert result["nav"][1] == pytest.approx(1000.0 - 101.0 + 120.0)
        assert result["commission"] == pytest.approx(1.0)
        assert result["slippage"] == pytest.approx(0.5)

    def test_baseline_nav_hand_values(self):
        d1, d2 = date(2024, 1, 2), date(2024, 1, 3)
        events = [
            {"event_time": datetime(2024, 1, 2, 15), "event_type": "initial",
             "amount": 1000.0, "fee": None},
            {"event_time": datetime(2024, 1, 2, 15), "event_type": "trade",
             "symbol": "X", "side": "BUY", "shares": 10, "price": 10.0,
             "amount": None, "fee": 1.0},
        ]
        closes = {"X": {d1: 11.0, d2: 12.0}}
        result = replay_baseline_nav(events, closes, [d1, d2], initial_cash=0.0)
        assert result["nav"][0] == pytest.approx(1000.0 - 101.0 + 110.0)
        assert result["nav"][1] == pytest.approx(1000.0 - 101.0 + 120.0)
        assert result["fees"] == pytest.approx(1.0)


class TestCompare:
    def test_series_null_and_tolerance(self):
        result = compare_series(
            np.array([1.0, np.nan, 3.0]),
            np.array([1.0, 2.0, 3.0001]),
            atol=1e-3,
        )
        assert result["null_mismatch"] == 1
        assert result["mismatch"] == 0
        assert result["passed"] is False

    def test_targets_key_mismatch(self):
        d = date(2024, 1, 2)
        result = compare_targets(
            {(d, "A"): 0.5, (d, "B"): 0.5},
            {(d, "A"): 0.5},
        )
        assert result["key_mismatch"] == 1
        assert result["passed"] is False

    def test_summarize_ic(self):
        summary = summarize_ic([0.1, 0.1, 0.1])
        assert summary["n"] == 3
        assert summary["ic_mean"] == pytest.approx(0.1)
        assert summary["ic_std"] == pytest.approx(0.0)
        assert summary["icir"] is None
