"""P1.6-M5 成本/break-even 辅助测试。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

import run_phase16_cost as cost  # noqa: E402


def test_zero_and_double_cost_settings():
    settings = {
        "trading_cost": {
            "scenario": "legacy_stress",
            "commission_rate": 0.00075,
            "min_commission_per_trade": 1.0,
            "slippage_base": 0.0015,
            "impact_coefficient": 0.005,
            "stamp_duty": 0.0,
        },
    }
    zero = cost.cost_settings_at_k(settings, 0.0)
    double = cost.cost_settings_at_k(settings, 2.0)
    assert zero["trading_cost"]["scenario"] == "zero_friction"
    assert zero["trading_cost"]["commission_rate"] == 0.0
    assert zero["trading_cost"]["slippage_base"] == 0.0
    assert double["trading_cost"]["commission_rate"] == 0.0015
    assert double["trading_cost"]["slippage_base"] == 0.003
    assert settings["trading_cost"]["commission_rate"] == 0.00075


def test_break_even_simple_root():
    result = cost.find_break_even(lambda k: 1.0 - k)
    assert result["status"] == "solved"
    assert result["roots"][0] == pytest.approx(1.0, abs=1e-3)


def test_break_even_no_solution_at_zero():
    result = cost.find_break_even(lambda k: -1.0)
    assert result["status"] == "no_solution"


def test_break_even_above_k_max():
    result = cost.find_break_even(lambda k: 1.0)
    assert result["status"] == "above_k_max"


def test_break_even_multiple_roots():
    result = cost.find_break_even(lambda k: 0.1 * (k - 2.0) * (k - 8.0))
    assert result["status"] == "solved"
    assert len(result["roots"]) == 2
    assert result["roots"][0] == pytest.approx(2.0, abs=1e-3)
    assert result["roots"][1] == pytest.approx(8.0, abs=1e-3)
