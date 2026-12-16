"""P1.6-M6 独立复核 CLI.

覆盖（预注册）:
  - F1–F5 因子值全历史（19 标的）；
  - M1 五份 NAV 报告的年化/波动/Sharpe/MDD/Calmar；
  - 频率代表格：F1 日频0、F2 周频2pp、F5 月频5pp、A 月频5pp（NAV/费用回放）；
  - 滚动 2023 折 F5 月频（NAV/费用回放）；
  - 成本 k 缩放、break-even 合成函数、成本报告与 M1 一致性。

只读；不写 experiments/账户；报告 data/backtests/phase16/verify/。
"""

# ruff: noqa: E402

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

import numpy as np
import polars as pl
import run_phase16_cost as cost
import run_phase16_frequency as frequency
import run_phase16_rolling as rolling
import yaml

from backtest.independent_verify import (
    annual_return_np,
    annual_vol_np,
    calmar_np,
    compare_series,
    low_vol_20,
    ma_trend_200,
    max_drawdown_np,
    momentum_12_1,
    replay_custom_nav,
    sharpe_np,
    short_reversal_5,
    spearman_ic,
    vol_adjusted_momentum_60,
)
from backtest.portfolio_compare import (
    build_a_targets,
    compute_macro_caps,
    month_ends,
    run_custom_strategy,
)
from factor_engineering.evaluator import (
    DEFAULT_GROUPS,
    DEFAULT_HORIZON,
    DEFAULT_MIN_SYMBOLS,
    build_factor_panel,
    evaluate_panel,
    month_end_decisions,
)
from factor_engineering.factors import (
    low_vol_20 as main_low_vol,
)
from factor_engineering.factors import (
    ma_trend_200 as main_ma_trend,
)
from factor_engineering.factors import (
    momentum_12_1 as main_momentum,
)
from factor_engineering.factors import (
    short_reversal_5 as main_reversal,
)
from factor_engineering.factors import (
    vol_adjusted_momentum_60 as main_f3,
)

MAIN = {
    "F1": main_momentum,
    "F2": main_low_vol,
    "F3": main_f3,
    "F4": main_ma_trend,
    "F5": main_reversal,
}
INDEP = {
    "F1": momentum_12_1,
    "F2": low_vol_20,
    "F3": vol_adjusted_momentum_60,
    "F4": ma_trend_200,
    "F5": short_reversal_5,
}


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


def _check(
    name: str, result: dict, *, note: str = "",
) -> dict:
    return {
        "check": name,
        "points": result.get("points"),
        "mismatch": result.get("mismatch", result.get("key_mismatch")),
        "max_abs_diff": result.get("max_abs_diff"),
        "atol": result.get("atol"),
        "passed": bool(result.get("passed")),
        "note": note,
    }


def _scalar_check(name: str, main, indep, atol: float) -> dict:
    if main is None and indep is None:
        return {
            "check": name, "points": 1, "mismatch": 0,
            "max_abs_diff": 0.0, "atol": atol, "passed": True,
            "note": "both None",
        }
    if main is None or indep is None:
        return {
            "check": name, "points": 1, "mismatch": 1,
            "max_abs_diff": None, "atol": atol, "passed": False,
            "note": f"main={main} indep={indep}",
        }
    diff = abs(float(main) - float(indep))
    return {
        "check": name, "points": 1,
        "mismatch": 0 if diff <= atol else 1,
        "max_abs_diff": diff, "atol": atol,
        "passed": diff <= atol,
    }


