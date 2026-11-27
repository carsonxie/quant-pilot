"""因子评估器测试 (P1-M3; 独立手工期望值)."""

from datetime import date, timedelta

import polars as pl
import pytest

from factor_engineering.evaluator import (
    assign_groups,
    build_factor_panel,
    evaluate_panel,
    icir,
    make_experiment_id,
    month_end_decisions,
    spearman_ic,
)


def _business_days(start: date, end: date) -> list[date]:
    days: list[date] = []
    cursor = start
    while cursor <= end:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor += timedelta(days=1)
    return days


class TestSpearman:
    def test_perfect_positive(self):
        value = spearman_ic(
            pl.Series([1.0, 2.0, 3.0]), pl.Series([0.1, 0.2, 0.3]),
        )
        assert value == pytest.approx(1.0)

    def test_perfect_negative(self):
        value = spearman_ic(
            pl.Series([1.0, 2.0, 3.0]), pl.Series([0.3, 0.2, 0.1]),
        )
        assert value == pytest.approx(-1.0)

    def test_ties_use_average_rank(self):
        # 因子秩 [1.5,1.5,3.5,3.5], 收益秩 [1,2,3,4] → 4/√20
        value = spearman_ic(
            pl.Series([1.0, 1.0, 2.0, 2.0]),
            pl.Series([0.1, 0.2, 0.3, 0.4]),
        )
        assert value == pytest.approx(4.0 / (20 ** 0.5))

    def test_zero_variance_is_not_evaluable(self):
        assert spearman_ic(
            pl.Series([1.0, 1.0, 1.0]), pl.Series([0.1, 0.2, 0.3]),
        ) is None

    def test_missing_values_are_dropped(self):
        value = spearman_ic(
            pl.Series([1.0, None, 3.0]), pl.Series([0.1, 0.2, 0.3]),
        )
        assert value == pytest.approx(1.0)

    def test_too_few_samples(self):
        assert spearman_ic(pl.Series([1.0]), pl.Series([0.1])) is None


class TestICIR:
    def test_hand_value(self):
        assert icir([0.1, 0.2, 0.3]) == pytest.approx(2.0)

    def test_insufficient_or_zero_std(self):
        assert icir([0.1]) is None
        assert icir([0.1, 0.1]) is None


class TestMonthEndDecisions:
    def test_last_trading_day_and_label_maturity(self):
        calendar = _business_days(date(2023, 12, 1), date(2024, 4, 30))
        decisions = month_end_decisions(
            calendar, date(2023, 12, 1), date(2024, 3, 31), horizon=2,
        )
        # 3/29 + 2 个交易日 = 4/2 > 3/31 → 剔除; 其余月末保留
        assert decisions == [
            date(2023, 12, 29), date(2024, 1, 31), date(2024, 2, 29),
        ]

    def test_no_decisions_when_label_crosses_end(self):
        calendar = _business_days(date(2024, 1, 2), date(2024, 1, 31))
        assert month_end_decisions(
            calendar, date(2024, 1, 2), date(2024, 1, 31), horizon=2,
        ) == []


class TestGroups:
    def test_three_groups_and_monotonic(self):
        scores = pl.Series([float(i) for i in range(9)])
        returns = pl.Series([i * 0.01 for i in range(9)])
        groups = assign_groups(scores, returns)
        assert groups is not None
        assert groups["counts"] == {"0": 3, "1": 3, "2": 3}
        assert groups["means"]["0"] == pytest.approx(0.01)
        assert groups["means"]["1"] == pytest.approx(0.04)
        assert groups["means"]["2"] == pytest.approx(0.07)
        assert groups["monotonic"] == "ascending"

    def test_too_few_symbols(self):
        assert assign_groups(
            pl.Series([float(i) for i in range(8)]),
            pl.Series([i * 0.01 for i in range(8)]),
        ) is None


class TestBuildPanel:
    def test_reverse_score_and_label_date(self):
        dates = [date(2024, 1, 1) + timedelta(days=i) for i in range(40)]
        prices = {
            symbol: pl.DataFrame({
                "date": dates,
                "tr_index": [100.0 + i * 0.1 for i in range(40)],
                "quality_flag": ["normal"] * 40,
            })
            for symbol in ("A", "B", "C")
        }
        panel = build_factor_panel(
            prices, lambda values, **_: values / 100.0, {},
            decision_dates=[dates[25]], calendar=dates,
            direction="反向", horizon=5,
        )
        assert panel.height == 3
        assert set(panel["label_date"].to_list()) == {dates[30]}
        assert all(value < 0 for value in panel["score"].to_list())
        expected = (100.0 + 30 * 0.1) / (100.0 + 25 * 0.1) - 1.0
        assert panel["forward_return"][0] == pytest.approx(expected)


class TestEvaluatePanel:
    def _panel(self, label_date: date = date(2024, 12, 31)) -> pl.DataFrame:
        rows = []
        for day in (date(2024, 1, 31), date(2024, 2, 29)):
            for i in range(9):
                rank = i / 8.0
                rows.append({
                    "date": day, "symbol": f"S{i}",
                    "score_rank": rank, "forward_return": rank * 0.1,
                    "label_date": label_date,
                })
        return pl.DataFrame(rows)

    def test_hand_ic_and_groups(self):
        result = evaluate_panel(
            self._panel(), factor_id="F1", factor_version="f1.0",
            direction="正向", split="dev",
            split_start=date(2024, 1, 1), split_end=date(2024, 12, 31),
            horizon=21, price_version="rp:v1:test", min_periods=2,
        )
        summary = result["summary"]
        assert summary["n_periods"] == 2
        assert summary["ic_mean"] == pytest.approx(1.0)
        assert summary["icir"] is None          # 两期 IC 相同 → std=0
        assert summary["status"] == "ok"
        assert summary["overall_monotonic"] == "ascending"
        assert summary["max_label_end"] == "2024-12-31"

    def test_label_crossing_split_end_rejected(self):
        panel = self._panel(label_date=date(2025, 1, 2))
        with pytest.raises(ValueError, match="越过"):
            evaluate_panel(
                panel, factor_id="F1", factor_version="f1.0",
                direction="正向", split="val",
                split_start=date(2024, 1, 1), split_end=date(2024, 12, 31),
                horizon=21, price_version="rp:v1:test",
            )


class TestExperimentId:
    def test_deterministic_and_sensitive(self):
        first = make_experiment_id(
            "F1", "f1.0", "dev", 21, "rp:v1:84b73c560c57", "abcdef0123",
        )
        same = make_experiment_id(
            "F1", "f1.0", "dev", 21, "rp:v1:84b73c560c57", "abcdef0123",
        )
        other = make_experiment_id(
            "F1", "f1.0", "dev", 21, "rp:v1:84b73c560c57", "ffffffff",
        )
        assert first == same
        assert first != other
        assert first.startswith("P1M3-F1-f1.0-DEV-H21-RP84b73c56-Cabcdef01")
