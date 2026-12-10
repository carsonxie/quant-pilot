"""P1.6-M2 新因子 F3–F5 手工期望值测试。"""

from __future__ import annotations

import numpy as np
import polars as pl
import pytest

from factor_engineering.factors import (
    ma_trend_200,
    short_reversal_5,
    vol_adjusted_momentum_60,
)


class TestF3:
    def test_formula_matches_manual(self):
        returns = 0.001 + 0.0001 * np.sin(np.arange(100))
        values = 100.0 * np.cumprod(1.0 + returns)
        result = vol_adjusted_momentum_60(
            pl.Series(values), lookback=60, vol_window=20,
        ).to_numpy()
        ret = values[-1] / values[-61] - 1.0
        logret = np.log(values[1:] / values[:-1])
        vol = float(np.std(logret[-20:], ddof=1))
        assert result[-1] == pytest.approx(ret / vol, rel=1e-9)

    def test_zero_vol_is_null(self):
        values = pl.Series([100.0] * 100)
        result = vol_adjusted_momentum_60(values, lookback=60, vol_window=20)
        assert result.null_count() == result.len()


class TestF4:
    def test_ma200_deviation(self):
        values = [100.0] * 200 + [110.0]
        result = ma_trend_200(pl.Series(values), window=200).to_numpy()
        ma = (199 * 100.0 + 110.0) / 200.0
        assert result[-1] == pytest.approx(110.0 / ma - 1.0)
        assert np.isnan(result[:199]).all()


class TestF5:
    def test_short_reversal_is_negative_return(self):
        values = pl.Series([100.0, 110.0, 121.0])
        result = short_reversal_5(values, lookback=2).to_numpy()
        assert np.isnan(result[:2]).all()
        assert result[2] == pytest.approx(-(121.0 / 100.0 - 1.0))


class TestRegistration:
    def test_factor_ids(self):
        assert vol_adjusted_momentum_60.__factor_id__ == "F3"
        assert ma_trend_200.__factor_id__ == "F4"
        assert short_reversal_5.__factor_id__ == "F5"
