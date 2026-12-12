"""状态化 ATR 回测接线测试 (P1-M1-04; 独立手工期望值)."""

from datetime import date, timedelta

import polars as pl
import pytest

from backtest.custom_loop import CustomLoopBacktest, run_custom_backtest
from strategies.risk_manager import RiskManager
from strategies.strategy_states import PositionState, update_position_states

SYMBOL = "510300"
DATES = [date(2024, 1, 1) + timedelta(days=i) for i in range(15)]
# 缓慢上行 → 回落, 使 ATR 保持低位并在 D7 (8.8) 触发 (高水位 10.3, stop≈8.97)
CLOSES = [
    10.0, 10.0, 10.1, 10.2, 10.3, 9.8, 9.3, 8.8, 8.3,
    8.5, 8.6, 8.7, 8.8, 8.9, 9.0,
]


def _ohlcv() -> pl.DataFrame:
    return pl.DataFrame({
        "symbol": [SYMBOL] * len(DATES),
        "date": DATES,
        "open": CLOSES,
        "high": [close + 0.2 for close in CLOSES],
        "low": [close - 0.2 for close in CLOSES],
        "close": CLOSES,
        "amount": [1e9] * len(DATES),
    })


def _targets() -> pl.DataFrame:
    # D0 建仓; D7 起每日目标 100% (用于验证止损当日禁回补 + 冷却)
    signal_dates = [DATES[0], *DATES[7:]]
    return pl.DataFrame({
        "date": signal_dates,
        "symbol": [SYMBOL] * len(signal_dates),
        "weight": [1.0] * len(signal_dates),
    })


def _engine(stateful_atr: bool = True, buffer_band: float = 0.0) -> CustomLoopBacktest:
    return CustomLoopBacktest(
        initial_cash=100_000.0,
        settlement={SYMBOL: "T+1"},
        stateful_atr=stateful_atr,
        risk_manager=RiskManager(atr_period=2, atr_multiplier=2.0),
        cooldown_days=5,
        buffer_band=buffer_band,
    )


class TestStatefulStopExecution:
    def test_stop_triggers_at_next_open(self):
        result = _engine().run(_ohlcv(), _targets())
        sells = [
            t for t in result.trades
            if t.side == "SELL" and t.note == "状态化ATR止损"
        ]
        assert len(sells) == 1

        sell = sells[0]
        assert sell.trade_date == DATES[7]          # T 日收盘触发, T+1 开盘卖出
        assert sell.note == "状态化ATR止损"
        # 卖出价 = T+1 开盘 × (1 − 滑点下限 0.15%)
        assert sell.price == pytest.approx(CLOSES[7] * (1.0 - 0.0015))

        stop = result.stop_events[0]
        assert stop["signal_date"] == DATES[6].isoformat()
        assert stop["stop_price"] == pytest.approx(9.5, abs=0.02)
        assert stop["high_water"] == pytest.approx(10.3)

    def test_no_same_day_rebuy_and_cooldown(self):
        result = _engine().run(_ohlcv(), _targets())
        buys = [t for t in result.trades if t.side == "BUY"]
        assert buys[0].trade_date == DATES[1]

        # 止损卖出当日 (D7) 不得回补
        assert not [
            t for t in buys if t.trade_date == DATES[7]
        ]
        # 冷却至 D6 + 5 自然日 = D11; 首次回补在 D12
        after = [t for t in buys if t.trade_date > DATES[7]]
        assert after[0].trade_date == DATES[12]

    def test_trigger_matches_pure_state_function(self):
        result = _engine().run(_ohlcv(), _targets())
        rm = RiskManager(atr_period=2, atr_multiplier=2.0)
        states = {SYMBOL: PositionState(
            symbol=SYMBOL, has_position=True, entry_date=DATES[1],
        )}
        ohlcv = _ohlcv()
        triggered: list[str] = []
        for day in DATES[1:7]:
            states, triggered, _ = update_position_states(
                states, rm,
                ohlcv.filter(pl.col("date") <= day),
                held_symbols={SYMBOL}, entry_dates={SYMBOL: DATES[1]},
                as_of=day, cooldown_days=5,
            )
        assert SYMBOL in triggered
        state = states[SYMBOL]
        assert state.exit_date == DATES[6]
        stop = result.stop_events[0]
        assert state.stop_price == pytest.approx(stop["stop_price"])
        assert state.high_water == pytest.approx(stop["high_water"])
        assert state.atr == pytest.approx(stop["atr"])

    def test_disabled_keeps_buy_and_hold(self):
        result = _engine(stateful_atr=False).run(_ohlcv(), _targets())
        assert result.stateful_atr is False
        assert result.stop_events == []
        assert not [t for t in result.trades if t.note == "状态化ATR止损"]
        final_nav = result.nav["total_nav"][-1]
        assert final_nav > 0

    def test_buffer_does_not_suppress_stop(self):
        result = _engine(buffer_band=0.10).run(_ohlcv(), _targets())
        sells = [
            t for t in result.trades
            if t.side == "SELL" and t.note == "状态化ATR止损"
        ]
        assert len(sells) == 1
        assert sells[0].trade_date == DATES[7]


class TestSettingsWiring:
    def test_run_custom_backtest_reads_risk_settings(self):
        settings = {
            "trading_cost": {},
            "risk_management": {"atr_period": 2, "atr_multiplier": 2.0},
        }
        result = run_custom_backtest(
            _ohlcv(), _targets(),
            settlement={SYMBOL: "T+1"}, initial_cash=100_000.0,
            settings=settings, stateful_atr=True,
        )
        assert result.stateful_atr is True
        assert len(result.stop_events) == 1
        assert result.stop_events[0]["signal_date"] == DATES[6].isoformat()
