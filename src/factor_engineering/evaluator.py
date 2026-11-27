"""Phase 1 因子评估：RankIC/ICIR 与小截面分组 (P1-R3/M3).

预注册口径 (docs/task-phase1.md §6):
  - 决策时点 = 每月最后一个交易日；标签 = 之后 21 个交易日收盘到收盘收益
    (总收益 `tr_index`；纯预测口径)。
  - 截面 = 当日有有效因子值与成熟标签的标的；Spearman RankIC。
  - ICIR = IC 均值 / IC 样本标准差 (ddof=1)，**默认不年化**并记录期数。
  - 分组 = 默认 3 组 (有效 N≥9)，否则不可评估；只报告单调性，不设硬门槛。
  - 只使用成熟标签；评估开发/验证时，标签结束日不得越过该段结束日
    (避免提前使用测试段数据)。

本模块为纯函数 (除读文件外)，不写库；实验落库与报告由
`scripts/run_factor_eval.py` 负责。
"""

from __future__ import annotations

import math
from datetime import date

import numpy as np
import polars as pl

from factor_engineering.preprocessor import cross_sectional_rank

DEFAULT_HORIZON = 21
DEFAULT_GROUPS = 3
DEFAULT_MIN_SYMBOLS = 9
DEFAULT_MIN_PERIODS = 12
DIRECTION_SIGN = {"正向": 1.0, "反向": -1.0, "中性": 1.0}


def make_experiment_id(
    factor_id: str,
    factor_version: str,
    split: str,
    horizon: int,
    price_version: str,
    code_hash: str,
) -> str:
    """确定性实验 ID: 因子/版本/段/期限/价格版本/代码哈希."""
    price_tag = price_version.split(":")[-1][:8]
    return (
        f"P1M3-{factor_id}-{factor_version}-{split.upper()}-H{horizon}"
        f"-RP{price_tag}-C{code_hash[:8]}"
    )


def spearman_ic(factor: pl.Series, forward_return: pl.Series) -> float | None:
    """Spearman RankIC (并列平均秩); 样本不足/零方差 → None."""
    df = pl.DataFrame({"factor": factor, "ret": forward_return}).drop_nulls()
    if df.height < 2:
        return None
    f = df["factor"].to_numpy()
    r = df["ret"].to_numpy()
    if np.all(f == f[0]) or np.all(r == r[0]):
        return None
    rf = pl.Series(f).rank(method="average").to_numpy()
    rr = pl.Series(r).rank(method="average").to_numpy()
    corr = float(np.corrcoef(rf, rr)[0, 1])
    return None if not math.isfinite(corr) else corr


def icir(ics: list[float | None]) -> float | None:
    """ICIR = mean(IC) / std(IC, ddof=1); 期数<2 或 std=0 → None (不年化)."""
    values = [
        float(value) for value in ics
        if value is not None and math.isfinite(float(value))
    ]
    if len(values) < 2:
        return None
    std = float(np.std(values, ddof=1))
    if std <= 0:
        return None
    return float(np.mean(values) / std)


def month_end_decisions(
    calendar: list[date], start: date, end: date, horizon: int = DEFAULT_HORIZON,
) -> list[date]:
    """每月最后一个交易日; 仅保留标签结束日 ≤ end 的决策日."""
    sorted_calendar = sorted(set(calendar))
    if not sorted_calendar:
        return []
    index = {day: i for i, day in enumerate(sorted_calendar)}
    decisions: list[date] = []
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        month_dates = [
            day for day in sorted_calendar
            if day.year == year and day.month == month and start <= day <= end
        ]
        if month_dates:
            candidate = month_dates[-1]
            pos = index[candidate] + horizon
            if pos < len(sorted_calendar) and sorted_calendar[pos] <= end:
                decisions.append(candidate)
        month += 1
        if month > 12:
            year += 1
            month = 1
    return decisions


