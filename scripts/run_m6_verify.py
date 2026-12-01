"""P1-M6 独立验证 CLI.

逐点/逐事件核对:
  1. 因子值: 主实现 vs 纯 numpy 独立重算 (F1/F2, 全历史);
  2. RankIC/ICIR: 主评估器 vs 独立 Spearman (dev/val/test);
  3. Top-N 目标权重: 主构造 vs 独立排序;
  4. 组合净值/费用: 主引擎 vs 独立成交回放 (A/F2_TOP5/B0/B1)。

默认只读真实库, 不写 experiments/账户; 报告写 data/backtests/m6/。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import numpy as np  # noqa: E402
import polars as pl  # noqa: E402
import yaml  # noqa: E402

from backtest.independent_verify import (  # noqa: E402
    compare_series,
    compare_targets,
    low_vol_20,
    momentum_12_1,
    replay_baseline_nav,
    replay_custom_nav,
    spearman_ic,
    summarize_ic,
)
from backtest.portfolio_compare import (  # noqa: E402
    build_a_targets,
    build_factor_targets,
    compute_buyable,
    compute_macro_caps,
    month_ends,
    run_baseline_strategy,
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
from factor_engineering.factors import low_vol_20 as main_low_vol  # noqa: E402
from factor_engineering.factors import momentum_12_1 as main_momentum  # noqa: E402

M6_DIR = PROJECT_ROOT / "data" / "backtests" / "m6"
FACTOR_FUNCS = {"F1": main_momentum, "F2": main_low_vol}
INDEP_FUNCS = {"F1": momentum_12_1, "F2": low_vol_20}
SPLITS = {
    "dev": (date(2019, 1, 2), date(2022, 12, 31)),
    "val": (date(2023, 1, 1), date(2024, 12, 31)),
    "test": (date(2025, 1, 1), date(2026, 9, 29)),
}
SCORE_START = date(2020, 1, 2)
SCORE_END = date(2024, 12, 31)
DATA_START = date(2019, 1, 2)
TOL = {
    "factor_atol": 1e-10,
    "factor_rtol": 1e-9,
    "ic_atol": 1e-10,
    "weights_atol": 1e-12,
    "nav_atol": 0.01,
    "fees_atol": 0.01,
}


def _settings() -> dict:
    return yaml.safe_load(
        (PROJECT_ROOT / "config" / "settings.yaml").read_text(encoding="utf-8")
    )


def _registry() -> dict:
    return yaml.safe_load(
        (PROJECT_ROOT / "config" / "factor_registry.yaml").read_text(encoding="utf-8")
    )


def _load_prices() -> tuple[dict[str, pl.DataFrame], list[date], str]:
    root = PROJECT_ROOT / "data" / "cleaned" / "research_prices"
    meta = json.loads((root / "_meta.json").read_text(encoding="utf-8"))
    prices = {
        path.stem: pl.read_parquet(path)
        for path in sorted(root.glob("*.parquet"))
    }
    calendar = sorted({
        day for frame in prices.values() for day in frame["date"].to_list()
    })
    return prices, calendar, str(meta["version"])


def _params(spec: dict, func) -> dict:
    import inspect

    accepted = set(inspect.signature(func).parameters)
    return {
        key: value for key, value in (spec.get("params") or {}).items()
        if key in accepted and key != "values"
    }


def _git_info() -> dict:
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=PROJECT_ROOT, text=True,
        ).strip()
        dirty = bool(subprocess.check_output(
            ["git", "status", "--porcelain"],
            cwd=PROJECT_ROOT, text=True,
        ).strip())
    except (OSError, subprocess.CalledProcessError):
        return {"commit": "unknown", "dirty": True}
    return {"commit": commit, "dirty": dirty}


def _code_hash() -> str:
    digest = hashlib.sha256()
    for rel in (
        "src/backtest/independent_verify.py",
        "src/backtest/portfolio_compare.py",
        "src/backtest/custom_loop.py",
        "src/backtest/baseline.py",
        "src/factor_engineering/evaluator.py",
        "src/factor_engineering/factors.py",
    ):
        digest.update((PROJECT_ROOT / rel).read_bytes())
    return digest.hexdigest()


def _check(
    name: str, result: dict, *, note: str = "",
) -> dict:
    return {
        "check": name,
        "points": result.get("points"),
        "compared": result.get("compared"),
        "null_mismatch": result.get("null_mismatch"),
        "mismatch": result.get("mismatch", result.get("key_mismatch")),
        "max_abs_diff": result.get("max_abs_diff"),
        "atol": result.get("atol"),
        "rtol": result.get("rtol"),
        "passed": bool(result.get("passed")),
        "note": note,
    }


def verify_factor_values(
    prices: dict[str, pl.DataFrame], registry: dict,
) -> list[dict]:
    checks = []
    for factor_id, func in FACTOR_FUNCS.items():
        spec = registry["factors"][factor_id]
        params = _params(spec, func)
        indep_func = INDEP_FUNCS[factor_id]
        total_points = 0
        total_compared = 0
        total_null = 0
        total_mismatch = 0
        max_abs = 0.0
        for _symbol, frame in sorted(prices.items()):
            values = frame.sort("date")["tr_index"].to_numpy().astype(float)
            main = func(pl.Series(values), **params).to_numpy().astype(float)
            indep = indep_func(values, **params)
            result = compare_series(
                main, indep,
                atol=TOL["factor_atol"], rtol=TOL["factor_rtol"],
            )
            total_points += result["points"]
            total_compared += result["compared"]
            total_null += result["null_mismatch"]
            total_mismatch += result["mismatch"]
            max_abs = max(max_abs, result["max_abs_diff"])
        checks.append(_check(
            f"factor:{factor_id}",
            {
                "points": total_points,
                "compared": total_compared,
                "null_mismatch": total_null,
                "mismatch": total_mismatch,
                "max_abs_diff": max_abs,
                "atol": TOL["factor_atol"],
                "rtol": TOL["factor_rtol"],
                "passed": total_null == 0 and total_mismatch == 0,
            },
            note=f"{len(prices)} 标的全历史; 参数 {params}",
        ))
    return checks


def verify_rank_ic(
    prices: dict[str, pl.DataFrame],
    calendar: list[date],
    registry: dict,
    price_version: str,
) -> list[dict]:
    checks = []
    for factor_id, func in FACTOR_FUNCS.items():
        spec = registry["factors"][factor_id]
        params = _params(spec, func)
        for split, (start, end) in SPLITS.items():
            decisions = month_end_decisions(calendar, start, end, DEFAULT_HORIZON)
            panel = build_factor_panel(
                prices, func, params,
                decision_dates=decisions, calendar=calendar,
                direction=str(spec["direction"]), horizon=DEFAULT_HORIZON,
            )
            result = evaluate_panel(
                panel,
                factor_id=factor_id, factor_version=str(spec["version"]),
                direction=str(spec["direction"]), split=split,
                split_start=start, split_end=end,
                horizon=DEFAULT_HORIZON, price_version=price_version,
                n_groups=DEFAULT_GROUPS, min_symbols=DEFAULT_MIN_SYMBOLS,
            )
            timeseries = result["timeseries"]
            main_ics = (
                [None if v is None else float(v) for v in timeseries["ic"].to_list()]
                if not timeseries.is_empty() else []
            )
            indep_ics: list[float | None] = []
            for day in (timeseries["date"].to_list() if not timeseries.is_empty() else []):
                group = panel.filter(pl.col("date") == day).drop_nulls(
                    ["score", "forward_return"],
                )
                indep_ics.append(
                    spearman_ic(
                        group["score"].to_numpy().astype(float),
                        group["forward_return"].to_numpy().astype(float),
                    ) if group.height >= 2 else None
                )
            compare = compare_series(
                np.array([np.nan if v is None else v for v in main_ics]),
                np.array([np.nan if v is None else v for v in indep_ics]),
                atol=TOL["ic_atol"],
            )
            checks.append(_check(
                f"rank_ic:{factor_id}:{split}", compare,
                note=f"n={result['summary']['n_periods']}",
            ))
            summary = result["summary"]
            independent = summarize_ic(indep_ics)
            for field in ("ic_mean", "ic_std", "icir"):
                main_value = summary.get(field)
                indep_value = independent.get(field)
                if main_value is None and indep_value is None:
                    continue
                if main_value is None or indep_value is None:
                    passed = False
                    diff = None
                else:
                    diff = abs(float(main_value) - float(indep_value))
                    passed = diff <= TOL["ic_atol"]
                checks.append({
                    "check": f"rank_ic_summary:{factor_id}:{split}:{field}",
                    "points": 1,
                    "compared": 1,
                    "null_mismatch": None,
                    "mismatch": 0 if passed else 1,
                    "max_abs_diff": diff,
                    "atol": TOL["ic_atol"],
                    "rtol": 0.0,
                    "passed": passed,
                    "note": f"主={main_value}, 独立={indep_value}",
                })
    return checks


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
    dates = [day for day in all_dates if day >= signal_start]
    buyable = compute_buyable(ohlcv, metadata, settings, dates)
    return ohlcv, settlement, dates, buyable, signal_start


def verify_targets(
    prices: dict[str, pl.DataFrame],
    registry: dict,
    ohlcv: pl.DataFrame,
    dates: list[date],
    buyable: dict[date, set[str]],
) -> list[dict]:
    checks = []
    for factor_id, func in FACTOR_FUNCS.items():
        spec = registry["factors"][factor_id]
        params = _params(spec, func)
        main_targets = build_factor_targets(
            prices, func, params, str(spec["direction"]),
            dates, buyable, top_n=5,
        )
        main_map = {
            (row["date"], row["symbol"]): float(row["weight"])
            for row in main_targets.iter_rows(named=True)
        }
        maps: dict[str, dict[date, float]] = {}
        for symbol, frame in prices.items():
            ordered = frame.sort("date")
            maps[symbol] = dict(zip(
                ordered["date"].to_list(),
                INDEP_FUNCS[factor_id](
                    ordered["tr_index"].to_numpy().astype(float), **params,
                ).tolist(),
                strict=True,
            ))
        sign = 1.0 if spec["direction"] == "正向" else -1.0
        indep_map: dict[tuple[date, str], float] = {}
        for day in dates:
            scores = {}
            for symbol in buyable[day]:
                value = maps.get(symbol, {}).get(day)
                if value is None or not np.isfinite(float(value)):
                    continue
                scores[symbol] = float(value) * sign
            ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)[:5]
            if not ranked:
                continue
            weight = 1.0 / len(ranked)
            for symbol, _ in ranked:
                indep_map[(day, symbol)] = weight
        compare = compare_targets(
            main_map, indep_map, atol=TOL["weights_atol"],
        )
        checks.append(_check(
            f"targets:{factor_id}:TOP5", compare,
            note=f"{len(dates)} 个月末; 独立排序取前 5 等权",
        ))
    return checks


def _trade_dicts(result) -> list[dict]:
    return [
        {
            "trade_date": trade.trade_date,
            "symbol": trade.symbol,
            "side": trade.side,
            "shares": trade.shares,
            "price": trade.price,
            "amount": trade.amount,
            "commission": trade.commission,
            "slippage_cost": trade.slippage_cost,
        }
        for trade in result.trades
    ]


def _close_map(ohlcv: pl.DataFrame) -> dict[str, dict[date, float]]:
    closes: dict[str, dict[date, float]] = {}
    for row in ohlcv.iter_rows(named=True):
        closes.setdefault(str(row["symbol"]), {})[row["date"]] = float(row["close"])
    return closes


def _event_dicts(result) -> list[dict]:
    return [
        {
            "event_time": event.event_time,
            "event_type": event.event_type,
            "symbol": event.symbol,
            "side": event.side,
            "shares": event.shares,
            "price": event.price,
            "amount": event.amount,
            "fee": event.fee,
        }
        for event in result.events
    ]


def _nav_check(
    name: str, main_nav: np.ndarray, replay_nav: np.ndarray,
) -> dict:
    return _check(
        f"nav:{name}",
        compare_series(main_nav, replay_nav, atol=TOL["nav_atol"]),
        note=f"{len(main_nav)} 个交易日; 独立成交/事件回放",
    )


def _fee_check(name: str, main_fee: float, replay_fee: float) -> dict:
    diff = abs(float(main_fee) - float(replay_fee))
    return {
        "check": f"fees:{name}",
        "points": 1,
        "compared": 1,
        "null_mismatch": None,
        "mismatch": 0 if diff <= TOL["fees_atol"] else 1,
        "max_abs_diff": diff,
        "atol": TOL["fees_atol"],
        "rtol": 0.0,
        "passed": diff <= TOL["fees_atol"],
        "note": f"主={main_fee:.2f}, 独立={replay_fee:.2f}",
    }


def verify_nav(
    db,
    settings: dict,
    prices: dict[str, pl.DataFrame],
    registry: dict,
    ohlcv: pl.DataFrame,
    settlement: dict[str, str],
    dates: list[date],
    buyable: dict[date, set[str]],
    signal_start: date,
) -> list[dict]:
    checks = []
    closes = _close_map(ohlcv)
    sim_ohlcv = ohlcv.filter(pl.col("date") >= signal_start)

    spec = registry["factors"]["F2"]
    params = _params(spec, main_low_vol)
    f2_targets = build_factor_targets(
        prices, main_low_vol, params, str(spec["direction"]),
        dates, buyable, top_n=5,
    )
    f2_result = run_custom_strategy(
        sim_ohlcv, f2_targets, settings, settlement, stateful_atr=False,
    )
    f2_replay = replay_custom_nav(
        _trade_dicts(f2_result),
        closes,
        f2_result.nav["date"].to_list(),
        initial_cash=float(settings["backtest"]["initial_cash"]),
    )
    checks.append(_nav_check(
        "F2_TOP5",
        f2_result.nav["total_nav"].to_numpy(),
        f2_replay["nav"],
    ))
    checks.append(_fee_check(
        "F2_TOP5", f2_result.metrics["total_cost"], f2_replay["total_cost"],
    ))

    caps = compute_macro_caps(ohlcv, settings, dates)
    a_targets = build_a_targets(
        ohlcv, settings, dates, buyable, caps,
        use_macro=True, weight_method="inverse_volatility",
    )
    a_result = run_custom_strategy(
        sim_ohlcv, a_targets, settings, settlement, stateful_atr=True,
    )
    a_replay = replay_custom_nav(
        _trade_dicts(a_result),
        closes,
        a_result.nav["date"].to_list(),
        initial_cash=float(settings["backtest"]["initial_cash"]),
    )
    checks.append(_nav_check(
        "A", a_result.nav["total_nav"].to_numpy(), a_replay["nav"],
    ))
    checks.append(_fee_check(
        "A", a_result.metrics["total_cost"], a_replay["total_cost"],
    ))

    for name in ("B0", "B1"):
        baseline = run_baseline_strategy(db, settings, name, SCORE_START, SCORE_END)
        replay = replay_baseline_nav(
            _event_dicts(baseline),
            closes,
            baseline.nav["date"].to_list(),
            initial_cash=0.0,
        )
        checks.append(_nav_check(
            name, baseline.nav["nav"].to_numpy(), replay["nav"],
        ))
        checks.append(_fee_check(name, baseline.fees_total, replay["fees"]))
    return checks


def _fmt(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.6g}"
    return str(value)


def write_report(checks: list[dict]) -> Path:
    M6_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "git": _git_info(),
        "code_hash": _code_hash(),
        "tolerances": TOL,
        "checks": checks,
        "all_passed": all(item["passed"] for item in checks),
    }
    (M6_DIR / "verification.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    lines = [
        "# P1-M6 等价独立验证", "",
        f"- 代码: `{payload['git']['commit']}` (dirty={payload['git']['dirty']})",
        f"- 独立实现哈希: `{payload['code_hash'][:16]}`",
        f"- 容差: 因子 atol={TOL['factor_atol']}, rtol={TOL['factor_rtol']}; "
        f"IC atol={TOL['ic_atol']}; 权重 atol={TOL['weights_atol']}; "
        f"NAV/fees atol={TOL['nav_atol']}", "",
        "| 检查 | 点数 | 空值不一致 | 数值不一致 | 最大绝对差 | 容差 | 结果 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for item in checks:
        lines.append(
            f"| {item['check']} | {_fmt(item.get('points'))} | "
            f"{_fmt(item.get('null_mismatch'))} | {_fmt(item.get('mismatch'))} | "
            f"{_fmt(item.get('max_abs_diff'))} | {_fmt(item.get('atol'))} | "
            f"{'PASS' if item['passed'] else 'FAIL'} |"
        )
    lines.extend([
        "",
        f"**总计 {len(checks)} 项检查；"
        f"{'全部通过' if payload['all_passed'] else '存在未通过项'}。**",
        "",
        "说明: 逐点/逐事件核对；未使用相关系数代替；"
        "差异超过容差时脚本退出码为 1。",
    ])
    out = M6_DIR / "verification.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    return out


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="P1-M6 独立验证")
    parser.add_argument("--db", default=None)
    args = parser.parse_args()

    settings = _settings()
    registry = _registry()
    db_path = args.db or str(PROJECT_ROOT / settings["storage"]["db_path"])
    prices, calendar, price_version = _load_prices()

    checks = verify_factor_values(prices, registry)
    print(f"factor values: {len(checks)} checks")
    checks.extend(verify_rank_ic(prices, calendar, registry, price_version))
    print("rank IC: done")

    db = DuckDBManager(db_path)
    try:
        ohlcv, settlement, dates, buyable, signal_start = _sim_inputs(db, settings)
        checks.extend(verify_targets(prices, registry, ohlcv, dates, buyable))
        print("targets: done")
        checks.extend(verify_nav(
            db, settings, prices, registry, ohlcv, settlement,
            dates, buyable, signal_start,
        ))
        print("nav/fees: done")
    finally:
        db.close()

    out = write_report(checks)
    failed = [item for item in checks if not item["passed"]]
    for item in failed:
        print(f"FAIL {item['check']}: {item}")
    print(f"verification: {out} | checks={len(checks)} failed={len(failed)}")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
