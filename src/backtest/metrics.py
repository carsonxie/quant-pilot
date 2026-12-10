"""P1.6-M1 绩效指标（纯函数）.

口径（`settings.phase16.metrics`）:
  - 日频算术收益；252 年化；rf 默认 0；
  - Sharpe = 日超额均值 / 日超额标准差(ddof=1) × √252；
  - MDD 报告负值；回撤/恢复按交易日；
  - 换手默认双边（成交额/平均 NAV），单边 = 0.5×双边；
  - 持仓周期按买入批次、份额加权（交易日）；
  - 分品种贡献 = 前一日权重 × 当日收益（研究权重层）。
"""

from __future__ import annotations

from collections import deque
from datetime import date

import numpy as np
import polars as pl

TRADING_DAYS = 252


def _values(nav: pl.Series | np.ndarray) -> np.ndarray:
    if isinstance(nav, pl.Series):
        values = nav.to_numpy().astype(float)
    else:
        values = np.asarray(nav, dtype=float)
    if values.size == 0:
        return values
    if not np.all(np.isfinite(values)):
        raise ValueError("NAV 含非有限值")
    if np.any(values <= 0):
        raise ValueError("NAV 必须为正")
    return values


def daily_returns(nav: pl.Series | np.ndarray) -> np.ndarray:
    values = _values(nav)
    if values.size < 2:
        return np.array([], dtype=float)
    return values[1:] / values[:-1] - 1.0


def annual_return(
    nav: pl.Series | np.ndarray, periods_per_year: int = TRADING_DAYS,
) -> float | None:
    values = _values(nav)
    if values.size < 2:
        return None
    years = (values.size - 1) / periods_per_year
    if years <= 0:
        return None
    return float((values[-1] / values[0]) ** (1.0 / years) - 1.0)


def annual_volatility(
    nav: pl.Series | np.ndarray,
    periods_per_year: int = TRADING_DAYS,
    *,
    ddof: int = 1,
) -> float | None:
    returns = daily_returns(nav)
    if returns.size < 2:
        return None
    return float(np.std(returns, ddof=ddof) * np.sqrt(periods_per_year))


def sharpe_ratio(
    nav: pl.Series | np.ndarray,
    risk_free_rate: float = 0.0,
    periods_per_year: int = TRADING_DAYS,
) -> float | None:
    returns = daily_returns(nav)
    if returns.size < 2:
        return None
    daily_rf = (1.0 + risk_free_rate) ** (1.0 / periods_per_year) - 1.0
    excess = returns - daily_rf
    std = float(np.std(excess, ddof=1))
    if std <= 0:
        return None
    return float(np.mean(excess) / std * np.sqrt(periods_per_year))


def max_drawdown(nav: pl.Series | np.ndarray) -> float | None:
    values = _values(nav)
    if values.size < 2:
        return None
    drawdown = values / np.maximum.accumulate(values) - 1.0
    return float(np.min(drawdown))


def drawdown_stats(
    nav_df: pl.DataFrame, *, nav_col: str = "total_nav",
) -> dict:
    """最大回撤、峰谷/恢复交易日；未恢复时 recovery_days=None."""
    if nav_df.is_empty() or nav_col not in nav_df.columns:
        return {
            "max_drawdown": None, "peak_date": None, "trough_date": None,
            "recovery_date": None, "max_drawdown_days": None,
            "recovery_days": None, "longest_drawdown_days": None,
        }
    values = nav_df[nav_col].to_numpy().astype(float)
    dates = nav_df["date"].to_list()
    if values.size < 2:
        return {
            "max_drawdown": None, "peak_date": None, "trough_date": None,
            "recovery_date": None, "max_drawdown_days": None,
            "recovery_days": None, "longest_drawdown_days": None,
        }
    peak_idx = 0
    max_dd = 0.0
    max_peak = 0
    max_trough = 0
    longest_days = 0
    for i, value in enumerate(values):
        if value >= values[peak_idx]:
            longest_days = max(longest_days, i - peak_idx)
            peak_idx = i
        dd = value / values[peak_idx] - 1.0
        if dd < max_dd:
            max_dd = dd
            max_peak = peak_idx
            max_trough = i
    longest_days = max(longest_days, values.size - 1 - peak_idx)

    recovery_idx = None
    for i in range(max_trough + 1, values.size):
        if values[i] >= values[max_peak]:
            recovery_idx = i
            break
    return {
        "max_drawdown": float(max_dd),
        "peak_date": dates[max_peak],
        "trough_date": dates[max_trough],
        "recovery_date": dates[recovery_idx] if recovery_idx is not None else None,
        "max_drawdown_days": int(max_trough - max_peak),
        "recovery_days": (
            int(recovery_idx - max_trough) if recovery_idx is not None else None
        ),
        "longest_drawdown_days": int(longest_days),
    }


