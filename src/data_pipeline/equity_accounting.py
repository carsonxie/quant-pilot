"""权益事件入账 (Phase 1, P1-M1-03).

把**已核验**的拆分/合并/分红事件转换为账户事件:
  - 拆分/合并 (`split_official` / `merge_official`): `share_change`
    delta_shares = 事件前持有份额 × (ratio − 1); 批次成本不变。
  - 分红 (`dividend_official`): `dividend_accrual` (应收) + `dividend_payment`
    (到账, 默认次一工作日); 金额 = 事件前持有份额 × cash_per_share (四舍五入到分)。

边界与纪律:
  - 仅使用 `verified=TRUE` 的事件; 未核验事件不生成账户事件。
  - 拆分/分红权益按**事件日 00:00 之前**的持仓计算 (除息/折算日当天的交易不享有)。
  - 份额保留小数 (账本 shares 为 DOUBLE); 真实券商的份额取整/分红税费未建模,
    真实账户写入仍需用户明确启用。
  - 确定性 event_id (含事件比例/现金), 重复执行幂等; 若同一事件的旧版本已入账
    (比例/现金不同), 拒绝静默追加, 提示人工核对。
  - 回放失败 (如历史卖出在新份额下超卖) → 事务回滚, 不留半笔。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path

import polars as pl

from data_pipeline.accounting import (
    AccountError,
    AccountEvent,
    AccountService,
    AccountState,
    events_from_dataframe,
    make_event_id,
    next_business_day,
    replay_account,
)
from data_pipeline.research_prices import (
    DIVIDEND_TYPES,
    SPLIT_TYPES,
    parse_cash_per_share,
)

SOURCE = "equity_event"
REFERENCE_PREFIX = "equity"
REPORT_DIR = Path(__file__).resolve().parents[2] / "data" / "backups"


@dataclass
class EquityPlan:
    """入账计划 (dry-run 与 apply 共用)."""

    account_id: str
    events: list[AccountEvent]
    skipped: list[dict]
    state_before: AccountState
    state_after: AccountState


def _event_kind(event_type: str, cash: float | None) -> str | None:
    if event_type in DIVIDEND_TYPES:
        return "dividend"
    if event_type in SPLIT_TYPES:
        return "split"
    if cash is not None:
        return "dividend"
    return None


def _existing_references(account_events: list[AccountEvent]) -> dict[str, set[str]]:
    grouped: dict[str, set[str]] = {}
    for event in account_events:
        ref = event.reference or ""
        if not ref.startswith(f"{REFERENCE_PREFIX}:"):
            continue
        parts = ref.split(":")
        if len(parts) < 4:
            continue
        key = ":".join(parts[1:3])  # symbol:event_date
        grouped.setdefault(key, set()).add(ref)
    return grouped


def plan_equity_events(
    account_events: list[AccountEvent],
    equity_events: pl.DataFrame,
    *,
    account_id: str,
) -> EquityPlan:
    """按时间顺序规划账户事件 (不写库)."""
    state_before = replay_account(account_events) if account_events else AccountState(account_id)
    timeline = list(account_events)
    existing_ids = {event.event_id for event in account_events}
    existing_refs = _existing_references(account_events)
    planned: list[AccountEvent] = []
    skipped: list[dict] = []

    rows = []
    if not equity_events.is_empty():
        for row in equity_events.iter_rows(named=True):
            if row.get("verified") is not True:
                continue
            event_date = row["event_date"]
            symbol = str(row["symbol"]).zfill(6)
            event_type = str(row.get("event_type") or "")
            cash = parse_cash_per_share(row.get("method"))
            kind = _event_kind(event_type, cash)
            if kind is None:
                continue
            rows.append({
                "symbol": symbol,
                "event_date": event_date,
                "event_type": event_type,
                "kind": kind,
                "ratio": float(row["ratio"]) if row.get("ratio") is not None else None,
                "cash_per_share": cash,
            })
    rows.sort(key=lambda item: (item["event_date"], item["symbol"]))

    for row in rows:
        symbol = row["symbol"]
        event_date: date = row["event_date"]
        cutoff = datetime.combine(event_date, time.min)
        state_at = replay_account([event for event in timeline if event.event_time < cutoff])
        shares = state_at.shares_of(symbol)
        if shares <= 1e-9:
            skipped.append({
                "symbol": symbol, "event_date": str(event_date),
                "event_type": row["event_type"], "reason": "no_holding_before_event",
            })
            continue

        key = f"{symbol}:{event_date.isoformat()}"
        if row["kind"] == "split":
            ratio = row["ratio"]
            if ratio is None or ratio <= 0:
                skipped.append({
                    "symbol": symbol, "event_date": str(event_date),
                    "event_type": row["event_type"], "reason": "invalid_ratio",
                })
                continue
            reference = f"{REFERENCE_PREFIX}:{key}:{row['event_type']}:{ratio:.8f}"
            allowed = {reference}
            if existing_refs.get(key) and existing_refs[key] != allowed:
                raise AccountError(
                    f"账户 {account_id} 已存在同一权益事件的旧版本入账 ({key}); "
                    "请先核对/更正旧事件后再应用新版本"
                )
            delta = shares * (ratio - 1.0)
            if abs(delta) < 1e-9:
                skipped.append({
                    "symbol": symbol, "event_date": str(event_date),
                    "event_type": row["event_type"], "reason": "zero_delta",
                })
                continue
            event = AccountEvent(
                event_id=make_event_id(
                    account_id, "share_change", cutoff, symbol=symbol,
                    reference=reference,
                ),
                account_id=account_id, event_type="share_change", event_time=cutoff,
                symbol=symbol, source=SOURCE, reference=reference,
                payload={
                    "delta_shares": delta,
                    "equity_event": {
                        "symbol": symbol, "event_date": str(event_date),
                        "event_type": row["event_type"], "ratio": ratio,
                    },
                },
                note=(
                    f"权益事件 {row['event_type']} ratio={ratio:g}: "
                    f"份额 {shares:.4f} → {shares * ratio:.4f} (成本不变)"
                ),
            )
            planned.append(event)
            if event.event_id not in existing_ids:
                timeline.append(event)
        else:
            cash = row["cash_per_share"]
            if cash is None or cash <= 0:
                skipped.append({
                    "symbol": symbol, "event_date": str(event_date),
                    "event_type": row["event_type"], "reason": "invalid_cash",
                })
                continue
            amount = round(shares * cash, 2)
            if amount <= 0:
                skipped.append({
                    "symbol": symbol, "event_date": str(event_date),
                    "event_type": row["event_type"], "reason": "zero_amount",
                })
                continue
            reference = f"{REFERENCE_PREFIX}:{key}:dividend:{cash:.6f}"
            pay_date = next_business_day(event_date)
            payment_reference = f"{reference}:payment"
            allowed = {reference, payment_reference}
            if existing_refs.get(key) and existing_refs[key] != allowed:
                raise AccountError(
                    f"账户 {account_id} 已存在同一分红事件的旧版本入账 ({key}); "
                    "请先核对/更正旧事件后再应用新版本"
                )
            payload = {
                "cash_per_share": cash,
                "shares": shares,
                "equity_event": {
                    "symbol": symbol, "event_date": str(event_date),
                    "event_type": row["event_type"],
                },
            }
            accrual = AccountEvent(
                event_id=make_event_id(
                    account_id, "dividend_accrual", cutoff, symbol=symbol,
                    reference=reference,
                ),
                account_id=account_id, event_type="dividend_accrual", event_time=cutoff,
                symbol=symbol, amount=amount, source=SOURCE, reference=reference,
                payload=payload,
                note=f"分红应收: {shares:.4f} 份 × {cash:g} 元 = {amount:.2f} 元",
            )
            payment = AccountEvent(
                event_id=make_event_id(
                    account_id, "dividend_payment", datetime.combine(pay_date, time.min),
                    symbol=symbol, reference=payment_reference,
                ),
                account_id=account_id, event_type="dividend_payment",
                event_time=datetime.combine(pay_date, time.min),
                symbol=symbol, amount=amount, source=SOURCE,
                reference=payment_reference, payload=payload,
                note=f"分红到账 (次一工作日近似): {amount:.2f} 元",
            )
            planned.extend([accrual, payment])
            for event in (accrual, payment):
                if event.event_id not in existing_ids:
                    timeline.append(event)

    planned.sort(key=lambda event: (event.event_time, event.event_id))
    state_after = replay_account(timeline) if timeline else state_before
    return EquityPlan(
        account_id=account_id, events=planned, skipped=skipped,
        state_before=state_before, state_after=state_after,
    )


def _find_account(db, account_id: str) -> dict:
    accounts = db.get_accounts()
    if accounts.is_empty() or account_id not in accounts["account_id"].to_list():
        raise AccountError(f"账户不存在: {account_id}")
    return accounts.filter(pl.col("account_id") == account_id).row(0, named=True)


def _event_dict(event: AccountEvent) -> dict:
    return {
        "event_id": event.event_id,
        "event_type": event.event_type,
        "event_time": event.event_time.isoformat(sep=" "),
        "symbol": event.symbol,
        "amount": event.amount,
        "shares_delta": (event.payload or {}).get("delta_shares"),
        "reference": event.reference,
        "note": event.note,
    }


def apply_equity_events(
    db,
    account_id: str,
    *,
    apply: bool = False,
    allow_real: bool = False,
    report_path: str | Path | None = None,
) -> dict:
    """规划并 (可选) 应用权益事件入账; 返回报告 dict."""
    account = _find_account(db, account_id)
    mode = str(account.get("mode") or "")
    if apply and mode == "real" and not allow_real:
        raise AccountError(
            "真实账户入账需显式 allow_real=True (用户明确启用); 当前未授权"
        )

    account_events = events_from_dataframe(db.get_account_events(account_id))
    equity_events = db.get_equity_events(only_verified=True)
    plan = plan_equity_events(account_events, equity_events, account_id=account_id)

    inserted = 0
    skipped_existing = 0
    state_after = plan.state_after
    if apply and plan.events:
        result = AccountService(db).import_events(plan.events)
        inserted, skipped_existing, state_after = (
            result.inserted, result.skipped, result.state,
        )

    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "account_id": account_id,
        "account_mode": mode,
        "applied": bool(apply),
        "equity_events_verified": equity_events.height,
        "planned": len(plan.events),
        "inserted": inserted,
        "skipped_existing": skipped_existing,
        "skipped": plan.skipped,
        "cash_before": plan.state_before.cash,
        "cash_after": state_after.cash,
        "receivable_before": plan.state_before.receivable,
        "receivable_after": state_after.receivable,
        "positions_before": plan.state_before.positions_summary(),
        "positions_after": state_after.positions_summary(),
        "events": [_event_dict(event) for event in plan.events],
    }

    if report_path:
        path = Path(report_path)
    else:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = REPORT_DIR / f"equity_accounting_{account_id}_{stamp}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    report["report_path"] = str(path)
    return report
