"""P1.6-M5 成本情景与 break-even CLI.

核心格：月频、无 buffer、F1_TOP5 / F2_TOP5 / COMPOSITE / A。
k 同时乘佣金/最低收费/滑点/冲击（B1 同 k）；k=0 为零摩擦。
break-even: CAGR_strategy(k) - CAGR_B1(k) = 0，k∈[0,10]。
可选债券/历史扩展按 Q2 决定不做；本脚本不改池。
"""

from __future__ import annotations

import argparse
import json
import sys
from copy import deepcopy
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

import polars as pl  # noqa: E402
import run_phase16_rolling as rolling  # noqa: E402
import yaml  # noqa: E402

from backtest.metrics import cost_drag, performance_summary  # noqa: E402
from backtest.portfolio_compare import (  # noqa: E402
    build_a_targets,
    compute_buyable,
    compute_macro_caps,
    month_ends,
    run_baseline_strategy,
    run_custom_strategy,
)
from data_pipeline.duckdb_manager import DuckDBManager  # noqa: E402

SCORE_START = date(2020, 1, 2)
SCORE_END = date(2024, 12, 31)
DATA_START = date(2019, 1, 2)
CORE = ("F1_TOP5", "F2_TOP5", "COMPOSITE", "A")
COST_FIELDS = (
    "commission_rate",
    "min_commission_per_trade",
    "slippage_base",
    "impact_coefficient",
    "stamp_duty",
)
OUT_ROOT = PROJECT_ROOT / "data" / "backtests" / "phase16" / "cost"


def _settings() -> dict:
    return yaml.safe_load(
        (PROJECT_ROOT / "config" / "settings.yaml").read_text(encoding="utf-8")
    )


def _registry() -> dict:
    return yaml.safe_load(
        (PROJECT_ROOT / "config" / "factor_registry.yaml").read_text(encoding="utf-8")
    )


def cost_settings_at_k(settings: dict, k: float) -> dict:
    """k 同时乘成本字段；不改原 settings；k=0 为零摩擦."""
    result = deepcopy(settings)
    base = result.get("trading_cost") or {}
    scaled = dict(base)
    for field in COST_FIELDS:
        scaled[field] = float(base.get(field, 0.0)) * float(k)
    scaled["scenario"] = "zero_friction" if k == 0 else f"cost_x{k:g}"
    result["trading_cost"] = scaled
    return result


def find_break_even(
    diff_fn, *, k_max: float = 10.0, tol: float = 1e-4,
) -> dict:
    """在 k∈[0,k_max] 找 diff=0；返回 solved/no_solution/above_k_max."""
    zero = float(diff_fn(0.0))
    if zero <= 0:
        return {
            "status": "no_solution", "reason": "k=0 已不优于 B1",
            "gap_at_0": zero, "roots": [],
        }
    grid = (0.0, 0.5, 1.0, 2.0, 5.0, k_max)
    values = [float(diff_fn(k)) for k in grid]
    roots: list[float] = []
    for i in range(len(grid) - 1):
        lo, hi = grid[i], grid[i + 1]
        flo, fhi = values[i], values[i + 1]
        if flo == 0:
            roots.append(lo)
            continue
        if flo * fhi > 0:
            continue
        left, right, f_left = lo, hi, flo
        for _ in range(50):
            mid = (left + right) / 2.0
            f_mid = float(diff_fn(mid))
            if abs(f_mid) <= tol or (right - left) <= tol:
                break
            if f_left * f_mid <= 0:
                right = mid
            else:
                left, f_left = mid, f_mid
        roots.append((left + right) / 2.0)
    roots = sorted(set(round(root, 8) for root in roots))
    unique: list[float] = []
    for root in roots:
        if not unique or abs(root - unique[-1]) > tol * 10:
            unique.append(root)
    roots = unique
    if roots:
        return {
            "status": "solved", "reason": "找到 break-even",
            "gap_at_0": zero, "roots": roots,
        }
    if values[-1] > 0:
        return {
            "status": "above_k_max", "reason": f"k={k_max:g} 仍优于 B1",
            "gap_at_0": zero, "roots": [],
        }
    return {
        "status": "no_root", "reason": "区间内无符号变化",
        "gap_at_0": zero, "roots": [],
    }


