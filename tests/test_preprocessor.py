"""截面百分位 rank 预处理测试 (P1-R2; 独立手工期望值)."""

from datetime import date

import polars as pl
import pytest

from factor_engineering.preprocessor import cross_sectional_rank

D1 = date(2024, 1, 31)
D2 = date(2024, 2, 29)


def _panel(values: list[float | None], day: date = D1) -> pl.DataFrame:
    return pl.DataFrame({
        "date": [day] * len(values),
        "symbol": [f"S{i:02d}" for i in range(len(values))],
        "factor": values,
    })


class TestRanks:
    def test_ascending_percentile(self):
        out = cross_sectional_rank(_panel([1.0, 2.0, 3.0]))
        assert out["factor_rank"].to_list() == [0.0, 0.5, 1.0]

    def test_ties_use_average_rank(self):
        out = cross_sectional_rank(_panel([1.0, 1.0, 2.0]))
        assert out["factor_rank"].to_list() == [0.25, 0.25, 1.0]

    def test_missing_excluded_not_filled(self):
        out = cross_sectional_rank(_panel([1.0, None, 3.0]))
        assert out["factor_rank"].to_list() == [0.0, None, 1.0]

    def test_single_symbol_is_not_evaluable(self):
        out = cross_sectional_rank(_panel([1.0]))
        assert out["factor_rank"].to_list() == [None]

    def test_all_missing(self):
        out = cross_sectional_rank(_panel([None, None]))
        assert out["factor_rank"].to_list() == [None, None]

    def test_reverse_direction(self):
        out = cross_sectional_rank(
            _panel([1.0, 2.0, 3.0]), direction="反向",
        )
        assert out["factor_rank"].to_list() == [1.0, 0.5, 0.0]

    def test_multi_date_is_independent(self):
        panel = pl.concat([_panel([1.0, 2.0], D1), _panel([10.0, 20.0], D2)])
        out = cross_sectional_rank(panel)
        assert out["factor_rank"].to_list() == [0.0, 1.0, 0.0, 1.0]


class TestValidation:
    def test_duplicate_keys_raise(self):
        panel = pl.concat([_panel([1.0]), _panel([2.0])])
        with pytest.raises(ValueError, match="唯一"):
            cross_sectional_rank(panel)

    def test_unknown_direction_raises(self):
        with pytest.raises(ValueError, match="方向"):
            cross_sectional_rank(_panel([1.0, 2.0]), direction="做多")

    def test_min_symbols_below_two_raises(self):
        with pytest.raises(ValueError, match="min_symbols"):
            cross_sectional_rank(_panel([1.0, 2.0]), min_symbols=1)

    def test_missing_column_raises(self):
        panel = pl.DataFrame({"date": [D1], "factor": [1.0]})
        with pytest.raises(ValueError, match="缺少列"):
            cross_sectional_rank(panel)
