"""Phase 1 收益预测因子 (P1-R2)：F1 12-1 动量 / F2 20 日低波.

契约:
  - 输入为**总收益研究序列** `tr_index` (data_pipeline.research_prices, rp:v1);
    不使用原始成交价, 不直接把价格当因子。
  - 函数只计算**原始因子值** (pl.Series, 与输入等长); 方向/预处理在注册表声明,
    截面排序与 IC 评估由 M3 负责。
  - 缺失/历史不足 → null; 不填充、不外推。
  - 每个因子函数用 `@factor_entry("F1")` 标记; `factor-check` 以此做双向一致性校验
    (注册表 ↔ 代码函数)。

经济假设见 `config/factor_registry.yaml`。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

import polars as pl

from factor_engineering import technical

F = TypeVar("F", bound=Callable)


def factor_entry(factor_id: str) -> Callable[[F], F]:
    """标记因子函数所属注册 ID (供 factor-check 双向校验)."""

    def decorator(func: F) -> F:
        func.__factor_id__ = factor_id  # type: ignore[attr-defined]
        return func

    return decorator


def _validate_values(values: pl.Series) -> None:
    if not isinstance(values, pl.Series):
        raise TypeError(f"因子输入必须是 pl.Series, 得到 {type(values)!r}")
    if values.is_empty():
        raise ValueError("因子输入不能为空")


@factor_entry("F1")
def momentum_12_1(
    values: pl.Series, *, lookback: int = 252, skip: int = 21,
) -> pl.Series:
    """12-1 区间动量: TR_(t-skip) / TR_(t-lookback) − 1 (精确端点比值).

    Args:
        values: 总收益研究序列 (tr_index)。
        lookback: 回看窗口 (交易日, 默认 252)。
        skip: 跳过最近窗口 (交易日, 默认 21 ≈ 1 月)。
    """
    _validate_values(values)
    return technical.calc_momentum_12_1(values, lookback=lookback, skip=skip)


@factor_entry("F2")
def low_vol_20(
    values: pl.Series, *, window: int = 20, min_periods: int | None = None,
) -> pl.Series:
    """20 日实现波动率 (原始值; 注册方向=反向).

    std(ln(TR_t/TR_{t-1}), window), ddof=1, 日频未年化。
    """
    _validate_values(values)
    min_p = min_periods if min_periods is not None else window
    return technical.calc_return_volatility(values, window, min_periods=min_p)


@factor_entry("F3")
def vol_adjusted_momentum_60(
    values: pl.Series, *, lookback: int = 60, vol_window: int = 20,
) -> pl.Series:
    """60 日动量 / 20 日已实现波动率 (风险调整动量; 原始值).

    ret = TR_t / TR_{t-lookback} - 1；vol = std(ln(TR_t/TR_{t-1}), vol_window)。
    分母 ≤0 或空 → null；不填充。
    """
    _validate_values(values)
    prev = values.shift(lookback)
    ret = pl.when((prev > 0) & prev.is_not_null() & values.is_not_null()).then(
        values / prev - 1.0,
    ).otherwise(None)
    vol = technical.calc_return_volatility(
        values, vol_window, min_periods=vol_window,
    )
    expr = pl.when(
        ret.is_not_null() & vol.is_not_null() & (vol > 1e-12),
    ).then(ret / vol).otherwise(None)
    return technical._eval(expr, name="vol_adjusted_momentum_60")


@factor_entry("F4")
def ma_trend_200(values: pl.Series, *, window: int = 200) -> pl.Series:
    """均线趋势: TR_t / MA_window(TR)_t - 1 (基于总收益研究序列)."""
    _validate_values(values)
    ma = technical.calc_sma(values, window, min_periods=window)
    return technical.calc_ma_deviation(values, ma)


@factor_entry("F5")
def short_reversal_5(values: pl.Series, *, lookback: int = 5) -> pl.Series:
    """短期反转: -(TR_t / TR_{t-lookback} - 1); 过去跌得多 → 分数高."""
    _validate_values(values)
    prev = values.shift(lookback)
    expr = pl.when((prev > 0) & prev.is_not_null() & values.is_not_null()).then(
        -(values / prev - 1.0),
    ).otherwise(None)
    return technical._eval(expr, name="short_reversal_5")
