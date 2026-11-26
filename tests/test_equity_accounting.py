"""权益事件入账测试 (P1-M1-03; 独立手工期望值)."""

import json
from datetime import date, datetime, time

import polars as pl
import pytest

from data_pipeline.accounting import (
    AccountError,
    AccountEvent,
    AccountService,
    events_from_dataframe,
    make_event_id,
)
from data_pipeline.duckdb_manager import DuckDBManager
from data_pipeline.equity_accounting import apply_equity_events, plan_equity_events

ACCOUNT = "SIM-M13"


def _db(tmp_path) -> DuckDBManager:
    db = DuckDBManager(str(tmp_path / "equity_accounting.duckdb"))
    db.init_database()
    return db


def _deposit(account_id: str, amount: float = 100_000.0) -> AccountEvent:
    event_time = datetime(2021, 1, 4, 9, 0)
    return AccountEvent(
        event_id=make_event_id(account_id, "deposit", event_time),
        account_id=account_id, event_type="deposit", event_time=event_time,
        amount=amount, source="manual",
    )


def _buy(
    account_id: str, symbol: str, day: date, price: float, shares: float,
) -> AccountEvent:
    event_time = datetime.combine(day, time(9, 30))
    return AccountEvent(
        event_id=make_event_id(
            account_id, "trade", event_time, symbol=symbol, side="BUY",
            shares=shares, price=price,
        ),
        account_id=account_id, event_type="trade", event_time=event_time,
        symbol=symbol, side="BUY", shares=shares, price=price, fee=0.0,
        source="manual",
    )


def _seed_account(
    db: DuckDBManager, buys: list[AccountEvent], *, mode: str = "paper",
) -> AccountService:
    service = AccountService(db)
    service.ensure_account(ACCOUNT, name="权益入账测试", mode=mode)
    service.import_events([_deposit(ACCOUNT), *buys])
    return service


def _equity_event(
    db: DuckDBManager, symbol: str, event_date: date, event_type: str,
    ratio: float, *, method: str | None = None, verified: bool = True,
) -> None:
    db.upsert_equity_events(pl.DataFrame([{
        "symbol": symbol, "event_date": event_date, "event_type": event_type,
        "ratio": ratio, "ratio_semantics": "price_factor",
        "source": "test", "inferred": not verified, "verified": verified,
        "method": method or json.dumps({"official_ratio": ratio}),
        "note": "test",
    }]))


class TestSplitAndMerge:
    def test_split_scales_shares_and_keeps_cost(self, tmp_path):
        db = _db(tmp_path)
        _seed_account(db, [_buy(ACCOUNT, "512010", date(2021, 6, 24), 3.0, 1000)])
        _equity_event(db, "512010", date(2021, 6, 28), "split_official", 4.0)

        report = apply_equity_events(db, ACCOUNT, apply=True)
        state = AccountService(db).current_state(ACCOUNT)

        assert report["inserted"] == 1
        assert state.shares_of("512010") == pytest.approx(4000.0)
        assert sum(lot.cost_basis for lot in state.lots["512010"]) == pytest.approx(3000.0)
        assert state.cash == pytest.approx(97_000.0)

    def test_merge_keeps_fractional_shares(self, tmp_path):
        db = _db(tmp_path)
        _seed_account(db, [_buy(ACCOUNT, "512100", date(2022, 9, 1), 0.982, 1000)])
        _equity_event(db, "512100", date(2022, 9, 5), "merge_official", 0.36555)

        apply_equity_events(db, ACCOUNT, apply=True)
        state = AccountService(db).current_state(ACCOUNT)
        assert state.shares_of("512100") == pytest.approx(365.55)