def calmar_ratio(
    nav: pl.Series | np.ndarray, periods_per_year: int = TRADING_DAYS,
) -> float | None:
    annual = annual_return(nav, periods_per_year)
    mdd = max_drawdown(nav)
    if annual is None or mdd is None or mdd >= 0:
        return None
    return float(annual / abs(mdd))


def turnover_ratio(
    traded_amount: float, mean_nav: float, *, double_sided: bool = True,
) -> float | None:
    if mean_nav <= 0:
        return None
    ratio = float(traded_amount / mean_nav)
    return ratio if double_sided else 0.5 * ratio


def holding_period_days(trades: list, calendar: list[date]) -> float | None:
    """按买入批次、份额加权的持有交易日；已卖出计至卖出日，未卖出计至期末."""
    if not trades or not calendar:
        return None
    index = {day: i for i, day in enumerate(calendar)}
    lots: dict[str, deque[tuple[date, int]]] = {}
    total_share_days = 0.0
    total_shares = 0
    last_day = calendar[-1]
    for trade in sorted(trades, key=lambda item: (item.trade_date, item.symbol)):
        if trade.trade_date not in index:
            continue
        if trade.side == "BUY":
            lots.setdefault(trade.symbol, deque()).append(
                (trade.trade_date, int(trade.shares)),
            )
            total_shares += int(trade.shares)
        elif trade.side == "SELL":
            remaining = int(trade.shares)
            queue = lots.get(trade.symbol, deque())
            while remaining > 0 and queue:
                buy_date, shares = queue[0]
                take = min(remaining, shares)
                total_share_days += take * (index[trade.trade_date] - index[buy_date])
                remaining -= take
                if take == shares:
                    queue.popleft()
                else:
                    queue[0] = (buy_date, shares - take)
            if remaining > 0:
                raise ValueError(f"卖出超过买入批次: {trade.symbol} {trade.trade_date}")
    for queue in lots.values():
        for buy_date, shares in queue:
            total_share_days += shares * (index[last_day] - index[buy_date])
    if total_shares <= 0:
        return None
    return float(total_share_days / total_shares)


def yearly_returns(
    nav_df: pl.DataFrame, *, nav_col: str = "total_nav",
) -> dict[int, float | None]:
    if nav_df.is_empty() or nav_col not in nav_df.columns:
        return {}
    frame = nav_df.select(["date", nav_col]).sort("date").with_columns(
        pl.col("date").dt.year().alias("year"),
    )
    result: dict[int, float | None] = {}
    for year, group in frame.group_by("year", maintain_order=True):
        values = group[nav_col].to_numpy().astype(float)
        result[int(year[0])] = (
            float(values[-1] / values[0] - 1.0) if values.size >= 2 else None
        )
    return result


