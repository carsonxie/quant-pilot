"""P1.6-M6 独立复核新增函数测试（手工期望值）。"""

from __future__ import annotations

import numpy as np
import pytest

from backtest.independent_verify import (
    annual_return_np,
    annual_vol_np,
    calmar_np,
    ma_trend_200,
    max_drawdown_np,
    sharpe_np,
    short_reversal_5,
    vol_adjusted_momentum_60,
)


def test_f3_independent_formula():
    returns = 0.001 + 0.0001 * np.sin(np.arange(100))
    values = 100.0 * np.cumprod(1.0 + returns)
    result = vol_adjusted_momentum_60(values)
    ret = values[-1] / values[-61] - 1.0
    logret = np.log(values[1:] / values[:-1])
    vol = np.std(logret[-20:], ddof=1)
    assert result[-1] == pytest.approx(ret / vol, rel=1e-9)


def test_f4_independent_ma():
    values = np.array([100.0] * 200 + [110.0])
    result = ma_trend_200(values)
    ma = (199 * 100.0 + 110.0) / 200.0
    assert result[-1] == pytest.approx(110.0 / ma - 1.0)
    assert np.isnan(result[:199]).all()


def test_f5_independent_reversal():
    result = short_reversal_5(np.array([100.0, 110.0, 121.0]), lookback=2)
    assert result[2] == pytest.approx(-(121.0 / 100.0 - 1.0))


def test_independent_metrics():
    nav = np.array([100.0, 110.0, 105.0, 120.0])
    assert annual_return_np(nav) is not None
    assert annual_vol_np(nav) is not None
    assert sharpe_np(nav) is not None
    assert max_drawdown_np(nav) == pytest.approx(105.0 / 110.0 - 1.0)
    assert calmar_np(nav) == pytest.approx(
        annual_return_np(nav) / abs(max_drawdown_np(nav))
    )