class TestDividend:
    def test_accrual_and_payment(self, tmp_path):
        db = _db(tmp_path)
        _seed_account(db, [_buy(ACCOUNT, "512690", date(2021, 12, 30), 1.323, 1000)])
        _equity_event(
            db, "512690", date(2021, 12, 31), "dividend_official", 1.371,
            method=json.dumps({"cash_per_share": 0.35}),
        )

        report = apply_equity_events(db, ACCOUNT, apply=True)
        state = AccountService(db).current_state(ACCOUNT)

        assert report["inserted"] == 2
        assert state.shares_of("512690") == pytest.approx(1000.0)
        assert state.receivable == pytest.approx(0.0)
        assert state.cash == pytest.approx(100_000.0 - 1323.0 + 350.0)
        accrual = [e for e in report["events"] if e["event_type"] == "dividend_accrual"]
        assert accrual[0]["amount"] == pytest.approx(350.0)

    def test_event_day_buy_is_not_entitled(self, tmp_path):
        db = _db(tmp_path)
        _seed_account(db, [
            _buy(ACCOUNT, "512690", date(2021, 12, 30), 1.323, 1000),
            _buy(ACCOUNT, "512690", date(2021, 12, 31), 1.0, 1000),
        ])
        _equity_event(
            db, "512690", date(2021, 12, 31), "dividend_official", 1.371,
            method=json.dumps({"cash_per_share": 0.35}),
        )

        report = apply_equity_events(db, ACCOUNT, apply=True)
        accrual = [e for e in report["events"] if e["event_type"] == "dividend_accrual"]
        assert accrual[0]["amount"] == pytest.approx(350.0)  # 仅事件日前 1000 份


class TestGuardrails:
    def test_idempotent_rerun(self, tmp_path):
        db = _db(tmp_path)
        _seed_account(db, [_buy(ACCOUNT, "512010", date(2021, 6, 24), 3.0, 1000)])
        _equity_event(db, "512010", date(2021, 6, 28), "split_official", 4.0)

        first = apply_equity_events(db, ACCOUNT, apply=True)
        state_first = AccountService(db).current_state(ACCOUNT)
        second = apply_equity_events(db, ACCOUNT, apply=True)
        state_second = AccountService(db).current_state(ACCOUNT)

        assert first["inserted"] == 1
        assert second["inserted"] == 0
        assert second["skipped_existing"] == second["planned"] == 1
        assert state_second.shares_of("512010") == state_first.shares_of("512010")
        assert state_second.cash == pytest.approx(state_first.cash)

    def test_no_holding_is_skipped(self, tmp_path):
        db = _db(tmp_path)
        _seed_account(db, [])
        _equity_event(db, "512010", date(2021, 6, 28), "split_official", 4.0)

        report = apply_equity_events(db, ACCOUNT, apply=True)
        assert report["planned"] == 0
        assert report["inserted"] == 0
        assert report["skipped"][0]["reason"] == "no_holding_before_event"

    def test_unverified_event_ignored(self, tmp_path):
        db = _db(tmp_path)
        _seed_account(db, [_buy(ACCOUNT, "512010", date(2021, 6, 24), 3.0, 1000)])
        _equity_event(
            db, "512010", date(2021, 6, 28), "split_official", 4.0, verified=False,
        )
        report = apply_equity_events(db, ACCOUNT, apply=True)
        assert report["planned"] == 0

    def test_real_account_requires_allow_real(self, tmp_path):
        db = _db(tmp_path)
        _seed_account(
            db, [_buy(ACCOUNT, "512010", date(2021, 6, 24), 3.0, 1000)], mode="real",
        )
        _equity_event(db, "512010", date(2021, 6, 28), "split_official", 4.0)

        report = apply_equity_events(db, ACCOUNT, apply=False)
        assert report["planned"] == 1
        with pytest.raises(AccountError, match="allow_real"):
            apply_equity_events(db, ACCOUNT, apply=True)

    def test_changed_ratio_rejected_until_manual_correction(self, tmp_path):
        db = _db(tmp_path)
        _seed_account(db, [_buy(ACCOUNT, "512010", date(2021, 6, 24), 3.0, 1000)])
        _equity_event(db, "512010", date(2021, 6, 28), "split_official", 4.0)
        apply_equity_events(db, ACCOUNT, apply=True)

        _equity_event(db, "512010", date(2021, 6, 28), "split_official", 5.0)
        with pytest.raises(AccountError, match="旧版本"):
            apply_equity_events(db, ACCOUNT, apply=False)

    def test_plan_event_ids_are_deterministic(self, tmp_path):
        db = _db(tmp_path)
        _seed_account(db, [_buy(ACCOUNT, "512010", date(2021, 6, 24), 3.0, 1000)])
        _equity_event(db, "512010", date(2021, 6, 28), "split_official", 4.0)

        events = events_from_dataframe(db.get_account_events(ACCOUNT))
        equity = db.get_equity_events(only_verified=True)
        first = plan_equity_events(events, equity, account_id=ACCOUNT)
        second = plan_equity_events(events, equity, account_id=ACCOUNT)
        assert [e.event_id for e in first.events] == [e.event_id for e in second.events]
        assert len(first.events) == 1
