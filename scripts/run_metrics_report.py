"""P1.6-M1 指标报告 CLI.

对 F1_TOP5 / F2_TOP5 / A / B0 / B1 生成:
  - 年化/波动/Sharpe/MDD/回撤恢复/Calmar/换手/持仓周期
  - 分年度、分品种贡献（研究权重层）
  - 零摩擦反事实 vs 净净值（成本拖累）

默认 dry-run（只写报告）；`--apply` 才写 experiments。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from copy import deepcopy
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import polars as pl  # noqa: E402
import yaml  # noqa: E402

from backtest.metrics import cost_drag, performance_summary  # noqa: E402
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
from factor_engineering.factors import low_vol_20, momentum_12_1  # noqa: E402

SCORE_START = date(2020, 1, 2)
SCORE_END = date(2024, 12, 31)
DATA_START = date(2019, 1, 2)
FACTOR_FUNCS = {"F1": momentum_12_1, "F2": low_vol_20}
STRATEGIES = ("F1_TOP5", "F2_TOP5", "A", "B0", "B1")
OUT_ROOT = PROJECT_ROOT / "data" / "backtests" / "phase16" / "metrics"


def _settings() -> dict:
    return yaml.safe_load(
        (PROJECT_ROOT / "config" / "settings.yaml").read_text(encoding="utf-8")
    )


def _registry() -> dict:
    return yaml.safe_load(
        (PROJECT_ROOT / "config" / "factor_registry.yaml").read_text(encoding="utf-8")
    )


def _git_version() -> str:
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=PROJECT_ROOT, text=True,
        ).strip()
        dirty = subprocess.check_output(
            ["git", "status", "--porcelain"],
            cwd=PROJECT_ROOT, text=True,
        ).strip()
        return f"{commit}-dirty" if dirty else commit
    except (OSError, subprocess.CalledProcessError):
        return "dev"


def _code_hash() -> str:
    digest = hashlib.sha256()
    for rel in (
        "src/backtest/metrics.py",
        "src/backtest/custom_loop.py",
        "src/backtest/portfolio_compare.py",
    ):
        digest.update((PROJECT_ROOT / rel).read_bytes())
    return digest.hexdigest()


def zero_cost_settings(settings: dict) -> dict:
    """零摩擦反事实: 佣金/滑点/冲击/印花税全 0 (不改原 settings)."""
    result = deepcopy(settings)
    cost = dict(result.get("trading_cost") or {})
    cost.update({
        "scenario": "zero_friction",
        "commission_rate": 0.0,
        "min_commission_per_trade": 0.0,
        "slippage_base": 0.0,
        "impact_coefficient": 0.0,
        "stamp_duty": 0.0,
    })
    result["trading_cost"] = cost
    return result


def _universe(settings: dict) -> tuple[list[str], dict[str, str]]:
    etfs = [
        etf for group in settings.get("universe", {}).values()
        if isinstance(group, list) for etf in group
    ]
    symbols = [str(etf["symbol"]) for etf in etfs]
    settlement = {
        str(etf["symbol"]): str(etf.get("settlement", "T+1"))
        for etf in etfs
    }
    return symbols, settlement


def _sim_inputs(db, settings: dict):
    symbols, settlement = _universe(settings)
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


def _returns(ohlcv: pl.DataFrame) -> pl.DataFrame:
    return (
        ohlcv.sort(["symbol", "date"])
        .with_columns(
            (pl.col("close") / pl.col("close").shift(1).over("symbol") - 1.0)
            .alias("return"),
        )
        .drop_nulls("return")
        .select(["date", "symbol", "return"])
    )


def _close_map(ohlcv: pl.DataFrame) -> dict[tuple[date, str], float]:
    return {
        (row["date"], str(row["symbol"])): float(row["close"])
        for row in ohlcv.iter_rows(named=True)
    }


def _baseline_weights(
    nav: pl.DataFrame, ohlcv: pl.DataFrame,
) -> pl.DataFrame:
    closes = _close_map(ohlcv)
    rows: list[dict] = []
    for record in nav.iter_rows(named=True):
        positions = json.loads(record.get("positions_json") or "{}")
        total = float(record["nav"])
        if total <= 0:
            continue
        for symbol, shares in positions.items():
            price = closes.get((record["date"], str(symbol)))
            if price is None or float(shares) <= 0:
                continue
            value = float(shares) * price
            rows.append({
                "date": record["date"],
                "symbol": str(symbol),
                "shares": float(shares),
                "price": price,
                "value": value,
                "weight": value / total,
            })
    if not rows:
        return pl.DataFrame(
            schema={
                "date": pl.Date, "symbol": pl.Utf8, "shares": pl.Float64,
                "price": pl.Float64, "value": pl.Float64, "weight": pl.Float64,
            },
        )
    return pl.DataFrame(rows)


def _baseline_trades(result) -> list:
    trades = []
    for event in result.events:
        if event.event_type != "trade" or event.symbol is None:
            continue
        trades.append(SimpleNamespace(
            trade_date=event.event_time.date(),
            symbol=str(event.symbol),
            side=str(event.side),
            shares=int(float(event.shares or 0)),
        ))
    return trades


def _custom_targets(
    db, settings: dict, registry: dict, strategy: str,
):
    ohlcv, settlement, dates, buyable, signal_start = _sim_inputs(db, settings)
    prices = {
        path.stem: pl.read_parquet(path)
        for path in sorted(
            (PROJECT_ROOT / "data" / "cleaned" / "research_prices").glob("*.parquet")
        )
    }
    if strategy == "A":
        caps = compute_macro_caps(ohlcv, settings, dates)
        targets = build_a_targets(
            ohlcv, settings, dates, buyable, caps,
            use_macro=True, weight_method="inverse_volatility",
        )
        stateful_atr = True
    else:
        factor_id = strategy.split("_")[0]
        spec = registry["factors"][factor_id]
        params = {
            key: value for key, value in (spec.get("params") or {}).items()
            if key in {"lookback", "skip", "window", "min_periods"}
        }
        targets = build_factor_targets(
            prices, FACTOR_FUNCS[factor_id], params, str(spec["direction"]),
            dates, buyable, top_n=5,
        )
        stateful_atr = False
    return ohlcv, settlement, targets, signal_start, stateful_atr


def _risk_free(settings: dict) -> float:
    return float(
        settings.get("phase16", {}).get("metrics", {}).get("risk_free_rate", 0.0)
    )


def _run_custom(
    db, settings: dict, registry: dict, strategy: str,
) -> dict:
    ohlcv, settlement, targets, signal_start, stateful_atr = _custom_targets(
        db, settings, registry, strategy,
    )
    sim_ohlcv = ohlcv.filter(pl.col("date") >= signal_start)
    result = run_custom_strategy(
        sim_ohlcv, targets, settings, settlement,
        stateful_atr=stateful_atr, export_weights=True,
    )
    nav = result.nav.filter(pl.col("date") >= SCORE_START)
    weights = result.weights.filter(pl.col("date") >= SCORE_START)
    trades = [t for t in result.trades if t.trade_date >= SCORE_START]
    traded_amount = sum(float(t.amount) for t in trades)
    summary = performance_summary(
        nav, nav_col="total_nav",
        risk_free_rate=_risk_free(settings),
        fees=float(result.metrics["total_cost"]),
        traded_amount=traded_amount,
        trades=trades,
        calendar=nav["date"].to_list(),
        weights=weights,
        returns=_returns(ohlcv),
    )
    return {
        "summary": summary,
        "nav": nav,
        "weights": weights,
        "fees": float(result.metrics["total_cost"]),
    }


def _run_baseline(db, settings: dict, strategy: str) -> dict:
    result = run_baseline_strategy(db, settings, strategy, SCORE_START, SCORE_END)
    nav = result.nav
    weights = _baseline_weights(nav, db.get_ohlcv(symbols=None).filter(
        (pl.col("date") >= DATA_START) & (pl.col("date") <= SCORE_END),
    ))
    trades = _baseline_trades(result)
    traded_amount = sum(
        float(event.shares) * float(event.price)
        for event in result.events
        if event.event_type == "trade" and event.shares and event.price
    )
    summary = performance_summary(
        nav, nav_col="nav",
        risk_free_rate=_risk_free(settings),
        fees=float(result.fees_total),
        traded_amount=traded_amount,
        trades=trades,
        calendar=nav["date"].to_list(),
        weights=weights,
        returns=_returns(db.get_ohlcv(symbols=None).filter(
            (pl.col("date") >= DATA_START) & (pl.col("date") <= SCORE_END),
        )),
    )
    return {"summary": summary, "nav": nav, "weights": weights, "fees": float(result.fees_total)}


def _run_strategy(db, settings: dict, registry: dict, strategy: str) -> dict:
    if strategy in ("B0", "B1"):
        return _run_baseline(db, settings, strategy)
    return _run_custom(db, settings, registry, strategy)


def _write_report(
    strategy: str, base: dict, zero: dict, out_dir: Path,
) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = dict(base["summary"])
    contribution = summary.get("contribution")
    if contribution:
        summary["contribution"] = {
            key: value for key, value in contribution.items() if key != "daily"
        }
    drag = cost_drag(
        zero["nav"].select("total_nav" if "total_nav" in zero["nav"].columns else "nav")
        .to_series().to_numpy(),
        base["nav"].select("total_nav" if "total_nav" in base["nav"].columns else "nav")
        .to_series().to_numpy(),
    )
    nav_values = (
        base["nav"].select(
            "total_nav" if "total_nav" in base["nav"].columns else "nav",
        ).to_series().to_numpy()
    )
    nav_daily = nav_values[1:] / nav_values[:-1] - 1.0
    contribution_total = (summary.get("contribution") or {}).get("total")
    reconciliation = {
        "nav_simple_return": float(nav_values[-1] / nav_values[0] - 1.0),
        "nav_daily_return_sum": float(nav_daily.sum()),
        "research_contribution_sum": contribution_total,
        "engine_residual": (
            float(nav_daily.sum() - contribution_total)
            if contribution_total is not None else None
        ),
        "note": (
            "残差含现金/费用/执行时序/整手；研究层为权重×收盘收益；"
            "日收益求和为算术和，不等于复利收益"
        ),
    }
    payload = {
        "strategy": strategy,
        "period": {"start": str(SCORE_START), "end": str(SCORE_END)},
        "summary": summary,
        "reconciliation": reconciliation,
        "cost_drag": drag,
        "fees": base["fees"],
        "zero_friction_fees": zero["fees"],
        "weights_rows": base["weights"].height,
    }
    (out_dir / "summary.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    base["nav"].write_parquet(out_dir / "nav.parquet")
    if not base["weights"].is_empty():
        base["weights"].write_parquet(out_dir / "weights.parquet")
    lines = [
        f"# P1.6-M1 指标报告 — {strategy}", "",
        f"期间 {SCORE_START} → {SCORE_END} | 费用 {base['fees']:,.2f} | "
        f"零摩擦费用 {zero['fees']:,.2f}", "",
        "| 指标 | 值 |", "| --- | ---: |",
    ]
    for key in (
        "annual_return", "annual_vol", "sharpe", "max_drawdown",
        "max_drawdown_days", "recovery_days", "calmar", "turnover",
        "holding_period_days", "final_nav",
    ):
        value = summary.get(key)
        if isinstance(value, float):
            lines.append(f"| {key} | {value:.6f} |")
        else:
            lines.append(f"| {key} | {value} |")
    lines.extend([
        "", f"零摩擦最终拖累: {drag['final_drag']:.4%}；"
        f"年化拖累: {drag['annualized_drag']:.4%}", "",
        "## 对账", "",
        f"- NAV 简单收益: {reconciliation['nav_simple_return']:.4%}",
        f"- 日收益求和: {reconciliation['nav_daily_return_sum']:.4%}",
        f"- 研究权重贡献合计: {reconciliation['research_contribution_sum']}",
        f"- 引擎残差（含现金/费用/执行/整手）: {reconciliation['engine_residual']}",
        f"- 注: {reconciliation['note']}",
        "", "## 分年度", "",
        "| 年 | 收益 |", "| ---: | ---: |",
    ])
    for year, value in summary.get("yearly_returns", {}).items():
        lines.append(f"| {year} | {value:.4%} |" if value is not None else f"| {year} | — |")
    contribution = summary.get("contribution")
    if contribution:
        lines.extend(["", "## 分品种贡献", "", "| 品种 | 贡献 |", "| --- | ---: |"])
        for symbol, value in sorted(contribution["by_symbol"].items()):
            lines.append(f"| {symbol} | {value:.6f} |")
        lines.append(f"| 合计 | {contribution['total']:.6f} |")
    (out_dir / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    return payload


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="P1.6-M1 指标报告")
    parser.add_argument("--strategy", choices=(*STRATEGIES, "all"), default="all")
    parser.add_argument("--apply", action="store_true", help="写 experiments")
    parser.add_argument("--db", default=None)
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    settings = _settings()
    registry = _registry()
    db_path = args.db or str(PROJECT_ROOT / settings["storage"]["db_path"])
    out_root = Path(args.out) if args.out else OUT_ROOT
    strategies = STRATEGIES if args.strategy == "all" else (args.strategy,)
    zero_settings = zero_cost_settings(settings)
    code_hash = _code_hash()
    meta = json.loads(
        (PROJECT_ROOT / "data" / "cleaned" / "research_prices" / "_meta.json")
        .read_text(encoding="utf-8")
    )
    db = DuckDBManager(db_path)
    records = []
    try:
        for strategy in strategies:
            base = _run_strategy(db, settings, registry, strategy)
            zero = _run_strategy(db, zero_settings, registry, strategy)
            run_id = (
                f"P16-METRICS-{strategy}-{SCORE_START:%Y%m%d}-"
                f"{SCORE_END:%Y%m%d}-C{code_hash[:8]}"
            )
            out_dir = out_root / run_id
            payload = _write_report(strategy, base, zero, out_dir)
            print(f"{strategy}: {out_dir}")
            annual = payload["summary"].get("annual_return")
            sharpe = payload["summary"].get("sharpe")
            mdd = payload["summary"].get("max_drawdown")
            conclusion = (
                f"年化 {annual:.2%}, Sharpe {sharpe:.3f}, MDD {mdd:.2%}"
                if annual is not None and sharpe is not None and mdd is not None
                else "不可评估"
            )
            records.append({
                "experiment_id": run_id,
                "kind": "metrics_report",
                "code_version": _git_version(),
                "data_version": f"{meta['version']}|max={meta['data_max_date']}",
                "pool_version": "etf19-" + hashlib.sha256(
                    ",".join(sorted(_universe(settings)[0])).encode("utf-8")
                ).hexdigest()[:8],
                "config_json": json.dumps({
                    "strategy": strategy,
                    "period_start": str(SCORE_START),
                    "period_end": str(SCORE_END),
                    "zero_friction": True,
                    "risk_free_rate": settings["phase16"]["metrics"]["risk_free_rate"],
                }, ensure_ascii=False),
                "cost_scenario": settings["trading_cost"]["scenario"],
                "purpose": "P1.6-M1 指标/分年度/分品种/零摩擦报告",
                "result_location": str(out_dir),
                "status": "ok",
                "conclusion": conclusion,
                "mode": "research",
                "started_at": datetime.now(),
                "finished_at": datetime.now(),
            })
        if args.apply:
            before = db.get_table_count("experiments")
            with db.transaction():
                db.upsert_experiment(pl.DataFrame(records, infer_schema_length=None))
            after = db.get_table_count("experiments")
            print(f"experiments: {before} → {after}")
        else:
            print("[dry-run] 未写 experiments")
    finally:
        db.close()


if __name__ == "__main__":
    main()
