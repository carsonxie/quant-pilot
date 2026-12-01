"""P1-M6 独立验证：纯 numpy/pandas 重算与事件回放.

设计约束:
  - **不复用主实现的公式/账本**: 因子值、Spearman、目标权重、NAV 均在此重写;
  - 主实现只作为被核对对象; 事件回放只消费成交记录 (trades/events);
  - 逐点比较, 记录误差与容差; 不用相关系数代替逐点核对。
"""

from __future__ import annotations

from datetime import date, datetime

import numpy as np
import pandas as pd


def momentum_12_1(values: np.ndarray, *, lookback: int, skip: int) -> np.ndarray:
    """独立实现: TR_(t-skip) / TR_(t-lookback) − 1 (精确端点)."""
    values = np.asarray(values, dtype=float)
    n = values.size
    out = np.full(n, np.nan)
    if lookback <= 0 or skip < 0 or skip >= lookback or n <= lookback:
        return out
    start = values[: n - lookback]
    end = values[lookback - skip : n - skip]
    valid = np.isfinite(start) & np.isfinite(end) & (start > 0)
    out[lookback:] = np.where(valid, end / start - 1.0, np.nan)
    return out


def low_vol_20(
    values: np.ndarray, *, window: int, min_periods: int | None = None,
) -> np.ndarray:
    """独立实现: window 日对数收益样本标准差 (ddof=1)."""
    values = np.asarray(values, dtype=float)
    min_p = window if min_periods is None else int(min_periods)
    n = values.size
    out = np.full(n, np.nan)
    if window <= 1 or n < 2:
        return out
    logret = np.full(n, np.nan)
    prev, curr = values[:-1], values[1:]
    valid = np.isfinite(prev) & np.isfinite(curr) & (prev > 0) & (curr > 0)
    logret[1:][valid] = np.log(curr[valid] / prev[valid])
    for i in range(window - 1, n):
        chunk = logret[i - window + 1 : i + 1]
        chunk = chunk[np.isfinite(chunk)]
        if chunk.size >= min_p and chunk.size >= 2:
            out[i] = float(np.std(chunk, ddof=1))
    return out


def spearman_ic(x: np.ndarray, y: np.ndarray) -> float | None:
    """独立 Spearman: pandas 平均秩 + numpy 相关; 样本不足/零方差 → None."""
    frame = pd.DataFrame({"x": np.asarray(x), "y": np.asarray(y)}).dropna()
    if len(frame) < 2:
        return None
    rx = frame["x"].rank(method="average")
    ry = frame["y"].rank(method="average")
    if rx.nunique() < 2 or ry.nunique() < 2:
        return None
    return float(np.corrcoef(rx.to_numpy(), ry.to_numpy())[0, 1])


def _last_close(
    closes: dict[str, dict[date, float]], symbol: str, day: date,
    last: dict[str, float],
) -> float | None:
    price = closes.get(symbol, {}).get(day)
    if price is not None:
        last[symbol] = float(price)
        return last[symbol]
    return last.get(symbol)


def replay_custom_nav(
    trades: list[dict],
    closes: dict[str, dict[date, float]],
    dates: list[date],
    initial_cash: float,
) -> dict:
    """独立回放自研循环: 成交→现金/份额; 收盘→市值; NAV=cash+市值."""
    cash = float(initial_cash)
    shares: dict[str, int] = {}
    last_close: dict[str, float] = {}
    by_date: dict[date, list[dict]] = {}
    for trade in trades:
        by_date.setdefault(trade["trade_date"], []).append(trade)

    nav: list[float] = []
    commissions = 0.0
    slippages = 0.0
    for day in dates:
        for trade in by_date.get(day, []):
            quantity = int(trade["shares"])
            amount = float(trade["amount"])
            commission = float(trade["commission"])
            commissions += commission
            slippages += float(trade.get("slippage_cost", 0.0))
            if trade["side"] == "BUY":
                cash -= amount + commission
                shares[trade["symbol"]] = shares.get(trade["symbol"], 0) + quantity
            elif trade["side"] == "SELL":
                cash += amount - commission
                shares[trade["symbol"]] = shares.get(trade["symbol"], 0) - quantity
            else:
                raise ValueError(f"未知方向: {trade['side']}")
        position_value = 0.0
        for symbol, quantity in shares.items():
            if quantity <= 0:
                continue
            price = _last_close(closes, symbol, day, last_close)
            if price is not None:
                position_value += quantity * price
        nav.append(cash + position_value)
    return {
        "nav": np.asarray(nav, dtype=float),
        "commission": commissions,
        "slippage": slippages,
        "total_cost": commissions + slippages,
    }


