"""因子预处理 (P1-R2)：截面百分位 rank.

范围 (刻意最小):
  - 截面百分位 rank (0–1; 并列取平均秩; 缺失不参与、不填充)。
  - 方向: 正向 (值越大 rank 越高) / 反向 (1 − rank)。
  - 不做行业/市值中性化 (ETF 池无该语义), 不实现 MAD/Z-Score 平台。
  - 截面有效样本 < min_symbols → null (不可评估, 不虚构排名)。

输入 panel 约定: 每行 = (date, symbol, factor); 同一 (date, symbol) 唯一。
"""

from __future__ import annotations

import polars as pl

DIRECTIONS = {"正向": 1, "反向": -1}


def cross_sectional_rank(
    panel: pl.DataFrame,
    *,
    date_col: str = "date",
    symbol_col: str = "symbol",
    value_col: str = "factor",
    output_col: str = "factor_rank",
    direction: str = "正向",
    min_symbols: int = 2,
) -> pl.DataFrame:
    """按日计算截面百分位 rank, 保留原始行 (缺失/样本不足 → null).

    Args:
        panel: 含 date/symbol/factor 的 DataFrame。
        direction: "正向" 或 "反向"。
        min_symbols: 当日最少有效样本数; 不足 → 当日全部 null。
    """
    for col in (date_col, symbol_col, value_col):
        if col not in panel.columns:
            raise ValueError(f"panel 缺少列: {col}")
    if direction not in DIRECTIONS:
        raise ValueError(f"未知方向: {direction!r} (支持: {sorted(DIRECTIONS)})")
    if min_symbols < 2:
        raise ValueError("min_symbols 必须 ≥ 2 (单标的截面无信息)")

    base = panel.drop(output_col) if output_col in panel.columns else panel
    if base.select([date_col, symbol_col]).is_duplicated().any():
        raise ValueError("panel 的 (date, symbol) 必须唯一")
    base = base.with_row_index("_row")
    valid = base.filter(pl.col(value_col).is_not_null())
    if valid.is_empty():
        return base.with_columns(
            pl.lit(None, dtype=pl.Float64).alias(output_col)
        ).sort("_row").drop("_row")

    ranked = valid.with_columns(
        pl.col(value_col).rank(method="average").over(date_col).alias("_rank"),
        pl.col(value_col).count().over(date_col).alias("_count"),
    ).with_columns(
        pl.when(pl.col("_count") >= min_symbols)
        .then((pl.col("_rank") - 1.0) / (pl.col("_count") - 1.0))
        .otherwise(None)
        .alias("_pct"),
    )
    if direction == "反向" and DIRECTIONS[direction] == -1:
        ranked = ranked.with_columns(
            pl.when(pl.col("_pct").is_not_null())
            .then(1.0 - pl.col("_pct"))
            .otherwise(None)
            .alias("_pct"),
        )

    joined = (
        base.join(
            ranked.select([date_col, symbol_col, "_pct"]),
            on=[date_col, symbol_col], how="left",
        )
        .with_columns(pl.col("_pct").alias(output_col))
        .sort("_row")
        .drop(["_row", "_pct"])
    )
    return joined