def _factor_checks(registry: dict) -> list[dict]:
    root = PROJECT_ROOT / "data" / "cleaned" / "research_prices"
    prices = {
        path.stem: pl.read_parquet(path)
        for path in sorted(root.glob("*.parquet"))
    }
    checks = []
    for fid, main_func in MAIN.items():
        spec = registry["factors"][fid]
        params = _params(spec, main_func)
        indep_func = INDEP[fid]
        total_points = 0
        total_mismatch = 0
        max_diff = 0.0
        for _symbol, frame in sorted(prices.items()):
            values = frame.sort("date")["tr_index"].to_numpy().astype(float)
            main = main_func(pl.Series(values), **params).to_numpy().astype(float)
            indep = indep_func(values, **params)
            result = compare_series(main, indep, atol=1e-10, rtol=1e-9)
            total_points += result["points"]
            total_mismatch += result["mismatch"] + result["null_mismatch"]
            max_diff = max(max_diff, result["max_abs_diff"])
        checks.append(_check(
            f"factor:{fid}",
            {
                "points": total_points, "mismatch": total_mismatch,
                "max_abs_diff": max_diff, "atol": 1e-10,
                "passed": total_mismatch == 0,
            },
            note=f"{len(prices)} 标的全历史; 参数 {params}",
        ))
    return checks


def _factor_ic_checks(registry: dict) -> list[dict]:
    root = PROJECT_ROOT / "data" / "cleaned" / "research_prices"
    meta = json.loads((root / "_meta.json").read_text(encoding="utf-8"))
    prices = {
        path.stem: pl.read_parquet(path)
        for path in sorted(root.glob("*.parquet"))
    }
    calendar = sorted({
        day for frame in prices.values() for day in frame["date"].to_list()
    })
    splits = {
        "dev": (date(2019, 1, 2), date(2022, 12, 31)),
        "val": (date(2023, 1, 1), date(2024, 12, 31)),
    }
    checks = []
    for fid, main_func in MAIN.items():
        spec = registry["factors"][fid]
        params = _params(spec, main_func)
        for split, (start, end) in splits.items():
            decisions = month_end_decisions(calendar, start, end, DEFAULT_HORIZON)
            panel = build_factor_panel(
                prices, main_func, params,
                decision_dates=decisions, calendar=calendar,
                direction=str(spec["direction"]), horizon=DEFAULT_HORIZON,
            )
            summary = evaluate_panel(
                panel,
                factor_id=fid, factor_version=str(spec["version"]),
                direction=str(spec["direction"]), split=split,
                split_start=start, split_end=end,
                horizon=DEFAULT_HORIZON, price_version=str(meta["version"]),
                n_groups=DEFAULT_GROUPS, min_symbols=DEFAULT_MIN_SYMBOLS,
            )
            main_ics = summary["timeseries"]["ic"].to_list()
            indep_ics = []
            for day in summary["timeseries"]["date"].to_list():
                group = panel.filter(pl.col("date") == day).drop_nulls(
                    ["score", "forward_return"],
                )
                indep_ics.append(
                    spearman_ic(
                        group["score"].to_numpy().astype(float),
                        group["forward_return"].to_numpy().astype(float),
                    ) if group.height >= 2 else None
                )
            result = compare_series(
                np.array([np.nan if v is None else float(v) for v in main_ics]),
                np.array([np.nan if v is None else float(v) for v in indep_ics]),
                atol=1e-10,
            )
            checks.append(_check(
                f"rank_ic:{fid}:{split}", result,
                note=f"n={summary['summary']['n_periods']}",
            ))
    return checks


def _metrics_checks() -> list[dict]:
    checks = []
    root = PROJECT_ROOT / "data" / "backtests" / "phase16" / "metrics"
    for summary_path in sorted(root.glob("*/summary.json")):
        payload = json.loads(summary_path.read_text(encoding="utf-8"))
        summary = payload["summary"]
        nav = pl.read_parquet(summary_path.parent / "nav.parquet")
        column = "total_nav" if "total_nav" in nav.columns else "nav"
        values = nav[column].to_numpy().astype(float)
        fields = {
            "annual_return": annual_return_np(values),
            "annual_vol": annual_vol_np(values),
            "sharpe": sharpe_np(values),
            "max_drawdown": max_drawdown_np(values),
            "calmar": calmar_np(values),
        }
        for field, indep in fields.items():
            checks.append(_scalar_check(
                f"metrics:{payload['strategy']}:{field}",
                summary.get(field), indep, 1e-10,
            ))
    return checks