def daily_contributions(
    weights: pl.DataFrame, returns: pl.DataFrame,
) -> pl.DataFrame:
    """研究权重层: 前一日权重 × 当日收益；返回 date/symbol/weight_prev/return/contribution."""
    if weights.is_empty() or returns.is_empty():
        return pl.DataFrame(
            schema={
                "date": pl.Date, "symbol": pl.Utf8, "weight_prev": pl.Float64,
                "return": pl.Float64, "contribution": pl.Float64,
            },
        )
    lagged = (
        weights.select(["date", "symbol", "weight"])
        .sort(["symbol", "date"])
        .with_columns(pl.col("weight").shift(1).over("symbol").alias("weight_prev"))
        .drop_nulls("weight_prev")
    )
    joined = lagged.join(
        returns.select(["date", "symbol", "return"]),
        on=["date", "symbol"], how="inner",
    )
    return joined.with_columns(
        (pl.col("weight_prev") * pl.col("return")).alias("contribution"),
    ).select(["date", "symbol", "weight_prev", "return", "contribution"])


def contribution_summary(
    weights: pl.DataFrame, returns: pl.DataFrame,
) -> dict:
    daily = daily_contributions(weights, returns)
    if daily.is_empty():
        return {"by_symbol": {}, "by_year": {}, "total": 0.0, "daily": daily}
    by_symbol = {
        str(row["symbol"]): float(row["contribution"])
        for row in daily.group_by("symbol").agg(
            pl.col("contribution").sum(),
        ).sort("symbol").iter_rows(named=True)
    }
    yearly = (
        daily.with_columns(pl.col("date").dt.year().alias("year"))
        .group_by("year").agg(pl.col("contribution").sum()).sort("year")
    )
    return {
        "by_symbol": by_symbol,
        "by_year": {
            int(row["year"]): float(row["contribution"])
            for row in yearly.iter_rows(named=True)
        },
        "total": float(daily["contribution"].sum()),
        "daily": daily,
    }


def cost_drag(
    zero_friction_nav: pl.Series | np.ndarray,
    net_nav: pl.Series | np.ndarray,
) -> dict:
    zero = _values(zero_friction_nav)
    net = _values(net_nav)
    if zero.size != net.size or zero.size < 2:
        raise ValueError("零摩擦/净 NAV 长度不一致或样本不足")
    return {
        "final_zero_friction_nav": float(zero[-1]),
        "final_net_nav": float(net[-1]),
        "final_drag": float(zero[-1] / net[-1] - 1.0),
        "annualized_drag": float(
            ((zero[-1] / zero[0]) / (net[-1] / net[0]))
            ** (TRADING_DAYS / (zero.size - 1))
            - 1.0
        ),
    }


def performance_summary(
    nav_df: pl.DataFrame,
    *,
    nav_col: str = "total_nav",
    risk_free_rate: float = 0.0,
    fees: float = 0.0,
    traded_amount: float | None = None,
    trades: list | None = None,
    calendar: list[date] | None = None,
    weights: pl.DataFrame | None = None,
    returns: pl.DataFrame | None = None,
) -> dict:
    if nav_df.is_empty() or nav_col not in nav_df.columns:
        return {"status": "not_evaluable", "reason": "空 NAV"}
    values = nav_df[nav_col].to_numpy().astype(float)
    dd = drawdown_stats(nav_df, nav_col=nav_col)
    mean_nav = float(np.mean(values))
    summary = {
        "status": "ok",
        "n_days": int(values.size),
        "final_nav": float(values[-1]),
        "annual_return": annual_return(values),
        "annual_vol": annual_volatility(values),
        "sharpe": sharpe_ratio(values, risk_free_rate=risk_free_rate),
        "max_drawdown": dd["max_drawdown"],
        "max_drawdown_days": dd["max_drawdown_days"],
        "recovery_days": dd["recovery_days"],
        "longest_drawdown_days": dd["longest_drawdown_days"],
        "calmar": calmar_ratio(values),
        "fees": float(fees),
        "turnover": (
            turnover_ratio(traded_amount, mean_nav)
            if traded_amount is not None else None
        ),
        "holding_period_days": (
            holding_period_days(trades, calendar)
            if trades is not None and calendar is not None else None
        ),
        "yearly_returns": yearly_returns(nav_df, nav_col=nav_col),
    }
    if weights is not None and returns is not None:
        summary["contribution"] = contribution_summary(weights, returns)
    return summary