def assign_groups(
    scores: pl.Series,
    forward_returns: pl.Series,
    *,
    n_groups: int = DEFAULT_GROUPS,
    min_symbols: int = DEFAULT_MIN_SYMBOLS,
) -> dict | None:
    """按方向调整后的得分分 n_groups 组; 有效样本 < min_symbols → None."""
    df = pl.DataFrame({"score": scores, "ret": forward_returns}).drop_nulls()
    n = df.height
    if n < min_symbols:
        return None
    ranked = df.with_columns(
        (
            (pl.col("score").rank(method="average") - 1.0) / (n - 1.0) * n_groups
        ).floor().clip(0, n_groups - 1).cast(pl.Int32).alias("_group"),
    )
    agg = (
        ranked.group_by("_group")
        .agg(pl.col("ret").mean().alias("mean"), pl.len().alias("count"))
        .sort("_group")
    )
    means = {str(int(row["_group"])): float(row["mean"]) for row in agg.iter_rows(named=True)}
    counts = {str(int(row["_group"])): int(row["count"]) for row in agg.iter_rows(named=True)}
    ordered = [means.get(str(i)) for i in range(n_groups)]
    if any(value is None for value in ordered):
        monotonic = "insufficient"
    elif all(ordered[i] < ordered[i + 1] for i in range(n_groups - 1)):
        monotonic = "ascending"
    elif all(ordered[i] > ordered[i + 1] for i in range(n_groups - 1)):
        monotonic = "descending"
    elif all(abs(ordered[i] - ordered[i + 1]) < 1e-12 for i in range(n_groups - 1)):
        monotonic = "flat"
    else:
        monotonic = "mixed"
    return {"means": means, "counts": counts, "monotonic": monotonic}


def build_factor_panel(
    prices: dict[str, pl.DataFrame],
    factor_func,
    params: dict,
    *,
    decision_dates: list[date],
    calendar: list[date],
    direction: str,
    horizon: int = DEFAULT_HORIZON,
) -> pl.DataFrame:
    """构造 (date, symbol, factor, score, forward_return, label_date) panel.

    score = 原始因子 × 方向符号 (正向 +1 / 反向 -1); 供 IC 与分组使用。
    """
    if direction not in DIRECTION_SIGN:
        raise ValueError(f"未知方向: {direction!r}")
    sign = DIRECTION_SIGN[direction]
    calendar_index = {day: i for i, day in enumerate(calendar)}
    rows: list[dict] = []
    for symbol, frame in prices.items():
        ordered = frame.sort("date")
        values = factor_func(ordered["tr_index"], **params)
        factor_map = dict(zip(ordered["date"].to_list(), values.to_list(), strict=True))
        price_map = dict(zip(ordered["date"].to_list(), ordered["tr_index"].to_list(), strict=True))
        bad_dates = set(
            ordered.filter(pl.col("quality_flag") == "unverified_jump")["date"].to_list()
        )
        for decision in decision_dates:
            if decision not in calendar_index:
                continue
            pos = calendar_index[decision] + horizon
            if pos >= len(calendar):
                continue
            label_date = calendar[pos]
            factor_value = factor_map.get(decision)
            price_start = price_map.get(decision)
            price_end = price_map.get(label_date)
            if factor_value is None or price_start is None or price_end is None:
                continue
            if not math.isfinite(float(factor_value)) or float(price_start) <= 0:
                continue
            if decision in bad_dates or label_date in bad_dates:
                continue
            forward_return = float(price_end) / float(price_start) - 1.0
            rows.append({
                "date": decision,
                "symbol": str(symbol),
                "factor": float(factor_value),
                "score": float(factor_value) * sign,
                "forward_return": forward_return,
                "label_date": label_date,
            })
    if not rows:
        return pl.DataFrame()
    panel = pl.DataFrame(rows)
    return cross_sectional_rank(
        panel,
        value_col="score",
        output_col="score_rank",
        direction="正向",
        min_symbols=2,
    )


def _mean_or_none(values: list[float]) -> float | None:
    return float(np.mean(values)) if values else None