def _build_inputs(db, settings: dict, registry: dict):
    ohlcv, settlement, calendar, metadata = rolling._sim_inputs(db, settings)
    signal_start = rolling._signal_start(calendar, DATA_START, SCORE_START)
    dates = [
        day for day in month_ends(calendar, DATA_START, SCORE_END)
        if day >= signal_start
    ]
    buyable = compute_buyable(ohlcv, metadata, settings, dates)
    prices = {
        path.stem: pl.read_parquet(path)
        for path in sorted(
            (PROJECT_ROOT / "data" / "cleaned" / "research_prices").glob("*.parquet")
        )
    }
    targets = {
        strategy: rolling._targets(strategy, dates, buyable, prices, registry)
        for strategy in ("F1_TOP5", "F2_TOP5", "COMPOSITE")
    }
    caps = compute_macro_caps(ohlcv, settings, dates)
    targets["A"] = build_a_targets(
        ohlcv, settings, dates, buyable, caps,
        use_macro=True, weight_method="inverse_volatility",
    )
    sim_ohlcv = ohlcv.filter(
        (pl.col("date") >= signal_start) & (pl.col("date") <= SCORE_END),
    )
    return sim_ohlcv, settlement, targets


def _metrics_custom(result) -> dict:
    nav = result.nav.filter(pl.col("date") >= SCORE_START)
    trades = [t for t in result.trades if t.trade_date >= SCORE_START]
    summary = performance_summary(
        nav, nav_col="total_nav",
        fees=float(result.metrics["total_cost"]),
        traded_amount=sum(float(t.amount) for t in trades),
        trades=trades,
        calendar=nav["date"].to_list(),
    )
    return {
        "cagr": summary["annual_return"],
        "fees": float(result.metrics["total_cost"]),
        "turnover": summary["turnover"],
        "final_nav": summary["final_nav"],
        "nav": nav,
    }


