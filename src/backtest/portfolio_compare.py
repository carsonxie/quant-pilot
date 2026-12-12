"""M4：B0/B1/A 同口径对照与 3 项消融 (P1-R4).

口径 (docs/task-phase1.md §6.4 / P1-M4):
  - 期间: 2019-01-02–2024-12-31 (开发+验证; 不使用 2025+ 测试集)。
  - 执行: T 日收盘目标 → T+1 开盘成交; 整手/佣金/滑点/现金约束与 B0/B1 一致。
  - A (研究代理): 月末用 ≤T 的行情跑 daily 的宏观 + 四层池 + 1/σ 组合优化,
    生成目标权重; 状态化 ATR 由回测引擎执行 (T 收盘触发, T+1 开盘卖)。
    **不含** daily 的固定窗口预交易 ATR (避免与状态化 ATR 双重扣减);
    不含账户层调仓/建议执行 (研究代理, 非实盘复刻)。
  - F1/F2: 同一可交易子集内, 月末按方向调整得分取 Top-5 等权。
  - 消融: A-no-macro (cap=1)、A-no-atr (stateful_atr=False)、A-equal (同一选中标的等权)。
  - 描述性结果; 不设收益/夏普门槛, 不搜索参数。
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime
from pathlib import Path

import numpy as np
import polars as pl

from backtest.baseline import BaselineConfig, BaselineResult, BaselineSimulator
from backtest.custom_loop import BacktestResult, run_custom_backtest
from factor_engineering.evaluator import DIRECTION_SIGN
from factor_engineering.factors import low_vol_20, momentum_12_1
from orchestration.daily_pipeline import _step_macro_timing, _step_optimize_scoped
from strategies import portfolio_optimizer
from strategies.etf_pool import build_pool_report
from strategies.macro_timing import MacroTiming

TRADING_DAYS = 252
FACTOR_FUNCS = {"F1": momentum_12_1, "F2": low_vol_20}


def month_ends(calendar: list[date], start: date, end: date) -> list[date]:
    """区间内每月最后一个交易日 (目标信号日)."""
    days = sorted({day for day in calendar if start <= day <= end})
    if not days:
        return []
    result: list[date] = []
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        month_days = [d for d in days if d.year == year and d.month == month]
        if month_days:
            result.append(month_days[-1])
        month += 1
        if month > 12:
            year += 1
            month = 1
    return result


def compute_buyable(
    ohlcv: pl.DataFrame, metadata: pl.DataFrame, settings: dict, dates: list[date],
) -> dict[date, set[str]]:
    """每个信号日的可交易子集 (四层池; NAV 缺失的跨境 → 禁新买)."""
    result: dict[date, set[str]] = {}
    for day in dates:
        data = ohlcv.filter(pl.col("date") <= day)
        report = build_pool_report(
            data, metadata_df=metadata, nav_df=None,
            decision_date=day, settings=settings,
        )
        result[day] = set(report.buyable)
    return result


def compute_macro_caps(
    ohlcv: pl.DataFrame, settings: dict, dates: list[date],
) -> dict[date, float]:
    cfg = settings.get("macro_timing", {})
    macro = MacroTiming(
        ma_short=int(cfg.get("ma_short", 20)),
        ma_long=int(cfg.get("ma_long", 60)),
        weight_trend=float(cfg.get("weight_trend", 0.30)),
        weight_breadth=float(cfg.get("weight_breadth", 0.25)),
        plunge_threshold=float(cfg.get("score_plunge_threshold", 30.0)),
    )
    caps: dict[date, float] = {}
    for day in dates:
        data = ohlcv.filter(pl.col("date") <= day)
        score, _ = _step_macro_timing(macro, data)
        caps[day] = float(score.position_cap)
    return caps


def equalize_weights(weights: dict[str, float]) -> dict[str, float]:
    """同一选中标的内等权 (保持总权重不变)."""
    total = sum(value for value in weights.values() if value > 0)
    if total <= 0 or not weights:
        return {}
    share = total / len(weights)
    return {symbol: share for symbol in weights}


def top_n_equal_weights(scores: dict[str, float], top_n: int = 5) -> dict[str, float]:
    """按得分降序取 Top-N, 等权 (总权重 1.0; 不足 N 个则全取)."""
    ranked = sorted(
        ((symbol, score) for symbol, score in scores.items() if math.isfinite(score)),
        key=lambda item: item[1], reverse=True,
    )[:top_n]
    if not ranked:
        return {}
    weight = 1.0 / len(ranked)
    return {symbol: weight for symbol, _ in ranked}


def build_a_targets(
    ohlcv: pl.DataFrame,
    settings: dict,
    dates: list[date],
    buyable: dict[date, set[str]],
    caps: dict[date, float],
    *,
    use_macro: bool = True,
    weight_method: str = "inverse_volatility",
) -> pl.DataFrame:
    """月末 A 研究代理目标权重 (date, symbol, weight)."""
    optimizer = portfolio_optimizer.from_settings(settings)
    market_types = {
        etf["symbol"]: etf.get("market_type", "A股")
        for group in settings.get("universe", {}).values()
        if isinstance(group, list)
        for etf in group
    }
    scope = str(settings.get("macro_timing", {}).get("scope", "a_share"))
    non_a_cap = float(settings.get("portfolio", {}).get("non_a_share_max_total", 0.30))
    rows: list[dict] = []
    for day in dates:
        cap = caps[day] if use_macro else 1.0
        if cap <= 0 or not buyable[day]:
            continue
        data = ohlcv.filter(pl.col("date") <= day)
        portfolio = _step_optimize_scoped(
            optimizer, data, sorted(buyable[day]),
            a_share_cap=cap, non_a_cap=non_a_cap,
            market_types=market_types, scope=scope,
        )
        weights = {
            item.symbol: float(item.final_weight)
            for item in portfolio.weights if item.final_weight > 0
        }
        if weight_method == "equal":
            weights = equalize_weights(weights)
        if not weights:
            continue
        rows.extend(
            {"date": day, "symbol": symbol, "weight": weight}
            for symbol, weight in weights.items()
        )
    if not rows:
        return pl.DataFrame(schema={"date": pl.Date, "symbol": pl.Utf8, "weight": pl.Float64})
    return pl.DataFrame(rows)


def build_factor_targets(
    prices: dict[str, pl.DataFrame],
    factor_func,
    params: dict,
    direction: str,
    dates: list[date],
    buyable: dict[date, set[str]],
    *,
    top_n: int = 5,
) -> pl.DataFrame:
    """月末 F1/F2 Top-N 等权目标 (可交易子集)."""
    if direction not in DIRECTION_SIGN:
        raise ValueError(f"未知方向: {direction!r}")
    sign = DIRECTION_SIGN[direction]
    maps: dict[str, dict[date, float | None]] = {}
    for symbol, frame in prices.items():
        ordered = frame.sort("date")
        values = factor_func(ordered["tr_index"], **params)
        maps[symbol] = dict(
            zip(ordered["date"].to_list(), values.to_list(), strict=True)
        )
    rows: list[dict] = []
    for day in dates:
        scores: dict[str, float] = {}
        for symbol in buyable[day]:
            value = maps.get(symbol, {}).get(day)
            if value is None or not math.isfinite(float(value)):
                continue
            scores[symbol] = float(value) * sign
        weights = top_n_equal_weights(scores, top_n=top_n)
        rows.extend(
            {"date": day, "symbol": symbol, "weight": weight}
            for symbol, weight in weights.items()
        )
    if not rows:
        return pl.DataFrame(schema={"date": pl.Date, "symbol": pl.Utf8, "weight": pl.Float64})
    return pl.DataFrame(rows)


def run_custom_strategy(
    ohlcv: pl.DataFrame,
    targets: pl.DataFrame,
    settings: dict,
    settlement: dict[str, str],
    *,
    stateful_atr: bool,
    export_weights: bool = False,
    buffer_band: float = 0.0,
) -> BacktestResult:
    return run_custom_backtest(
        ohlcv, targets,
        settlement=settlement,
        initial_cash=float(settings.get("backtest", {}).get("initial_cash", 100_000.0)),
        settings=settings,
        stateful_atr=stateful_atr,
        cooldown_days=int(settings.get("rebalancing", {}).get("cooldown_days", 5)),
        export_weights=export_weights,
        buffer_band=buffer_band,
    )


def run_baseline_strategy(
    db, settings: dict, strategy: str, start: date, end: date,
) -> BaselineResult:
    config = BaselineConfig.from_settings(settings, strategy)
    simulator = BaselineSimulator(
        db, settings, config, mode="backtest", live_write=False,
    )
    return simulator.run(start, end)


def nav_metrics(
    nav: pl.DataFrame,
    nav_col: str,
    *,
    fees: float,
    traded_amount: float,
    trades_count: int,
) -> dict:
    """同一口径: 年化/波动/最大回撤/换手/费用 (无外部现金流)."""
    values = nav[nav_col].to_numpy().astype(float)
    if len(values) < 2:
        return {
            "final_nav": float(values[-1]) if len(values) else 0.0,
            "annual_return": None, "annual_vol": None, "max_drawdown": None,
            "turnover": None, "fees": fees, "trades": trades_count,
        }
    years = (len(values) - 1) / TRADING_DAYS
    annual = float((values[-1] / values[0]) ** (1.0 / years) - 1.0)
    daily = values[1:] / values[:-1] - 1.0
    vol = float(np.std(daily, ddof=1) * math.sqrt(TRADING_DAYS))
    drawdown = values / np.maximum.accumulate(values) - 1.0
    mean_nav = float(np.mean(values))
    return {
        "final_nav": float(values[-1]),
        "annual_return": annual,
        "annual_vol": vol,
        "max_drawdown": float(np.min(drawdown)),
        "turnover": float(traded_amount / mean_nav) if mean_nav > 0 else None,
        "fees": float(fees),
        "trades": int(trades_count),
    }


def make_experiment_id(
    strategy: str, start: date, end: date, code_hash: str,
    *, milestone: str = "P1M4", tag: str = "",
) -> str:
    return (
        f"{milestone}-{strategy}{tag}-{start:%Y%m%d}-{end:%Y%m%d}"
        f"-C{code_hash[:8]}"
    )


def code_hash() -> str:
    digest = hashlib.sha256()
    for name in ("portfolio_compare.py", "baseline.py", "custom_loop.py"):
        digest.update(
            (Path(__file__).resolve().parent / name).read_bytes()
        )
    return digest.hexdigest()


def _git_version() -> str:
    import subprocess

    root = Path(__file__).resolve().parents[2]
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=root, text=True,
        ).strip()
        dirty = subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=root, text=True,
        ).strip()
        return f"{commit}-dirty" if dirty else commit
    except (OSError, subprocess.CalledProcessError):
        return "dev"


def _universe(settings: dict) -> list[dict]:
    return [
        etf for group in settings.get("universe", {}).values()
        if isinstance(group, list) for etf in group
    ]


def _load_factor_prices(
    prices_dir: Path,
) -> tuple[dict[str, pl.DataFrame], str]:
    meta = json.loads((prices_dir / "_meta.json").read_text(encoding="utf-8"))
    prices = {
        path.stem: pl.read_parquet(path)
        for path in sorted(prices_dir.glob("*.parquet"))
    }
    return prices, str(meta["version"])


def _strategy_config(
    name: str, *, targets: str, stateful_atr: bool,
    use_macro: bool, weight_method: str,
) -> dict:
    return {
        "strategy": name,
        "targets": targets,
        "stateful_atr": stateful_atr,
        "use_macro": use_macro,
        "weight_method": weight_method,
    }


def _event_amount(event) -> float:
    """成交事件金额: 优先 amount, 否则 shares × price."""
    if event.amount is not None:
        return float(event.amount)
    if event.shares is not None and event.price is not None:
        return float(event.shares) * float(event.price)
    return 0.0


def run_comparison(
    db,
    settings: dict,
    start: date,
    end: date,
    out_root: Path,
    *,
    factors: tuple[str, ...] = ("F1", "F2"),
    data_start: date | None = None,
    milestone: str = "P1M4",
    run_tag: str = "",
    purpose: str | None = None,
    only: tuple[str, ...] | None = None,
    factor_top_n: int = 5,
) -> dict:
    """执行 B0/B1/A/消融/F1/F2 同口径对照, 写报告与实验记录 (不写库).

    Args:
        start/end: 计分区间 (默认 2020-01-02–2024-12-31; 2019 为指标预热).
        data_start: 指标/池预热起点 (默认 2019-01-02).
        milestone: 实验 ID 前缀 (P1M4/P1M5).
        run_tag: 运行标签 (如 "-STRESS2X"), 用于区分同期间不同成本情景.
        purpose: 实验用途说明; 缺省按 M4 口径.
        only: 仅运行指定策略名 (None=全部).
        factor_top_n: F1/F2 组合的 Top-N (默认 5).
    """
    data_start = data_start or date(2019, 1, 2)
    universe = _universe(settings)
    symbols = [str(etf["symbol"]) for etf in universe]
    settlement = {str(etf["symbol"]): str(etf.get("settlement", "T+1")) for etf in universe}
    ohlcv_all = db.get_ohlcv(symbols=symbols).filter(
        (pl.col("date") >= data_start) & (pl.col("date") <= end)
    )
    if ohlcv_all.is_empty():
        raise ValueError("回测区间无行情")
    metadata = db.get_etf_metadata(symbols=symbols)
    calendar_all = sorted(ohlcv_all["date"].unique().to_list())
    all_dates = month_ends(calendar_all, data_start, end)
    if not all_dates:
        raise ValueError("区间内无月末信号")
    prior = [day for day in all_dates if day <= start]
    signal_start = max(prior) if prior else all_dates[0]
    dates = [day for day in all_dates if day >= signal_start]
    buyable = compute_buyable(ohlcv_all, metadata, settings, dates)
    caps = compute_macro_caps(ohlcv_all, settings, dates)

    prices_dir = Path(__file__).resolve().parents[2] / "data" / "cleaned" / "research_prices"
    prices, research_version = _load_factor_prices(prices_dir)
    registry = yaml_load_registry()

    code = code_hash()
    run_id = (
        f"{milestone}-{start:%Y%m%d}-{end:%Y%m%d}{run_tag}-C{code[:8]}"
    )
    purpose = purpose or (
        "P1-M4 B0/B1/A 同口径对照与消融（开发+验证；不使用测试集）"
    )
    out_dir = Path(out_root) / run_id
    out_dir.mkdir(parents=True, exist_ok=True)

    a_base = build_a_targets(
        ohlcv_all, settings, dates, buyable, caps,
        use_macro=True, weight_method="inverse_volatility",
    )
    a_no_macro = build_a_targets(
        ohlcv_all, settings, dates, buyable, caps,
        use_macro=False, weight_method="inverse_volatility",
    )
    a_equal = build_a_targets(
        ohlcv_all, settings, dates, buyable, caps,
        use_macro=True, weight_method="equal",
    )

    factor_targets: dict[str, pl.DataFrame] = {}
    for factor_id in factors:
        spec = registry["factors"][factor_id]
        params = {
            key: value for key, value in (spec.get("params") or {}).items()
            if key in {"lookback", "skip", "window", "min_periods"}
        }
        func = FACTOR_FUNCS[factor_id]
        factor_targets[factor_id] = build_factor_targets(
            prices, func, params, str(spec["direction"]), dates, buyable,
            top_n=factor_top_n,
        )

    strategies: dict[str, dict] = {}
    jobs = [
        ("A", _strategy_config(
            "A", targets="A_BASE", stateful_atr=True,
            use_macro=True, weight_method="inverse_volatility",
        ), a_base),
        ("A_NO_MACRO", _strategy_config(
            "A_NO_MACRO", targets="A_NO_MACRO", stateful_atr=True,
            use_macro=False, weight_method="inverse_volatility",
        ), a_no_macro),
        ("A_NO_ATR", _strategy_config(
            "A_NO_ATR", targets="A_BASE", stateful_atr=False,
            use_macro=True, weight_method="inverse_volatility",
        ), a_base),
        ("A_EQUAL", _strategy_config(
            "A_EQUAL", targets="A_EQUAL", stateful_atr=True,
            use_macro=True, weight_method="equal",
        ), a_equal),
    ]
    for factor_id in factors:
        jobs.append((
            f"{factor_id}_TOP{factor_top_n}",
            _strategy_config(
                f"{factor_id}_TOP{factor_top_n}",
                targets=f"{factor_id}_TOP{factor_top_n}",
                stateful_atr=False, use_macro=False, weight_method="equal",
            ),
            factor_targets[factor_id],
        ))

    started_at = datetime.now()
    metrics: dict[str, dict] = {}
    for name in ("B0", "B1"):
        if only is not None and name not in only:
            continue
        result = run_baseline_strategy(db, settings, name, start, end)
        traded_amount = sum(
            _event_amount(event) for event in result.events
            if event.event_type == "trade"
        )
        m = nav_metrics(
            result.nav, "nav",
            fees=float(result.fees_total),
            traded_amount=traded_amount,
            trades_count=int(result.trades),
        )
        metrics[name] = m
        result.nav.write_parquet(out_dir / f"{name}_nav.parquet")
        strategies[name] = {
            "name": name, "kind": "portfolio_compare",
            "config": {"strategy": name, "targets": "B0/B1 baseline"},
            "metrics": m, "result_location": str(out_dir / f"{name}.json"),
        }
        (out_dir / f"{name}.json").write_text(
            json.dumps(strategies[name], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    for name, config, targets in jobs:
        if only is not None and name not in only:
            continue
        result = run_custom_strategy(
            ohlcv_all.filter(pl.col("date") >= signal_start),
            targets, settings, settlement,
            stateful_atr=bool(config["stateful_atr"]),
        )
        nav = result.nav.filter(pl.col("date") >= start)
        m = nav_metrics(
            nav, "total_nav",
            fees=float(result.metrics["total_cost"]),
            traded_amount=sum(float(trade.amount) for trade in result.trades),
            trades_count=len(result.trades),
        )
        metrics[name] = m
        nav.write_parquet(out_dir / f"{name}_nav.parquet")
        kind = "ablation" if name.startswith("A_") else "portfolio_compare"
        strategies[name] = {
            "name": name, "kind": kind, "config": config,
            "metrics": m, "result_location": str(out_dir / f"{name}.json"),
        }
        (out_dir / f"{name}.json").write_text(
            json.dumps(strategies[name], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    pool_version = "etf" + str(len(symbols)) + "-" + hashlib.sha256(
        ",".join(sorted(symbols)).encode("utf-8")
    ).hexdigest()[:8]
    data_version = f"ohlcv_max={calendar_all[-1]}|research={research_version}"
    code_version = _git_version()
    records = []
    for name, item in strategies.items():
        m = item["metrics"]
        records.append({
            "experiment_id": make_experiment_id(
                name, start, end, code, milestone=milestone, tag=run_tag,
            ),
            "kind": item["kind"],
            "code_version": code_version,
            "data_version": data_version,
            "pool_version": pool_version,
            "config_json": json.dumps({
                **item["config"],
                "period_start": str(start),
                "period_end": str(end),
                "initial_cash": settings.get("backtest", {}).get("initial_cash"),
                "cost_scenario": settings.get("trading_cost", {}).get("scenario"),
                "research_price_version": research_version,
            }, ensure_ascii=False),
            "cost_scenario": settings.get("trading_cost", {}).get("scenario"),
            "purpose": purpose,
            "result_location": item["result_location"],
            "status": "ok",
            "conclusion": (
                f"年化 {m['annual_return']:.2%}, 波动 {m['annual_vol']:.2%}, "
                f"最大回撤 {m['max_drawdown']:.2%}, "
                f"换手 {m['turnover']:.2f}, 费用 {m['fees']:.2f}; "
                "描述性结果, 不设优劣门槛"
                if (
                    m["annual_return"] is not None
                    and m["turnover"] is not None
                ) else "样本不足"
            ),
            "mode": "research",
            "started_at": started_at,
            "finished_at": datetime.now(),
        })

    comparison = {
        "run_id": run_id,
        "period": {"start": str(start), "end": str(end), "data_start": str(data_start)},
        "cost_scenario": settings.get("trading_cost", {}).get("scenario"),
        "research_price_version": research_version,
        "data_version": data_version,
        "code_version": code_version,
        "purpose": purpose,
        "strategies": {name: item["metrics"] for name, item in strategies.items()},
        "notes": [
            f"{data_start} 起为指标/池预热; 计分 {start}–{end}",
            "A 为月度研究代理: 月末 daily 宏观+池+优化目标, T+1 开盘; "
            "不含账户层调仓/固定窗口预交易 ATR",
            "B0/B1 为固定研究 SAA; A/F 使用 19 只 ETF 研究池 (产品范围差异已披露)",
            "A/F 指标需要预热; 早期可能空仓; 测试集使用与否见 purpose",
            "描述性结果; 不设收益/夏普门槛, 不据此自动启用策略",
        ],
    }
    (out_dir / "comparison.json").write_text(
        json.dumps(comparison, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    lines = [
        f"# {milestone} 组合对照 {run_id}", "",
        f"期间 {start} → {end} | 成本 {comparison['cost_scenario']} | "
        f"研究价格 {research_version}", "",
        "| 策略 | 年化 | 波动 | 最大回撤 | 换手 | 费用 | 期末净值 | 成交 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, m in comparison["strategies"].items():
        lines.append(
            f"| {name} | {m['annual_return']:.2%} | {m['annual_vol']:.2%} | "
            f"{m['max_drawdown']:.2%} | {m['turnover']:.2f} | {m['fees']:,.2f} | "
            f"{m['final_nav']:,.2f} | {m['trades']} |"
        )
    lines.extend(["", "说明: " + "; ".join(comparison["notes"])])
    (out_dir / "comparison.md").write_text("\n".join(lines), encoding="utf-8")

    return {
        "run_id": run_id, "out_dir": str(out_dir),
        "comparison": comparison, "strategies": strategies,
        "experiments": records,
    }


def yaml_load_registry() -> dict:
    import yaml

    path = Path(__file__).resolve().parents[2] / "config" / "factor_registry.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))

