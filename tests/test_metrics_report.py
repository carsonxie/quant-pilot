"""P1.6-M1 指标报告辅助测试（零摩擦/收益面板）。"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import polars as pl
import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

import run_metrics_report as report  # noqa: E402


def test_zero_cost_settings_does_not_mutate_original():
    settings = {
        "trading_cost": {
            "scenario": "legacy_stress",
            "commission_rate": 0.00075,
            "min_commission_per_trade": 1.0,
            "slippage_base": 0.0015,
            "impact_coefficient": 0.005,
            "slippage_lookback_days": 20,
            "stamp_duty": 0.0,
        },
    }
    zero = report.zero_cost_settings(settings)
    assert zero["trading_cost"]["scenario"] == "zero_friction"
    assert zero["trading_cost"]["commission_rate"] == 0.0
    assert zero["trading_cost"]["slippage_base"] == 0.0
    assert zero["trading_cost"]["impact_coefficient"] == 0.0
    assert settings["trading_cost"]["commission_rate"] == 0.00075


def test_returns_panel_by_symbol():
    ohlcv = pl.DataFrame({
        "symbol": ["A", "A", "B", "B"],
        "date": [date(2024, 1, 2), date(2024, 1, 3),
                 date(2024, 1, 2), date(2024, 1, 3)],
        "close": [100.0, 110.0, 50.0, 45.0],
    })
    returns = report._returns(ohlcv).sort(["symbol", "date"])
    assert returns.height == 2
    assert returns.filter(pl.col("symbol") == "A")["return"][0] == pytest.approx(0.10)
    assert returns.filter(pl.col("symbol") == "B")["return"][0] == pytest.approx(-0.10)
