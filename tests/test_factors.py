"""F1/F2 因子函数测试 (P1-R2; 独立手工期望值)."""

import polars as pl
import pytest

from factor_engineering import technical
from factor_engineering.factors import low_vol_20, momentum_12_1


def _values(n: int = 300) -> pl.Series:
    return pl.Series(
        "tr_index",
        [100.0 + i * 0.1 + (i % 7) * 0.01 for i in range(n)],
        dtype=pl.Float64,
    )


class TestMomentum:
    def test_endpoint_formula(self):
        values = _values(300)
        out = momentum_12_1(values, lookback=252, skip=21)
        # t=252: end=values[231], start=values[0] (精确端点, 不拆两段收益)
        assert out[251] is None
        assert out[252] == pytest.approx(
            values[231] / values[0] - 1.0
        )

    def test_matches_technical_implementation(self):
        values = _values()
        expected = technical.calc_momentum_12_1(values, lookback=252, skip=21)
        actual = momentum_12_1(values, lookback=252, skip=21)
        assert actual.to_list() == expected.to_list()

    def test_short_history_all_null(self):
        out = momentum_12_1(_values(100), lookback=252, skip=21)
        assert out.null_count() == 100


class TestLowVol:
    def test_matches_technical_implementation(self):
        values = _values()
        expected = technical.calc_return_volatility(values, 20, min_periods=20)
        actual = low_vol_20(values, window=20)
        assert actual.to_list() == expected.to_list()

    def test_first_valid_index(self):
        out = low_vol_20(_values(40), window=20)
        assert out[19] is None
        assert out[20] is not None

    def test_short_history_all_null(self):
        out = low_vol_20(_values(10), window=20)
        assert out.null_count() == 10


class TestContract:
    def test_factor_markers(self):
        assert momentum_12_1.__factor_id__ == "F1"
        assert low_vol_20.__factor_id__ == "F2"

    def test_empty_input_raises(self):
        with pytest.raises(ValueError):
            momentum_12_1(pl.Series("tr_index", [], dtype=pl.Float64))
        with pytest.raises(ValueError):
            low_vol_20(pl.Series("tr_index", [], dtype=pl.Float64))
