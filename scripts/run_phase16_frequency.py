"""P1.6-M3 频率/buffer 全网格 CLI.

因子策略（F1/F2/F5/合成分）× 日/周/月 × 0/2pp/5pp buffer；
A 月度 + ATR 开 × 0/2pp/5pp buffer（风险退出优先测试臂）。
T+1 开盘、同成本、同现金；全网格报告，不选最优。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import polars as pl  # noqa: E402
import yaml  # noqa: E402

from backtest.metrics import performance_summary  # noqa: E402
from backtest.portfolio_compare import (  # noqa: E402
    build_a_targets,
    build_factor_targets,
    compute_buyable,
    compute_macro_caps,
    month_ends,
    run_custom_strategy,
)
from data_pipeline.duckdb_manager import DuckDBManager  # noqa: E402
from factor_engineering.factors import (  # noqa: E402
    low_vol_20,
    momentum_12_1,
    short_reversal_5,
)

SCORE_START = date(2020, 1, 2)
SCORE_END = date(2024, 12, 31)
DATA_START = date(2019, 1, 2)
FACTOR_FUNCS = {
    "F1": momentum_12_1,
    "F2": low_vol_20,
    "F5": short_reversal_5,
}
OUT_ROOT = PROJECT_ROOT / "data" / "backtests" / "phase16" / "frequency"


def _settings() -> dict:
    return yaml.safe_load(
        (PROJECT_ROOT / "config" / "settings.yaml").read_text(encoding="utf-8")
    )


def _registry() -> dict:
    return yaml.safe_load(
        (PROJECT_ROOT / "config" / "factor_registry.yaml").read_text(encoding="utf-8")
    )


def _params(spec: dict, func) -> dict:
    import inspect

    accepted = set(inspect.signature(func).parameters)
    return {
        key: value for key, value in (spec.get("params") or {}).items()
        if key in accepted and key != "values"
    }


def _sim_inputs(db, settings: dict):
    universe = [
        etf for group in settings.get("universe", {}).values()
        if isinstance(group, list) for etf in group
    ]
    symbols = [str(etf["symbol"]) for etf in universe]
    settlement = {
        str(etf["symbol"]): str(etf.get("settlement", "T+1"))
        for etf in universe
    }
    ohlcv = db.get_ohlcv(symbols=symbols).filter(
        (pl.col("date") >= DATA_START) & (pl.col("date") <= SCORE_END)
    )
    metadata = db.get_etf_metadata(symbols=symbols)
    calendar = sorted(ohlcv["date"].unique().to_list())
    all_dates = month_ends(calendar, DATA_START, SCORE_END)
    prior = [day for day in all_dates if day <= SCORE_START]
    signal_start = max(prior) if prior else all_dates[0]
    return ohlcv, settlement, calendar, signal_start, metadata


def _weekly_last(calendar: list[date], start: date) -> list[date]:
    result: list[date] = []
    current_key = None
    for day in calendar:
        if day < start:
            continue
        key = day.isocalendar()[:2]
        if key != current_key:
            current_key = key
            result.append(day)
        else:
            result[-1] = day
    return result


def _targets(
    strategy: str, dates: list[date], buyable: dict[date, set[str]],
    prices: dict[str, pl.DataFrame], registry: dict,
) -> pl.DataFrame:
    if strategy == "COMPOSITE":
        return _composite_targets(dates, buyable, prices, registry)
    factor_id = strategy.split("_")[0]
    spec = registry["factors"][factor_id]
    params = _params(spec, FACTOR_FUNCS[factor_id])
    return build_factor_targets(
        prices, FACTOR_FUNCS[factor_id], params, str(spec["direction"]),
        dates, buyable, top_n=5,
    )


def _composite_targets(
    dates: list[date], buyable: dict[date, set[str]],
    prices: dict[str, pl.DataFrame], registry: dict,
) -> pl.DataFrame:
    maps: dict[str, dict[str, dict[date, float]]] = {}
    for factor_id, func in FACTOR_FUNCS.items():
        spec = registry["factors"][factor_id]
        params = _params(spec, func)
        sign = 1.0 if str(spec["direction"]) == "正向" else -1.0
        maps[factor_id] = {}
        for symbol, frame in prices.items():
            ordered = frame.sort("date")
            values = func(ordered["tr_index"], **params).to_list()
            maps[factor_id][symbol] = {
                day: (None if value is None else float(value) * sign)
                for day, value in zip(
                    ordered["date"].to_list(), values, strict=True,
                )
            }
    rows: list[dict] = []
    for day in dates:
        # 每个因子先转截面百分位 rank，再对可用因子取平均
        factor_rank: dict[str, dict[str, float]] = {}
        for factor_id, mapping in maps.items():
            scores = {
                symbol: mapping[symbol][day]
                for symbol in buyable[day]
                if mapping.get(symbol, {}).get(day) is not None
                and math.isfinite(mapping[symbol][day])
            }
            if len(scores) < 2:
                continue
            frame = pl.DataFrame({
                "symbol": list(scores),
                "score": list(scores.values()),
            })
            frame = frame.with_columns(
                (pl.col("score").rank(method="average") - 1.0)
                .truediv(len(scores) - 1.0)
                .alias("rank"),
            )
            factor_rank[factor_id] = dict(zip(
                frame["symbol"].to_list(), frame["rank"].to_list(), strict=True,
            ))
        composite: dict[str, float] = {}
        for symbol in buyable[day]:
            values = [
                factor_rank[fid][symbol]
                for fid in ("F1", "F2", "F5")
                if symbol in factor_rank.get(fid, {})
            ]
            if len(values) >= 2:
                composite[symbol] = sum(values) / len(values)
        ranked = sorted(composite.items(), key=lambda item: item[1], reverse=True)[:5]
        if not ranked:
            continue
        weight = 1.0 / len(ranked)
        rows.extend(
            {"date": day, "symbol": symbol, "weight": weight}
            for symbol, _ in ranked
        )
    return pl.DataFrame(
        rows,
        schema={"date": pl.Date, "symbol": pl.Utf8, "weight": pl.Float64},
    )


def _run(
    strategy: str, frequency: str, buffer_band: float,
    ohlcv: pl.DataFrame, settlement: dict[str, str],
    signal_start: date, targets: pl.DataFrame, settings: dict,
    *, stateful_atr: bool,
) -> dict:
    sim_ohlcv = ohlcv.filter(pl.col("date") >= signal_start)
    result = run_custom_strategy(
        sim_ohlcv, targets, settings, settlement,
        stateful_atr=stateful_atr, buffer_band=buffer_band,
    )
    nav = result.nav.filter(pl.col("date") >= SCORE_START)
    trades = [t for t in result.trades if t.trade_date >= SCORE_START]
    summary = performance_summary(
        nav, nav_col="total_nav",
        risk_free_rate=0.0,
        fees=float(result.metrics["total_cost"]),
        traded_amount=sum(float(t.amount) for t in trades),
        trades=trades,
        calendar=nav["date"].to_list(),
    )
    return {
        "strategy": strategy,
        "frequency": frequency,
        "buffer_band": buffer_band,
        **{key: summary[key] for key in (
            "n_days", "annual_return", "annual_vol", "sharpe",
            "max_drawdown", "calmar", "turnover", "holding_period_days",
            "final_nav",
        )},
        "fees": float(result.metrics["total_cost"]),
        "trades": len(trades),
    }


def _write(payload: list[dict], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    refs = {
        (item["strategy"], item["frequency"], item["buffer_band"]): item
        for item in payload
        if item["frequency"] == "monthly" and item["buffer_band"] == 0.0
    }
    for item in payload:
        ref = refs.get((item["strategy"], "monthly", 0.0))
        item["annual_delta_vs_monthly"] = (
            item["annual_return"] - ref["annual_return"]
            if ref and item["annual_return"] is not None
            and ref["annual_return"] is not None else None
        )
    (out_dir / "summary.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    lines = [
        "# P1.6-M3 日/周/月调仓与 buffer 全网格", "",
        "期间 2020-01-02–2024-12-31；T+1 开盘；同成本/现金；"
        "因子臂 ATR 关；A 月度 + ATR 开。全网格报告，不选最优。", "",
        "| 策略 | 频率 | buffer | 年化 | Δ年化 vs 月频0 | 波动 | Sharpe | "
        "MDD | Calmar | 换手 | 费用 | 期末净值 |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | "
        "---: | ---: | ---: |",
    ]
    for item in payload:
        delta = item.get("annual_delta_vs_monthly")
        lines.append(
            f"| {item['strategy']} | {item['frequency']} | "
            f"{item['buffer_band']:.0%} | {item['annual_return']:.2%} | "
            f"{delta:+.2%} | {item['annual_vol']:.2%} | {item['sharpe']:.3f} | "
            f"{item['max_drawdown']:.2%} | {item['calmar']:.3f} | "
            f"{item['turnover']:.2f} | {item['fees']:,.2f} | "
            f"{item['final_nav']:,.2f} |"
            if delta is not None else
            f"| {item['strategy']} | {item['frequency']} | "
            f"{item['buffer_band']:.0%} | {item['annual_return']:.2%} | — | "
            f"{item['annual_vol']:.2%} | {item['sharpe']:.3f} | "
            f"{item['max_drawdown']:.2%} | {item['calmar']:.3f} | "
            f"{item['turnover']:.2f} | {item['fees']:,.2f} | "
            f"{item['final_nav']:,.2f} |"
        )
    (out_dir / "summary.md").write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="P1.6-M3 频率/buffer")
    parser.add_argument("--out", default=None)
    parser.add_argument("--db", default=None)
    args = parser.parse_args()

    settings = _settings()
    registry = _registry()
    db_path = args.db or str(PROJECT_ROOT / settings["storage"]["db_path"])
    db = DuckDBManager(db_path)
    try:
        ohlcv, settlement, calendar, signal_start, metadata = _sim_inputs(db, settings)
        monthly = [
            day for day in month_ends(calendar, DATA_START, SCORE_END)
            if day >= signal_start
        ]
        weekly = _weekly_last(calendar, signal_start)
        daily = [day for day in calendar if day >= signal_start]
        frequency_dates = {
            "daily": daily,
            "weekly": weekly,
            "monthly": monthly,
        }
        buyable = {
            freq: compute_buyable(ohlcv, metadata, settings, dates)
            for freq, dates in frequency_dates.items()
        }
        prices = {
            path.stem: pl.read_parquet(path)
            for path in sorted(
                (PROJECT_ROOT / "data" / "cleaned" / "research_prices")
                .glob("*.parquet")
            )
        }
        factor_strategies = ("F1_TOP5", "F2_TOP5", "F5_TOP5", "COMPOSITE")
        results: list[dict] = []
        for strategy in factor_strategies:
            for frequency in ("daily", "weekly", "monthly"):
                targets = _targets(
                    strategy, frequency_dates[frequency],
                    buyable[frequency], prices, registry,
                )
                for buffer_band in (0.0, 0.02, 0.05):
                    results.append(_run(
                        strategy, frequency, buffer_band,
                        ohlcv, settlement, signal_start, targets, settings,
                        stateful_atr=False,
                    ))
        caps = compute_macro_caps(ohlcv, settings, monthly)
        a_targets = build_a_targets(
            ohlcv, settings, monthly, buyable["monthly"], caps,
            use_macro=True, weight_method="inverse_volatility",
        )
        for buffer_band in (0.0, 0.02, 0.05):
            results.append(_run(
                "A", "monthly", buffer_band,
                ohlcv, settlement, signal_start, a_targets, settings,
                stateful_atr=True,
            ))
    finally:
        db.close()

    out_dir = Path(args.out) if args.out else OUT_ROOT
    _write(results, out_dir)
    print(f"frequency: {out_dir} ({len(results)} runs)")


if __name__ == "__main__":
    main()
