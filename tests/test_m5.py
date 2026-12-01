"""P1-M5 编排辅助函数测试（冻结记录 / 参数邻域 / 成本压力）。"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

import run_m5  # noqa: E402

from backtest.portfolio_compare import make_experiment_id  # noqa: E402


def _settings() -> dict:
    return yaml.safe_load(
        (PROJECT_ROOT / "config" / "settings.yaml").read_text(encoding="utf-8")
    )


class TestFreezePayload:
    def test_required_fields_and_deterministic_id(self):
        payload = run_m5.build_freeze_payload(
            _settings(),
            code_hashes={"src/a.py": "aaa"},
            config_hashes={"config/settings.yaml": "bbb"},
            data={
                "research_price_version": "rp:v1:test",
                "research_max_date": "2026-09-29",
                "symbols": 19,
            },
            git={"commit": "abc1234", "dirty": True},
            created_at="2026-11-25T12:00:00",
        )
        assert payload["milestone"] == "P1-M5"
        assert payload["git"] == {"commit": "abc1234", "dirty": True}
        assert payload["data"]["research_price_version"] == "rp:v1:test"
        assert payload["splits"]["test"] == ["2025-01-01", "2026-09-29"]
        assert payload["evaluation"]["horizon"] == 21
        assert payload["factor_params"]["F1"] == {"lookback": 252, "skip": 21}
        assert payload["factor_params"]["F2"] == {"window": 20, "min_periods": 20}
        assert "test" in payload["policy"] or "测试集" in payload["policy"]
        assert len(payload["freeze_id"]) == 16

        same = run_m5.build_freeze_payload(
            _settings(),
            code_hashes={"src/a.py": "aaa"},
            config_hashes={"config/settings.yaml": "bbb"},
            data={
                "research_price_version": "rp:v1:test",
                "research_max_date": "2026-09-29",
                "symbols": 19,
            },
            git={"commit": "abc1234", "dirty": True},
            created_at="2026-11-25T12:00:00",
        )
        assert payload["freeze_id"] == same["freeze_id"]


class TestNeighborhood:
    def test_pm20_grid(self):
        variants = run_m5.neighborhood_variants()
        f1 = [v for v in variants if v["factor"] == "F1"]
        f2 = [v for v in variants if v["factor"] == "F2"]
        assert {v["params"]["lookback"] for v in f1} >= {202, 252, 302}
        assert {v["params"]["skip"] for v in f1} >= {17, 21, 25}
        assert {v["params"]["window"] for v in f2} >= {16, 20, 24}
        assert {v["groups"] for v in variants} == {2, 3, 4}
        assert run_m5.TOPN_VARIANTS == (4, 5, 6)

    def test_test_split_bounds(self):
        assert run_m5.SPLITS["test"] == (date(2025, 1, 1), date(2026, 9, 29))


class TestCostStress:
    def test_doubles_costs_and_keeps_original(self):
        settings = _settings()
        original_commission = float(settings["trading_cost"]["commission_rate"])
        original_slippage = float(settings["trading_cost"]["slippage_base"])
        stressed = run_m5.stress_cost_settings(settings)

        assert stressed["trading_cost"]["scenario"] == "research_stress_2x"
        assert stressed["trading_cost"]["commission_rate"] == original_commission * 2
        assert stressed["trading_cost"]["slippage_base"] == original_slippage * 2
        assert stressed["trading_cost"]["impact_coefficient"] == (
            float(settings["trading_cost"]["impact_coefficient"]) * 2
        )
        assert settings["trading_cost"]["scenario"] == "legacy_stress"
        assert settings["trading_cost"]["commission_rate"] == original_commission


class TestExperimentId:
    def test_milestone_and_tag(self):
        experiment_id = make_experiment_id(
            "A", date(2025, 1, 2), date(2026, 9, 29), "abcdef01",
            milestone="P1M5", tag="-STRESS2X",
        )
        assert experiment_id == "P1M5-A-STRESS2X-20250102-20260929-Cabcdef01"