def _metrics_b1(result) -> dict:
    nav = result.nav
    traded = sum(
        float(event.shares) * float(event.price)
        for event in result.events
        if event.event_type == "trade" and event.shares and event.price
    )
    summary = performance_summary(
        nav, nav_col="nav", fees=float(result.fees_total),
        traded_amount=traded,
        calendar=nav["date"].to_list(),
    )
    return {
        "cagr": summary["annual_return"],
        "fees": float(result.fees_total),
        "turnover": summary["turnover"],
        "final_nav": summary["final_nav"],
        "nav": nav,
    }


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="P1.6-M5 成本/break-even")
    parser.add_argument("--out", default=None)
    parser.add_argument("--db", default=None)
    args = parser.parse_args()

    settings = _settings()
    registry = _registry()
    db_path = args.db or str(PROJECT_ROOT / settings["storage"]["db_path"])
    db = DuckDBManager(db_path)
    try:
        sim_ohlcv, settlement, targets = _build_inputs(db, settings, registry)
        cache: dict[tuple[str, float], dict] = {}

        def custom_at(strategy: str, k: float) -> dict:
            key = (strategy, k)
            if key not in cache:
                result = run_custom_strategy(
                    sim_ohlcv, targets[strategy], cost_settings_at_k(settings, k),
                    settlement, stateful_atr=(strategy == "A"),
                )
                cache[key] = _metrics_custom(result)
            return cache[key]

        def b1_at(k: float) -> dict:
            key = ("B1", k)
            if key not in cache:
                result = run_baseline_strategy(
                    db, cost_settings_at_k(settings, k), "B1",
                    SCORE_START, SCORE_END,
                )
                cache[key] = _metrics_b1(result)
            return cache[key]

        scenarios = []
        for k in (0.0, 1.0, 2.0):
            b1 = b1_at(k)
            for strategy in CORE:
                item = custom_at(strategy, k)
                scenarios.append({
                    "strategy": strategy, "k": k,
                    "cagr": item["cagr"], "fees": item["fees"],
                    "turnover": item["turnover"], "final_nav": item["final_nav"],
                    "b1_cagr": b1["cagr"],
                    "gap_vs_b1": item["cagr"] - b1["cagr"],
                })
            scenarios.append({
                "strategy": "B1", "k": k, "cagr": b1["cagr"],
                "fees": b1["fees"], "turnover": b1["turnover"],
                "final_nav": b1["final_nav"],
                "b1_cagr": b1["cagr"], "gap_vs_b1": 0.0,
            })

        break_even = {}
        for strategy in CORE:
            def diff(k: float, strategy: str = strategy) -> float:
                return custom_at(strategy, k)["cagr"] - b1_at(k)["cagr"]
            break_even[strategy] = find_break_even(diff)

        zero_drag = {}
        for strategy in CORE:
            zero = custom_at(strategy, 0.0)
            base = custom_at(strategy, 1.0)
            zero_drag[strategy] = cost_drag(
                zero["nav"]["total_nav"].to_numpy(),
                base["nav"]["total_nav"].to_numpy(),
            )
    finally:
        db.close()

    payload = {
        "period": {"start": str(SCORE_START), "end": str(SCORE_END)},
        "note": (
            "核心格=月频/无 buffer；k 同时乘佣金/最低收费/滑点/冲击；"
            "k=0 零摩擦、k=1 legacy_stress、k=2 研究压力；不称校准。"
        ),
        "scenarios": scenarios,
        "break_even": break_even,
        "zero_drag": zero_drag,
        "optional_assets": {
            "status": "not_executed",
            "reason": "Q2 建议先不改池；债券/历史扩展需数据与整手粒度核验",
        },
    }
    out_dir = Path(args.out) if args.out else OUT_ROOT
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "summary.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    lines = [
        "# P1.6-M5 成本情景与 break-even", "",
        "核心格：月频、无 buffer；k 同时乘佣金/最低收费/滑点/冲击；"
        "k=0 零摩擦、1=legacy、2=研究压力；不称校准。", "",
        "## 成本情景", "",
        "| 策略 | k | 年化 | 费用 | 换手 | vs B1 |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for item in scenarios:
        lines.append(
            f"| {item['strategy']} | {item['k']:g} | {item['cagr']:.2%} | "
            f"{item['fees']:,.2f} | {item['turnover']:.2f} | "
            f"{item['gap_vs_b1']:+.2%} |"
        )
    lines.extend([
        "", "## Break-even（CAGR_strategy(k)−CAGR_B1(k)=0）", "",
        "| 策略 | k=0 gap | k=1 gap | k=2 gap | 状态 | 根 |",
        "| --- | ---: | ---: | ---: | --- | --- |",
    ])
    by_key = {(item["strategy"], item["k"]): item for item in scenarios}
    for strategy, result in break_even.items():
        gaps = [by_key[(strategy, k)]["gap_vs_b1"] for k in (0.0, 1.0, 2.0)]
        roots = ", ".join(f"{root:g}" for root in result["roots"]) or "—"
        lines.append(
            f"| {strategy} | {gaps[0]:+.2%} | {gaps[1]:+.2%} | "
            f"{gaps[2]:+.2%} | {result['status']} | {roots} |"
        )
    lines.extend([
        "", "## 零摩擦拖累（k=0 vs k=1）", "",
        "| 策略 | 最终拖累 | 年化拖累 |", "| --- | ---: | ---: |",
    ])
    for strategy, item in zero_drag.items():
        lines.append(
            f"| {strategy} | {item['final_drag']:.2%} | "
            f"{item['annualized_drag']:.2%} |"
        )
    lines.extend([
        "", "## 可选资产扩展", "",
        "- 未执行：Q2 建议先保持 19 ETF 池；债券/历史扩展需数据、流动性、"
        "权益事件、交收与整手粒度核验；不满足则不做。",
    ])
    (out_dir / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"cost: {out_dir}")


if __name__ == "__main__":
    main()
