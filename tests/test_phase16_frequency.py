"""P1.6-M3 频率日期与 buffer 辅助测试。"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

import run_phase16_frequency as frequency  # noqa: E402


def test_weekly_last_trading_day():
    days = [
        date(2024, 1, 1), date(2024, 1, 2), date(2024, 1, 3),
        date(2024, 1, 4), date(2024, 1, 5),
        date(2024, 1, 8), date(2024, 1, 9), date(2024, 1, 10),
        date(2024, 1, 11), date(2024, 1, 12),
    ]
    assert frequency._weekly_last(days, date(2024, 1, 1)) == [
        date(2024, 1, 5), date(2024, 1, 12),
    ]


def test_weekly_last_respects_start():
    days = [
        date(2024, 1, 1), date(2024, 1, 2), date(2024, 1, 3),
        date(2024, 1, 4), date(2024, 1, 5),
        date(2024, 1, 8), date(2024, 1, 9),
    ]
    assert frequency._weekly_last(days, date(2024, 1, 8)) == [
        date(2024, 1, 9),
    ]