def _replay_check(
    name: str, result, closes: dict[str, dict[date, float]],
) -> list[dict]:
    replay = replay_custom_nav(
        [
            {
                "trade_date": trade.trade_date, "symbol": trade.symbol,
                "side": trade.side, "shares": trade.shares,
                "amount": trade.amount, "commission": trade.commission,
                "slippage_cost": trade.slippage_cost,
            }
            for trade in result.trades
        ],
        closes,
        result.nav["date"].to_list(),
        initial_cash=result.initial_cash,
    )
    checks = [
        _check(
            f"nav:{name}",
            compare_series(
                result.nav["total_nav"].to_numpy(),
                replay["nav"], atol=0.01,
            ),
            note=f"{result.nav.height} 日; 独立成交回放",
        ),
        _scalar_check(
            f"fees:{name}",
            result.metrics["total_cost"], replay["total_cost"], 0.01,
        ),
    ]
    return checks


def _frequency_checks(settings: dict, registry: dict) -> list[dict]:
    import run_phase16_frequency as freq

    db_import = __import__("data_pipeline.duckdb_manager", fromlist=["DuckDBManager"])
    db = db_import.DuckDBManager(str(PROJECT_ROOT / settings["storage"]["db_path"]))
    checks = []
    try:
        ohlcv, settlement, calendar, signal_start, metadata = freq._sim_inputs(
            db, settings,
        )
        closes: dict[str, dict[date, float]] = {}
        for row in ohlcv.iter_rows(named=True):
            closes.setdefault(str(row["symbol"]), {})[row["date"]] = float(row["close"])
        monthly = [
            day for day in month_ends(calendar, frequency.DATA_START, frequency.SCORE_END)
            if day >= signal_start
        ]
        weekly = freq._weekly_last(calendar, signal_start)
        daily = [day for day in calendar if day >= signal_start]
        dates_by_freq = {"daily": daily, "weekly": weekly, "monthly": monthly}
        buyable = {
            name: frequency.compute_buyable(ohlcv, metadata, settings, dates)
            for name, dates in dates_by_freq.items()
        }
        prices = {
            path.stem: pl.read_parquet(path)
            for path in sorted(
                (PROJECT_ROOT / "data" / "cleaned" / "research_prices")
                .glob("*.parquet")
            )
        }
        cases = (
            ("F1_TOP5", "daily", 0.0),
            ("F2_TOP5", "weekly", 0.02),
            ("F5_TOP5", "monthly", 0.05),
        )
        for strategy, freq_name, band in cases:
            targets = freq._targets(
                strategy, dates_by_freq[freq_name],
                buyable[freq_name], prices, registry,
            )
            result = run_custom_strategy(
                ohlcv.filter(pl.col("date") >= signal_start),
                targets, settings, settlement,
                stateful_atr=False, buffer_band=band,
            )
            checks.extend(_replay_check(
                f"freq:{strategy}:{freq_name}:{band:.0%}", result, closes,
            ))
        caps = compute_macro_caps(ohlcv, settings, monthly)
        a_targets = build_a_targets(
            ohlcv, settings, monthly, buyable["monthly"], caps,
            use_macro=True, weight_method="inverse_volatility",
        )
        a_result = run_custom_strategy(
            ohlcv.filter(pl.col("date") >= signal_start),
            a_targets, settings, settlement,
            stateful_atr=True, buffer_band=0.05,
        )
        checks.extend(_replay_check("freq:A:monthly:5%", a_result, closes))
    finally:
        db.close()
    return checks


