"""P1.6-M4 滚动折边界/信号起点测试。"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

import run_phase16_rolling as rolling  # noqa: E402


def test_folds_are_three_years_train_one_year_test():
    folds = rolling.folds()
    assert [fold["name"] for fold in folds] == ["2022", "2023", "2024"]
    for fold in folds:
        assert fold["train_start"] < fold["test_start"]
        assert fold["test_start"].year == int(fold["name"])
        assert fold["test_end"].year == int(fold["name"])


def test_signal_start_is_last_month_end_before_test():
    calendar = [
        date(2021, 11, 30), date(2021, 12, 31),
        date(2022, 1, 4), date(2022, 1, 31),
    ]
    start = rolling._signal_start(
        calendar, date(2019, 1, 2), date(2022, 1, 1),
    )
    assert start == date(2021, 12, 31)


def test_signal_start_excludes_partial_test_month():
    calendar = [
        date(2019, 12, 30), date(2019, 12, 31),
        date(2020, 1, 2), date(2020, 1, 23),
    ]
    start = rolling._signal_start(
        calendar, date(2019, 1, 2), date(2020, 1, 2),
    )
    assert start == date(2019, 12, 31)


def test_observed_is_not_a_clean_fold():
    observed = rolling.observed_fold()
    assert observed["name"] == "2025-2026_observed"
    assert observed["test_start"] == date(2025, 1, 1)
    assert observed["test_end"] == date(2026, 9, 29)
