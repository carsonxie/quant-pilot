"""M4 组合对照辅助函数测试 (独立手工期望值)."""

from datetime import date, timedelta

import polars as pl
import pytest

from backtest.portfolio_compare import (
    equalize_weights,
    make_experiment_id,
    month_ends,
    nav_metrics,
    top_n_equal_weights,
)


def _business_days(start: date, end: date) -> list[date]:
    days = []
    cursor = start
    while cursor <= end:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor += timedelta(days=1)
    return days


class TestMonthEnds:
    def test_last_trading_day_per_month(self):
        calendar = _business_days(date(2024, 1, 1), date(2024, 3, 31))
        assert month_ends(calendar, date(2024, 1, 1), date(2024, 3, 31)) == [
            date(2024, 1, 31), date(2024, 2, 29), date(2024, 3, 29),
        ]


class TestWeights:
    def test_top_n_equal(self):
        scores = {"A": 1.0, "B": 2.0, "C": 3.0, "D": 4.0, "E": 5.0, "F": 6.0}
        weights = top_n_equal_weights(scores, top_n=5)
        assert set(weights) == {"B", "C", "D", "E", "F"}
        assert all(value == pytest.approx(0.2) for value in weights.values())

    def test_fewer_than_n(self):
        weights = top_n_equal_weights({"A": 1.0, "B": 2.0, "C": 3.0}, top_n=5)
        assert weights == pytest.approx({"A": 1 / 3, "B": 1 / 3, "C": 1 / 3})

    def test_equalize_keeps_total(self):
        weights = equalize_weights({"A": 0.4, "B": 0.2})
        assert weights == pytest.approx({"A": 0.3, "B": 0.3})


class TestNavMetrics:
    def test_hand_values(self):
        nav = pl.DataFrame({
            "date": [date(2024, 1, 1), date(2024, 1, 2),
                     date(2024, 1, 3), date(2024, 1, 4)],
            "nav": [100.0, 110.0, 105.0, 120.0],
        })
        metrics = nav_metrics(
            nav, "nav", fees=3.0, traded_amount=50.0, trades_count=2,
        )
        assert metrics["final_nav"] == pytest.approx(120.0)
        assert metrics["max_drawdown"] == pytest.approx(105.0 / 110.0 - 1.0)
        assert metrics["turnover"] == pytest.approx(50.0 / 108.75)
        assert metrics["fees"] == pytest.approx(3.0)
        assert metrics["trades"] == 2
        assert metrics["annual_return"] is not None
        assert metrics["annual_vol"] is not None


class TestExperimentId:
    def test_deterministic_and_sensitive(self):
        first = make_experiment_id("A", date(2019, 1, 2), date(2024, 12, 31), "abcdef01")
        same = make_experiment_id("A", date(2019, 1, 2), date(2024, 12, 31), "abcdef01")
        other = make_experiment_id("A", date(2019, 1, 2), date(2024, 12, 31), "ffffffff")
        assert first == same
        assert first != other
        assert first.startswith("P1M4-A-20190102-20241231-Cabcdef01")
