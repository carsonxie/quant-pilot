"""P1.6-M4 滚动稳定性 CLI（固定参数，无拟合）.

折：3 年训练/1 年测试、步长 1 年；2022/2023/2024 三折；
2025–2026.09 只作“已观察”单独披露，不称干净 OOS。
F1–F5 + 合成分；月度调仓、T+1、同成本；全折报告、不选最优。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

import polars as pl  # noqa: E402
import run_phase16_frequency as frequency  # noqa: E402
import yaml  # noqa: E402

from backtest.metrics import performance_summary  # noqa: E402
from backtest.portfolio_compare import (  # noqa: E402
    build_factor_targets,
    compute_buyable,
    month_ends,
    run_custom_strategy,
)
from data_pipeline.duckdb_manager import DuckDBManager  # noqa: E402
from factor_engineering.evaluator import (  # noqa: E402
    DEFAULT_GROUPS,
    DEFAULT_HORIZON,
    DEFAULT_MIN_SYMBOLS,
    build_factor_panel,
    evaluate_panel,
    month_end_decisions,
)
from factor_engineering.factors import (  # noqa: E402
    low_vol_20,
    ma_trend_200,
    momentum_12_1,
    short_reversal_5,
    vol_adjusted_momentum_60,
)

DATA_START = date(2019, 1, 2)
DATA_END = date(2026, 9, 29)
FACTOR_FUNCS = {
    "F1": momentum_12_1,
    "F2": low_vol_20,
    "F3": vol_adjusted_momentum_60,
    "F4": ma_trend_200,
    "F5": short_reversal_5,
}
STRATEGIES = ("F1_TOP5", "F2_TOP5", "F3_TOP5", "F4_TOP5", "F5_TOP5", "COMPOSITE")
OUT_ROOT = PROJECT_ROOT / "data" / "backtests" / "phase16" / "rolling"


def _settings() -> dict:
    return yaml.safe_load(
        (PROJECT_ROOT / "config" / "settings.yaml").read_text(encoding="utf-8")
    )


def _registry() -> dict:
    return yaml.safe_load(
        (PROJECT_ROOT / "config" / "factor_registry.yaml").read_text(encoding="utf-8")
    )


def folds() -> list[dict]:
    return [
        {"name": "2022", "train_start": date(2019, 1, 2),
         "test_start": date(2022, 1, 1), "test_end": date(2022, 12, 31)},
        {"name": "2023", "train_start": date(2020, 1, 2),
         "test_start": date(2023, 1, 1), "test_end": date(2023, 12, 31)},
        {"name": "2024", "train_start": date(2021, 1, 2),
         "test_start": date(2024, 1, 1), "test_end": date(2024, 12, 31)},
    ]


def observed_fold() -> dict:
    return {
        "name": "2025-2026_observed",
        "train_start": date(2022, 1, 2),
        "test_start": date(2025, 1, 1),
        "test_end": DATA_END,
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
        (pl.col("date") >= DATA_START) & (pl.col("date") <= DATA_END)
    )
    metadata = db.get_etf_metadata(symbols=symbols)
    calendar = sorted(ohlcv["date"].unique().to_list())
    return ohlcv, settlement, calendar, metadata


def _signal_start(calendar: list[date], train_start: date, test_start: date) -> date:
    dates = month_ends(calendar, train_start, test_start)
    prior = [day for day in dates if day < test_start]
    if not prior:
        prior = [day for day in dates if day <= test_start]
    return max(prior) if prior else dates[0]


def _targets(
    strategy: str, dates: list[date], buyable: dict[date, set[str]],
    prices: dict[str, pl.DataFrame], registry: dict,
) -> pl.DataFrame:
    if strategy in ("F1_TOP5", "F2_TOP5", "F5_TOP5", "COMPOSITE"):
        return frequency._targets(strategy, dates, buyable, prices, registry)
    factor_id = strategy.split("_")[0]
    spec = registry["factors"][factor_id]
    params = frequency._params(spec, FACTOR_FUNCS[factor_id])
    return build_factor_targets(
        prices, FACTOR_FUNCS[factor_id], params, str(spec["direction"]),
        dates, buyable, top_n=5,
    )


def _run_fold(
    db, settings: dict, registry: dict, prices: dict[str, pl.DataFrame],
    ohlcv: pl.DataFrame, settlement: dict[str, str], calendar: list[date],
    metadata, fold: dict, price_version: str,
) -> dict:
    signal_start = _signal_start(calendar, fold["train_start"], fold["test_start"])
    dates = [
        day for day in month_ends(calendar, fold["train_start"], fold["test_end"])
        if day >= signal_start
    ]
    buyable = compute_buyable(ohlcv, metadata, settings, dates)
    sim_ohlcv = ohlcv.filter(
        (pl.col("date") >= signal_start) & (pl.col("date") <= fold["test_end"]),
    )
    strategy_results = []
    for strategy in STRATEGIES:
        targets = _targets(strategy, dates, buyable, prices, registry)
        result = run_custom_strategy(
            sim_ohlcv, targets, settings, settlement, stateful_atr=False,
        )
        nav = result.nav.filter(pl.col("date") >= fold["test_start"])
        trades = [
            trade for trade in result.trades
            if trade.trade_date >= fold["test_start"]
        ]
        metrics = performance_summary(
            nav, nav_col="total_nav",
            fees=float(result.metrics["total_cost"]),
            traded_amount=sum(float(trade.amount) for trade in trades),
            trades=trades,
            calendar=nav["date"].to_list(),
        )
        strategy_results.append({
            "strategy": strategy,
            "annual_return": metrics["annual_return"],
            "annual_vol": metrics["annual_vol"],
            "sharpe": metrics["sharpe"],
            "max_drawdown": metrics["max_drawdown"],
            "calmar": metrics["calmar"],
            "turnover": metrics["turnover"],
            "fees": metrics["fees"],
            "final_nav": metrics["final_nav"],
        })

    factor_ics = []
    decisions = month_end_decisions(
        calendar, fold["test_start"], fold["test_end"], DEFAULT_HORIZON,
    )
    for factor_id, func in FACTOR_FUNCS.items():
        spec = registry["factors"][factor_id]
        params = frequency._params(spec, func)
        panel = build_factor_panel(
            prices, func, params,
            decision_dates=decisions, calendar=calendar,
            direction=str(spec["direction"]), horizon=DEFAULT_HORIZON,
        )
        summary = evaluate_panel(
            panel,
            factor_id=factor_id, factor_version=str(spec["version"]),
            direction=str(spec["direction"]), split=fold["name"],
            split_start=fold["test_start"], split_end=fold["test_end"],
            horizon=DEFAULT_HORIZON, price_version=price_version,
            n_groups=DEFAULT_GROUPS, min_symbols=DEFAULT_MIN_SYMBOLS,
        )["summary"]
        factor_ics.append({
            "factor": factor_id,
            "n_periods": summary["n_periods"],
            "ic_mean": summary["ic_mean"],
            "icir": summary["icir"],
            "overall_monotonic": summary["overall_monotonic"],
            "max_label_end": summary.get("max_label_end"),
        })
    return {
        "fold": fold["name"],
        "train_start": str(fold["train_start"]),
        "test_start": str(fold["test_start"]),
        "test_end": str(fold["test_end"]),
        "signal_start": str(signal_start),
        "purge_days": DEFAULT_HORIZON,
        "strategies": strategy_results,
        "factors": factor_ics,
    }


def _dispersion(fold_results: list[dict]) -> list[dict]:
    out = []
    for strategy in STRATEGIES:
        values = [
            item
            for fold in fold_results
            for item in fold["strategies"]
            if item["strategy"] == strategy
        ]
        annual = [item["annual_return"] for item in values if item["annual_return"] is not None]
        sharpe = [item["sharpe"] for item in values if item["sharpe"] is not None]
        if not annual:
            continue
        out.append({
            "strategy": strategy,
            "n_folds": len(annual),
            "annual_mean": sum(annual) / len(annual),
            "annual_std": (
                (sum((x - sum(annual) / len(annual)) ** 2 for x in annual)
                 / (len(annual) - 1)) ** 0.5
                if len(annual) > 1 else None
            ),
            "annual_min": min(annual),
            "annual_max": max(annual),
            "sharpe_mean": sum(sharpe) / len(sharpe) if sharpe else None,
        })
    return out


def _write(payload: dict, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "summary.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    lines = [
        "# P1.6-M4 滚动稳定性（固定参数，无拟合）", "",
        "3 年训练/1 年测试、步长 1 年；2022–2024 三折；"
        "2025–2026 仅“已观察”，不是干净 OOS；全折报告、不选最优。", "",
        "## 折内组合（年化 / Sharpe / MDD / 换手）", "",
        "| 折 | 策略 | 年化 | Sharpe | MDD | 换手 | 费用 |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for fold in payload["folds"]:
        for item in fold["strategies"]:
            lines.append(
                f"| {fold['fold']} | {item['strategy']} | "
                f"{item['annual_return']:.2%} | {item['sharpe']:.3f} | "
                f"{item['max_drawdown']:.2%} | {item['turnover']:.2f} | "
                f"{item['fees']:,.2f} |"
            )
    lines.extend([
        "", "## 折间离散（2022–2024）", "",
        "| 策略 | 折数 | 年化均值 | 年化标准差 | 最小 | 最大 | Sharpe 均值 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for item in payload["dispersion"]:
        lines.append(
            f"| {item['strategy']} | {item['n_folds']} | "
            f"{item['annual_mean']:.2%} | "
            f"{item['annual_std']:.2%} | {item['annual_min']:.2%} | "
            f"{item['annual_max']:.2%} | {item['sharpe_mean']:.3f} |"
        )
    lines.extend([
        "", "## 折内因子 IC", "",
        "| 折 | 因子 | n | RankIC | ICIR | 分组 |",
        "| --- | --- | ---: | ---: | ---: | --- |",
    ])
    for fold in payload["folds"]:
        for item in fold["factors"]:
            lines.append(
                f"| {fold['fold']} | {item['factor']} | {item['n_periods']} | "
                f"{item['ic_mean']:.2%} | {item['icir']:.3f} | "
                f"{item['overall_monotonic']} |"
                if item["ic_mean"] is not None and item["icir"] is not None else
                f"| {fold['fold']} | {item['factor']} | {item['n_periods']} | "
                f"— | — | {item['overall_monotonic']} |"
            )
    lines.extend([
        "", "## 2025–2026 已观察（非干净 OOS；不据此宣称有效）", "",
        "| 策略 | 年化 | Sharpe | MDD | 换手 |",
        "| --- | ---: | ---: | ---: | ---: |",
    ])
    for item in payload["observed"]["strategies"]:
        lines.append(
            f"| {item['strategy']} | {item['annual_return']:.2%} | "
            f"{item['sharpe']:.3f} | {item['max_drawdown']:.2%} | "
            f"{item['turnover']:.2f} |"
        )
    (out_dir / "summary.md").write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="P1.6-M4 滚动稳定性")
    parser.add_argument("--out", default=None)
    parser.add_argument("--db", default=None)
    args = parser.parse_args()

    settings = _settings()
    registry = _registry()
    db_path = args.db or str(PROJECT_ROOT / settings["storage"]["db_path"])
    db = DuckDBManager(db_path)
    try:
        ohlcv, settlement, calendar, metadata = _sim_inputs(db, settings)
        prices = {
            path.stem: pl.read_parquet(path)
            for path in sorted(
                (PROJECT_ROOT / "data" / "cleaned" / "research_prices")
                .glob("*.parquet")
            )
        }
        meta = json.loads(
            (PROJECT_ROOT / "data" / "cleaned" / "research_prices" / "_meta.json")
            .read_text(encoding="utf-8")
        )
        price_version = str(meta["version"])
        fold_results = [
            _run_fold(
                db, settings, registry, prices, ohlcv, settlement,
                calendar, metadata, fold, price_version,
            )
            for fold in folds()
        ]
        observed = _run_fold(
            db, settings, registry, prices, ohlcv, settlement,
            calendar, metadata, observed_fold(), price_version,
        )
    finally:
        db.close()

    payload = {
        "folds": fold_results,
        "observed": observed,
        "dispersion": _dispersion(fold_results),
        "price_version": price_version,
        "note": (
            "固定参数、无拟合；训练窗仅预热/上下文；purge=21 日；"
            "2025–2026 已观察，不是干净 OOS；不选最优折/参数。"
        ),
    }
    out_dir = Path(args.out) if args.out else OUT_ROOT
    _write(payload, out_dir)
    print(f"rolling: {out_dir}")


if __name__ == "__main__":
    main()