def replay_baseline_nav(
    events: list[dict],
    closes: dict[str, dict[date, float]],
    dates: list[date],
    initial_cash: float,
) -> dict:
    """独立回放基准事件: initial/trade/fee/分红; NAV=cash+应收+市值."""
    cash = float(initial_cash)
    receivable = 0.0
    shares: dict[str, int] = {}
    last_close: dict[str, float] = {}
    by_date: dict[date, list[dict]] = {}
    for event in events:
        by_date.setdefault(event["event_time"].date(), []).append(event)

    nav: list[float] = []
    fees = 0.0
    for day in dates:
        for event in by_date.get(day, []):
            kind = event["event_type"]
            amount = float(event.get("amount") or 0.0)
            fee = float(event.get("fee") or 0.0)
            if kind in ("initial", "deposit"):
                cash += amount
            elif kind == "withdrawal":
                cash -= amount
            elif kind == "trade":
                symbol = str(event["symbol"])
                quantity = int(float(event["shares"]))
                gross = quantity * float(event["price"])
                fees += fee
                if event["side"] == "BUY":
                    cash -= gross + fee
                    shares[symbol] = shares.get(symbol, 0) + quantity
                else:
                    cash += gross - fee
                    shares[symbol] = shares.get(symbol, 0) - quantity
            elif kind == "fee":
                cash -= amount
                fees += amount
            elif kind == "dividend_accrual":
                receivable += amount
            elif kind == "dividend_payment":
                receivable -= amount
                cash += amount
            elif kind == "share_change":
                raise ValueError("基准回放不预期 share_change")
            else:
                raise ValueError(f"未知事件: {kind}")
        position_value = 0.0
        for symbol, quantity in shares.items():
            if quantity <= 0:
                continue
            price = _last_close(closes, symbol, day, last_close)
            if price is not None:
                position_value += quantity * price
        nav.append(cash + receivable + position_value)
    return {"nav": np.asarray(nav, dtype=float), "fees": fees}


def compare_series(
    main: np.ndarray,
    independent: np.ndarray,
    *,
    atol: float,
    rtol: float = 0.0,
) -> dict:
    """逐点比较; 同时检查空值位置与数值误差."""
    main = np.asarray(main, dtype=float)
    independent = np.asarray(independent, dtype=float)
    if main.size != independent.size:
        raise ValueError(f"长度不一致: {main.size} vs {independent.size}")
    main_nan = ~np.isfinite(main)
    indep_nan = ~np.isfinite(independent)
    null_mismatch = int(np.sum(main_nan != indep_nan))
    both = ~main_nan & ~indep_nan
    diff = np.abs(main - independent)
    threshold = atol + rtol * np.abs(independent)
    mismatch = both & (diff > threshold)
    if both.any():
        max_abs = float(np.max(diff[both]))
        with np.errstate(divide="ignore", invalid="ignore"):
            rel = np.where(
                np.abs(independent) > 0, diff / np.abs(independent), 0.0,
            )
        max_rel = float(np.max(rel[both]))
    else:
        max_abs = 0.0
        max_rel = 0.0
    return {
        "points": int(main.size),
        "compared": int(np.sum(both)),
        "null_mismatch": null_mismatch,
        "mismatch": int(np.sum(mismatch)),
        "max_abs_diff": max_abs,
        "max_rel_diff": max_rel,
        "atol": atol,
        "rtol": rtol,
        "passed": bool(null_mismatch == 0 and np.sum(mismatch) == 0),
    }


def compare_targets(
    main: dict[tuple[date, str], float],
    independent: dict[tuple[date, str], float],
    *,
    atol: float = 1e-12,
) -> dict:
    """逐 (date, symbol) 比较目标权重, 同时检查键集合."""
    main_keys, indep_keys = set(main), set(independent)
    key_mismatch = len(main_keys ^ indep_keys)
    common = main_keys & indep_keys
    max_abs = max(
        (abs(main[key] - independent[key]) for key in common), default=0.0,
    )
    mismatch = sum(
        1 for key in common if abs(main[key] - independent[key]) > atol
    )
    return {
        "points": len(main_keys) + len(indep_keys),
        "common": len(common),
        "key_mismatch": key_mismatch,
        "mismatch": mismatch,
        "max_abs_diff": float(max_abs),
        "atol": atol,
        "passed": key_mismatch == 0 and mismatch == 0,
    }


def summarize_ic(values: list[float | None]) -> dict:
    """独立 IC 汇总: mean / std(ddof=1) / ICIR (不年化)."""
    clean = [float(v) for v in values if v is not None and np.isfinite(float(v))]
    if len(clean) < 2:
        return {"n": len(clean), "ic_mean": None, "ic_std": None, "icir": None}
    mean = float(np.mean(clean))
    std = float(np.std(clean, ddof=1))
    return {
        "n": len(clean),
        "ic_mean": mean,
        "ic_std": std,
        "icir": float(mean / std) if std > 1e-15 else None,
    }


def parse_event_time(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value)