def evaluate_panel(
    panel: pl.DataFrame,
    *,
    factor_id: str,
    factor_version: str,
    direction: str,
    split: str,
    split_start: date,
    split_end: date,
    horizon: int,
    price_version: str,
    min_periods: int = DEFAULT_MIN_PERIODS,
    n_groups: int = DEFAULT_GROUPS,
    min_symbols: int = DEFAULT_MIN_SYMBOLS,
) -> dict:
    """按决策日计算 RankIC/分组并汇总; 返回 {summary, timeseries}."""
    if panel.is_empty():
        return {
            "summary": {
                "factor": factor_id, "version": factor_version,
                "direction": direction, "split": split,
                "split_start": str(split_start), "split_end": str(split_end),
                "horizon": horizon, "price_version": price_version,
                "n_periods": 0, "status": "not_evaluable",
                "conclusion": "无有效截面样本",
                "max_label_end": None,
                "notes": ["未使用测试集"],
            },
            "timeseries": pl.DataFrame(),
        }

    max_label_end = max(panel["label_date"].to_list())
    if max_label_end > split_end:
        raise ValueError(
            f"标签结束日 {max_label_end} 越过 {split} 结束日 {split_end}; "
            "拒绝使用后续段数据"
        )

    records: list[dict] = []
    group_means: list[dict[str, float]] = []
    for day_key, group in panel.partition_by("date", maintain_order=True, as_dict=True).items():
        day = day_key[0] if isinstance(day_key, tuple) else day_key
        valid = group.filter(
            pl.col("score_rank").is_not_null()
            & pl.col("forward_return").is_not_null()
        )
        ic = (
            spearman_ic(valid["score_rank"], valid["forward_return"])
            if valid.height >= 2 else None
        )
        groups = assign_groups(
            valid["score_rank"], valid["forward_return"],
            n_groups=n_groups, min_symbols=min_symbols,
        )
        record = {"date": day, "n": valid.height, "ic": ic}
        for g in range(n_groups):
            record[f"group_{g}"] = None
        if groups is not None:
            group_means.append(groups["means"])
            for g in range(n_groups):
                record[f"group_{g}"] = groups["means"].get(str(g))
        records.append(record)

    timeseries = pl.DataFrame(records, infer_schema_length=None)
    ics = [record["ic"] for record in records if record["ic"] is not None]
    n_periods = len(ics)
    ic_mean = _mean_or_none([float(value) for value in ics])
    ic_std = (
        float(np.std([float(value) for value in ics], ddof=1))
        if n_periods >= 2 else None
    )
    icir_value = icir(ics)
    positive_rate = (
        float(np.mean([float(value) > 0 for value in ics])) if ics else None
    )

    averaged_means: dict[str, float] = {}
    for g in range(n_groups):
        values = [
            item[str(g)] for item in group_means if str(g) in item
        ]
        averaged_means[str(g)] = float(np.mean(values)) if values else None
    monotonic_periods = [
        1 for means in group_means
        if all(str(i) in means and str(i + 1) in means for i in range(n_groups - 1))
        and all(
            means[str(i)] < means[str(i + 1)]
            for i in range(n_groups - 1)
        )
    ]
    monotonic_share = (
        len(monotonic_periods) / len(group_means) if group_means else None
    )
    overall_ordered = [averaged_means.get(str(i)) for i in range(n_groups)]
    if any(value is None for value in overall_ordered):
        overall_monotonic = "insufficient"
    elif all(overall_ordered[i] < overall_ordered[i + 1] for i in range(n_groups - 1)):
        overall_monotonic = "ascending"
    elif all(overall_ordered[i] > overall_ordered[i + 1] for i in range(n_groups - 1)):
        overall_monotonic = "descending"
    else:
        overall_monotonic = "mixed"

    status = "ok" if n_periods >= min_periods else "not_evaluable"
    if status == "ok":
        icir_text = f"{icir_value:.3f}" if icir_value is not None else "n/a"
        conclusion = (
            f"IC均值 {ic_mean:+.4f}, ICIR {icir_text} (n={n_periods}); "
            "描述性结果, 未设 IC/收益门槛"
        )
    else:
        conclusion = f"样本期数不足 ({n_periods} < {min_periods}), 不可评估"

    summary = {
        "factor": factor_id,
        "version": factor_version,
        "direction": direction,
        "split": split,
        "split_start": str(split_start),
        "split_end": str(split_end),
        "horizon": horizon,
        "price_version": price_version,
        "label": "total_return (tr_index, close-to-close)",
        "n_decisions": panel["date"].n_unique(),
        "n_periods": n_periods,
        "avg_cross_section": float(timeseries["n"].mean()),
        "ic_mean": ic_mean,
        "ic_std": ic_std,
        "icir": icir_value,
        "positive_rate": positive_rate,
        "group_periods": len(group_means),
        "group_means": averaged_means,
        "monotonic_period_share": monotonic_share,
        "overall_monotonic": overall_monotonic,
        "max_label_end": str(max_label_end),
        "status": status,
        "conclusion": conclusion,
        "notes": [
            "仅开发/验证段; 标签结束日 ≤ 段结束日 (未使用测试集)",
            "ICIR 不年化; 分组默认 3 组、有效 N≥9",
            "结论允许无效/证据不足, 不以 IC 门槛淘汰",
        ],
    }
    return {"summary": summary, "timeseries": timeseries}