def _rolling_check(settings: dict, registry: dict) -> list[dict]:
    db_import = __import__("data_pipeline.duckdb_manager", fromlist=["DuckDBManager"])
    db = db_import.DuckDBManager(str(PROJECT_ROOT / settings["storage"]["db_path"]))
    try:
        ohlcv, settlement, calendar, metadata = rolling._sim_inputs(db, settings)
        fold = rolling.folds()[1]  # 2023
        signal_start = rolling._signal_start(
            calendar, fold["train_start"], fold["test_start"],
        )
        dates = [
            day for day in month_ends(calendar, fold["train_start"], fold["test_end"])
            if day >= signal_start
        ]
        buyable = frequency.compute_buyable(ohlcv, metadata, settings, dates)
        prices = {
            path.stem: pl.read_parquet(path)
            for path in sorted(
                (PROJECT_ROOT / "data" / "cleaned" / "research_prices")
                .glob("*.parquet")
            )
        }
        targets = rolling._targets(
            "F5_TOP5", dates, buyable, prices, registry,
        )
        result = run_custom_strategy(
            ohlcv.filter(
                (pl.col("date") >= signal_start)
                & (pl.col("date") <= fold["test_end"]),
            ),
            targets, settings, settlement, stateful_atr=False,
        )
        closes: dict[str, dict[date, float]] = {}
        for row in ohlcv.iter_rows(named=True):
            closes.setdefault(str(row["symbol"]), {})[row["date"]] = float(row["close"])
        return _replay_check("rolling:2023:F5", result, closes)
    finally:
        db.close()


def _cost_checks(settings: dict) -> list[dict]:
    checks = []
    for k in (0.0, 1.0, 2.0):
        scaled = cost.cost_settings_at_k(settings, k)
        for field in cost.COST_FIELDS:
            expected = float(settings["trading_cost"].get(field, 0.0)) * k
            checks.append(_scalar_check(
                f"cost:{k:g}:{field}",
                scaled["trading_cost"][field], expected, 1e-12,
            ))
    root = cost.find_break_even(lambda k: 1.0 - k)
    checks.append(_check(
        "break_even:synthetic_single",
        {
            "points": 1,
            "mismatch": 0 if root["status"] == "solved"
            and abs(root["roots"][0] - 1.0) <= 1e-3 else 1,
            "max_abs_diff": abs(root["roots"][0] - 1.0)
            if root["roots"] else None,
            "atol": 1e-3,
            "passed": root["status"] == "solved"
            and bool(root["roots"])
            and abs(root["roots"][0] - 1.0) <= 1e-3,
        },
    ))
    return checks


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="P1.6-M6 独立复核")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    settings = _settings()
    registry = _registry()
    checks = []
    checks.extend(_factor_checks(registry))
    checks.extend(_factor_ic_checks(registry))
    checks.extend(_metrics_checks())
    checks.extend(_frequency_checks(settings, registry))
    checks.extend(_rolling_check(settings, registry))
    checks.extend(_cost_checks(settings))

    payload = {
        "checks": checks,
        "all_passed": all(item["passed"] for item in checks),
        "coverage": (
            "F1–F5 全历史；M1 五份 NAV 指标；频率 F1 daily0/F2 weekly2/"
            "F5 monthly5/A monthly5；滚动 2023 F5；成本 k 缩放与 break-even 合成"
        ),
        "tolerances": {
            "factor_atol": 1e-10, "factor_rtol": 1e-9,
            "metrics": 1e-10, "nav": 0.01, "fees": 0.01,
            "cost": 1e-12, "break_even": 1e-3,
        },
    }
    out_dir = Path(args.out) if args.out else (
        PROJECT_ROOT / "data" / "backtests" / "phase16" / "verify"
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "summary.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    lines = [
        "# P1.6-M6 独立复核", "",
        f"覆盖：{payload['coverage']}", "",
        "| 检查 | 点数 | 不一致 | 最大差 | 容差 | 结果 |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for item in checks:
        lines.append(
            f"| {item['check']} | {item.get('points')} | "
            f"{item.get('mismatch')} | {item.get('max_abs_diff')} | "
            f"{item.get('atol')} | {'PASS' if item['passed'] else 'FAIL'} |"
        )
    lines.extend([
        "", f"**{len(checks)} 项；"
        f"{'全部通过' if payload['all_passed'] else '存在失败'}。**",
    ])
    (out_dir / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"verify: {out_dir} checks={len(checks)} "
          f"passed={payload['all_passed']}")
    if not payload["all_passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
