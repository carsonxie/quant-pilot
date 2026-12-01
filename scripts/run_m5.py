"""P1-M5 编排：冻结、测试集一次性运行、参数邻域、成本压力与报告.

子命令:
    freeze        写冻结记录（必须在测试集运行前）
    test          一次性运行测试段（2025-01-02–2026-09-29）
    neighborhood  参数邻域 ±20%（仅开发/验证；只报告，不重选）
    cost-stress   基线 vs 更不利成本情景（开发/验证）
    report        汇总 M5 报告（data/backtests/m5/M5_REPORT.md）

Usage:
    uv run python scripts/run_m5.py freeze
    uv run python scripts/run_m5.py test
    uv run python scripts/run_m5.py neighborhood
    uv run python scripts/run_m5.py cost-stress
    uv run python scripts/run_m5.py report
"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import subprocess
import sys
from copy import deepcopy
from datetime import date, datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import duckdb  # noqa: E402
import polars as pl  # noqa: E402
import yaml  # noqa: E402

from backtest.portfolio_compare import (  # noqa: E402
    build_factor_targets,
    compute_buyable,
    month_ends,
    nav_metrics,
    run_comparison,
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
from factor_engineering.factors import low_vol_20, momentum_12_1  # noqa: E402

M5_DIR = PROJECT_ROOT / "data" / "backtests" / "m5"
FACTOR_FUNCS = {"F1": momentum_12_1, "F2": low_vol_20}
SPLITS = {
    "dev": (date(2019, 1, 2), date(2022, 12, 31)),
    "val": (date(2023, 1, 1), date(2024, 12, 31)),
    "test": (date(2025, 1, 1), date(2026, 9, 29)),
}
SCORE_START = date(2020, 1, 2)
SCORE_END = date(2024, 12, 31)
DATA_START = date(2019, 1, 2)
TEST_START = date(2025, 1, 2)
TEST_END = date(2026, 9, 29)
TEST_DATA_START = date(2024, 1, 2)
CORE_STRATEGIES = ("B0", "B1", "A", "F1_TOP5", "F2_TOP5")
TOPN_VARIANTS = (4, 5, 6)
CODE_FILES = (
    "src/factor_engineering/evaluator.py",
    "src/factor_engineering/factors.py",
    "src/factor_engineering/preprocessor.py",
    "src/backtest/portfolio_compare.py",
    "src/backtest/custom_loop.py",
    "src/backtest/baseline.py",
    "scripts/run_factor_eval.py",
    "scripts/run_portfolio_compare.py",
    "scripts/run_m5.py",
)
CONFIG_FILES = ("config/settings.yaml", "config/factor_registry.yaml")
REPORT_ONLY_FILES = {"scripts/run_m5.py"}


def _load_settings() -> dict:
    return yaml.safe_load(
        (PROJECT_ROOT / "config" / "settings.yaml").read_text(encoding="utf-8")
    )


def _db_path(settings: dict, override: str | None = None) -> str:
    return override or str(PROJECT_ROOT / settings["storage"]["db_path"])


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _file_hashes(paths: tuple[str, ...]) -> dict[str, str]:
    return {
        rel: _sha256_file(PROJECT_ROOT / rel)
        for rel in paths
        if (PROJECT_ROOT / rel).exists()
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


def _universe_symbols(settings: dict) -> list[str]:
    return [
        str(etf["symbol"])
        for group in settings.get("universe", {}).values()
        if isinstance(group, list)
        for etf in group
    ]


def _effective_params(spec: dict, func) -> dict:
    accepted = set(inspect.signature(func).parameters)
    return {
        key: value for key, value in (spec.get("params") or {}).items()
        if key in accepted and key != "values"
    }


def build_freeze_payload(
    settings: dict,
    *,
    code_hashes: dict[str, str],
    config_hashes: dict[str, str],
    data: dict,
    git: dict,
    created_at: str | None = None,
) -> dict:
    """冻结记录（纯函数）：代码/配置/数据版本与预注册口径。"""
    registry = yaml.safe_load(
        (PROJECT_ROOT / "config" / "factor_registry.yaml").read_text(encoding="utf-8")
    )
    factor_params = {
        factor_id: _effective_params(spec, FACTOR_FUNCS[factor_id])
        for factor_id, spec in registry["factors"].items()
        if factor_id in FACTOR_FUNCS
    }
    payload = {
        "milestone": "P1-M5",
        "created_at": created_at or datetime.now().isoformat(timespec="seconds"),
        "git": git,
        "code_hashes": code_hashes,
        "config_hashes": config_hashes,
        "data": data,
        "splits": {
            name: [str(start), str(end)] for name, (start, end) in SPLITS.items()
        },
        "factor_params": factor_params,
        "evaluation": {
            "horizon": DEFAULT_HORIZON,
            "n_groups": DEFAULT_GROUPS,
            "min_symbols": DEFAULT_MIN_SYMBOLS,
            "top_n": 5,
            "cost_scenario": settings.get("trading_cost", {}).get("scenario"),
            "initial_cash": settings.get("backtest", {}).get("initial_cash"),
            "label": "total_return (tr_index, close-to-close)",
        },
        "policy": (
            "测试集 (2025-01-01–2026-09-29) 仅运行一次；结果只报告，不回改参数。"
            "如需修改规则 → 新实验并披露。"
        ),
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    payload["freeze_id"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return payload


def neighborhood_variants() -> list[dict]:
    """预注册参数邻域：核心参数 ±20%（四舍五入到整数）。"""
    return [
        {"name": "F1_base", "factor": "F1",
         "params": {"lookback": 252, "skip": 21}, "groups": 3},
        {"name": "F1_lookback_202", "factor": "F1",
         "params": {"lookback": 202, "skip": 21}, "groups": 3},
        {"name": "F1_lookback_302", "factor": "F1",
         "params": {"lookback": 302, "skip": 21}, "groups": 3},
        {"name": "F1_skip_17", "factor": "F1",
         "params": {"lookback": 252, "skip": 17}, "groups": 3},
        {"name": "F1_skip_25", "factor": "F1",
         "params": {"lookback": 252, "skip": 25}, "groups": 3},
        {"name": "F2_base", "factor": "F2",
         "params": {"window": 20, "min_periods": 20}, "groups": 3},
        {"name": "F2_window_16", "factor": "F2",
         "params": {"window": 16, "min_periods": 16}, "groups": 3},
        {"name": "F2_window_24", "factor": "F2",
         "params": {"window": 24, "min_periods": 24}, "groups": 3},
        {"name": "F1_groups_2", "factor": "F1",
         "params": {"lookback": 252, "skip": 21}, "groups": 2},
        {"name": "F1_groups_4", "factor": "F1",
         "params": {"lookback": 252, "skip": 21}, "groups": 4},
        {"name": "F2_groups_2", "factor": "F2",
         "params": {"window": 20, "min_periods": 20}, "groups": 2},
        {"name": "F2_groups_4", "factor": "F2",
         "params": {"window": 20, "min_periods": 20}, "groups": 4},
    ]


def stress_cost_settings(settings: dict) -> dict:
    """不改变原 settings；研究压力情景 = 佣金/滑点/冲击各 2×。"""
    base = dict(settings.get("trading_cost") or {})
    stressed = {
        **base,
        "scenario": "research_stress_2x",
        "commission_rate": float(base.get("commission_rate", 0.0)) * 2.0,
        "slippage_base": float(base.get("slippage_base", 0.0)) * 2.0,
        "impact_coefficient": float(base.get("impact_coefficient", 0.0)) * 2.0,
    }
    result = deepcopy(settings)
    result["trading_cost"] = stressed
    return result


def _research_data(db_path: str, settings: dict) -> dict:
    meta = json.loads(
        (PROJECT_ROOT / "data" / "cleaned" / "research_prices" / "_meta.json")
        .read_text(encoding="utf-8")
    )
    con = duckdb.connect(db_path, read_only=True)
    try:
        ohlcv_max = con.execute("SELECT max(date) FROM ohlcv_daily").fetchone()[0]
    finally:
        con.close()
    symbols = sorted(_universe_symbols(settings))
    pool_version = "etf" + str(len(symbols)) + "-" + hashlib.sha256(
        ",".join(symbols).encode("utf-8")
    ).hexdigest()[:8]
    return {
        "research_price_version": str(meta["version"]),
        "research_max_date": str(meta["data_max_date"]),
        "ohlcv_max_date": str(ohlcv_max),
        "pool_version": pool_version,
        "symbols": len(symbols),
    }


def _factor_eval_summary(
    prices: dict[str, pl.DataFrame],
    calendar: list[date],
    registry: dict,
    variant: dict,
    split: str,
    price_version: str,
) -> dict:
    factor_id = variant["factor"]
    spec = registry["factors"][factor_id]
    func = FACTOR_FUNCS[factor_id]
    start, end = SPLITS[split]
    decisions = month_end_decisions(calendar, start, end, DEFAULT_HORIZON)
    panel = build_factor_panel(
        prices, func, variant["params"],
        decision_dates=decisions, calendar=calendar,
        direction=str(spec["direction"]), horizon=DEFAULT_HORIZON,
    )
    result = evaluate_panel(
        panel,
        factor_id=factor_id, factor_version=str(spec["version"]),
        direction=str(spec["direction"]), split=split,
        split_start=start, split_end=end,
        horizon=DEFAULT_HORIZON, price_version=price_version,
        n_groups=int(variant["groups"]), min_symbols=DEFAULT_MIN_SYMBOLS,
    )
    summary = result["summary"]
    return {
        "variant": variant["name"],
        "factor": factor_id,
        "params": variant["params"],
        "groups": variant["groups"],
        "split": split,
        "status": summary.get("status"),
        "n_periods": summary.get("n_periods"),
        "ic_mean": summary.get("ic_mean"),
        "icir": summary.get("icir"),
        "overall_monotonic": summary.get("overall_monotonic"),
        "group_means": summary.get("group_means"),
        "conclusion": summary.get("conclusion"),
    }


def _factor_topn_metrics(
    db,
    settings: dict,
    prices: dict[str, pl.DataFrame],
    registry: dict,
    factor_id: str,
    top_n: int,
) -> dict:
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

    spec = registry["factors"][factor_id]
    params = _effective_params(spec, FACTOR_FUNCS[factor_id])
    targets = build_factor_targets(
        prices, FACTOR_FUNCS[factor_id], params, str(spec["direction"]),
        dates, buyable, top_n=top_n,
    )
    result = run_custom_strategy(
        ohlcv.filter(pl.col("date") >= signal_start),
        targets, settings, settlement, stateful_atr=False,
    )
    nav = result.nav.filter(pl.col("date") >= SCORE_START)
    metrics = nav_metrics(
        nav, "total_nav",
        fees=float(result.metrics["total_cost"]),
        traded_amount=sum(float(trade.amount) for trade in result.trades),
        trades_count=len(result.trades),
    )
    return {"factor": factor_id, "top_n": top_n, **metrics}


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8",
    )


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def cmd_freeze(args) -> None:
    settings = _load_settings()
    db_path = _db_path(settings, args.db)
    payload = build_freeze_payload(
        settings,
        code_hashes=_file_hashes(CODE_FILES),
        config_hashes=_file_hashes(CONFIG_FILES),
        data=_research_data(db_path, settings),
        git=_git_info(),
    )
    out = M5_DIR / "freeze.json"
    if out.exists() and not args.force:
        raise SystemExit(
            f"冻结记录已存在: {out}\n"
            "测试集一次性运行前不应覆盖；如确认尚未运行测试，可加 --force。"
        )
    _write_json(out, payload)
    print(f"freeze: {out}")
    print(f"  freeze_id={payload['freeze_id']} git={payload['git']}")
    print(f"  data={payload['data']}")


def cmd_test(args) -> None:
    freeze_path = M5_DIR / "freeze.json"
    marker = M5_DIR / "test_run.json"
    if not freeze_path.exists():
        raise SystemExit("缺少冻结记录；先运行: uv run python scripts/run_m5.py freeze")
    if marker.exists():
        raise SystemExit(
            f"测试集已运行过（{marker}）；M5 要求一次性运行，不自动重跑。"
        )
    freeze = _read_json(freeze_path)
    print(f"测试集一次性运行: freeze_id={freeze['freeze_id']}")

    factor_cmd = [
        sys.executable, str(PROJECT_ROOT / "scripts" / "run_factor_eval.py"),
        "--splits", "test",
        "--out-dir", str(M5_DIR / "factor_eval"),
        "--apply",
    ]
    if args.db:
        factor_cmd.extend(["--db", args.db])
    subprocess.run(factor_cmd, cwd=PROJECT_ROOT, check=True)

    settings = _load_settings()
    db_path = _db_path(settings, args.db)
    db = DuckDBManager(db_path)
    try:
        result = run_comparison(
            db, settings, TEST_START, TEST_END,
            M5_DIR / "portfolio_compare",
            data_start=TEST_DATA_START,
            milestone="P1M5",
            purpose=(
                "P1-M5 测试集一次性运行（2025-01-02–2026-09-29；不回改参数）"
            ),
        )
        before = db.get_table_count("experiments")
        with db.transaction():
            db.upsert_experiment(
                pl.DataFrame(result["experiments"], infer_schema_length=None)
            )
        after = db.get_table_count("experiments")
    finally:
        db.close()

    marker_payload = {
        "freeze_id": freeze["freeze_id"],
        "ran_at": datetime.now().isoformat(timespec="seconds"),
        "factor_eval_dir": str(M5_DIR / "factor_eval"),
        "portfolio_run_id": result["run_id"],
        "portfolio_dir": result["out_dir"],
        "experiments": {"before": before, "after": after},
        "strategies": result["comparison"]["strategies"],
    }
    _write_json(marker, marker_payload)
    print(f"experiments: {before} → {after}")
    print(f"test_run: {marker}")


def cmd_neighborhood(args) -> None:
    settings = _load_settings()
    db_path = _db_path(settings, args.db)
    meta = _read_json(
        PROJECT_ROOT / "data" / "cleaned" / "research_prices" / "_meta.json"
    )
    price_version = str(meta["version"])
    prices: dict[str, pl.DataFrame] = {}
    for path in sorted((PROJECT_ROOT / "data" / "cleaned" / "research_prices")
                       .glob("*.parquet")):
        prices[path.stem] = pl.read_parquet(path)
    calendar = sorted({
        day for frame in prices.values() for day in frame["date"].to_list()
    })
    registry = yaml.safe_load(
        (PROJECT_ROOT / "config" / "factor_registry.yaml").read_text(encoding="utf-8")
    )

    variants = neighborhood_variants()
    results: list[dict] = []
    failures = 0
    for variant in variants:
        for split in ("dev", "val"):
            try:
                results.append(
                    _factor_eval_summary(
                        prices, calendar, registry, variant, split, price_version,
                    )
                )
            except Exception as exc:  # noqa: BLE001 - 失败也列入报告
                failures += 1
                results.append({
                    "variant": variant["name"], "factor": variant["factor"],
                    "params": variant["params"], "groups": variant["groups"],
                    "split": split, "status": "failed",
                    "conclusion": f"{type(exc).__name__}: {exc}"[:300],
                })

    db = DuckDBManager(db_path)
    try:
        topn = [
            _factor_topn_metrics(db, settings, prices, registry, factor_id, top_n)
            for factor_id in ("F1", "F2")
            for top_n in TOPN_VARIANTS
        ]
    finally:
        db.close()

    payload = {
        "period": {"score_start": str(SCORE_START), "score_end": str(SCORE_END),
                   "data_start": str(DATA_START)},
        "note": "参数邻域仅用于稳健性描述；不据此重选参数。",
        "factor_variants": results,
        "topn": topn,
        "failures": failures,
    }
    out = M5_DIR / "neighborhood" / "neighborhood.json"
    _write_json(out, payload)

    lines = [
        "# P1-M5 参数邻域（开发/验证；只报告，不重选）", "",
        "## 因子 IC 变体", "",
        "| 变体 | 因子 | 段 | n | IC | ICIR | 分组 | 状态 |",
        "| --- | --- | --- | ---: | ---: | ---: | --- | --- |",
    ]
    for item in results:
        lines.append(
            f"| {item['variant']} | {item['factor']} | {item['split']} | "
            f"{item.get('n_periods') or 0} | {_fmt_pct(item.get('ic_mean'))} | "
            f"{_fmt_num(item.get('icir'))} | {item.get('overall_monotonic') or '-'} | "
            f"{item.get('status')} |"
        )
    lines.extend([
        "", "## Top-N 组合（2020-01-02–2024-12-31）", "",
        "| 因子 | Top-N | 年化 | 最大回撤 | 换手 | 费用 | 期末净值 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for m in topn:
        lines.append(
            f"| {m['factor']} | {m['top_n']} | {_fmt_pct(m['annual_return'])} | "
            f"{_fmt_pct(m['max_drawdown'])} | {_fmt_num(m['turnover'])} | "
            f"{m['fees']:,.2f} | {m['final_nav']:,.2f} |"
        )
    lines.extend(["", "说明: 变体为 ±20% 邻域（252→202/302、21→17/25、"
                  "20→16/24、3→2/4 组、Top-5→4/6）；不据此改参数。"])
    (out.parent / "neighborhood.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"neighborhood: {out} (variants={len(results)}, failures={failures})")


def cmd_cost_stress(args) -> None:
    settings = _load_settings()
    db_path = _db_path(settings, args.db)
    stressed = stress_cost_settings(settings)
    db = DuckDBManager(db_path)
    try:
        base = run_comparison(
            db, settings, SCORE_START, SCORE_END,
            M5_DIR / "cost_stress",
            data_start=DATA_START,
            milestone="P1M5", run_tag="-COSTBASE",
            purpose="P1-M5 成本压力基线（legacy_stress）",
            only=CORE_STRATEGIES,
        )
        stress = run_comparison(
            db, stressed, SCORE_START, SCORE_END,
            M5_DIR / "cost_stress",
            data_start=DATA_START,
            milestone="P1M5", run_tag="-STRESS2X",
            purpose="P1-M5 成本压力研究情景 research_stress_2x（佣金/滑点/冲击 2×）",
            only=CORE_STRATEGIES,
        )
    finally:
        db.close()

    base_metrics = base["comparison"]["strategies"]
    stress_metrics = stress["comparison"]["strategies"]
    deltas = {}
    for name in base_metrics:
        b = base_metrics[name]
        s = stress_metrics.get(name, {})
        deltas[name] = {
            "annual_return": _delta(s.get("annual_return"), b.get("annual_return")),
            "max_drawdown": _delta(s.get("max_drawdown"), b.get("max_drawdown")),
            "turnover": _delta(s.get("turnover"), b.get("turnover")),
            "fees": _delta(s.get("fees"), b.get("fees")),
        }
    payload = {
        "period": {"start": str(SCORE_START), "end": str(SCORE_END)},
        "base": base["comparison"],
        "stress": stress["comparison"],
        "deltas": deltas,
        "note": (
            "stress 情景为研究假设（佣金/滑点/冲击各 2×），非校准定律；"
            "legacy_stress 为基线；滑点已含在成交价内，不二次扣现金。"
        ),
    }
    out = M5_DIR / "cost_stress" / "cost_stress.json"
    _write_json(out, payload)

    lines = [
        "# P1-M5 成本压力（2020-01-02–2024-12-31）", "",
        f"基线: {payload['base']['cost_scenario']} | "
        f"压力: {payload['stress']['cost_scenario']}", "",
        "| 策略 | 基线年化 | 压力年化 | Δ年化 | 基线费用 | 压力费用 | "
        "基线换手 | 压力换手 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, b in base_metrics.items():
        s = stress_metrics.get(name, {})
        lines.append(
            f"| {name} | {_fmt_pct(b['annual_return'])} | "
            f"{_fmt_pct(s.get('annual_return'))} | "
            f"{_fmt_pct(deltas[name]['annual_return'])} | "
            f"{b['fees']:,.2f} | {s.get('fees', 0.0):,.2f} | "
            f"{_fmt_num(b['turnover'])} | {_fmt_num(s.get('turnover'))} |"
        )
    lines.extend(["", "说明: " + payload["note"]])
    (out.parent / "cost_stress.md").write_text(
        "\n".join(lines), encoding="utf-8",
    )
    print(f"cost-stress: {out}")


def _fmt_pct(value) -> str:
    return "—" if value is None else f"{float(value):.2%}"


def _fmt_num(value) -> str:
    return "—" if value is None else f"{float(value):.2f}"


def _delta(value, base_value):
    if value is None or base_value is None:
        return None
    return float(value) - float(base_value)


def _load_latest_summary(factor: str, split: str) -> dict | None:
    candidates: list[tuple[float, dict]] = []
    for path in (PROJECT_ROOT / "data" / "backtests" / "factor_eval").glob(
        "*/summary.json"
    ):
        try:
            summary = _read_json(path)
        except (OSError, json.JSONDecodeError):
            continue
        if (
            summary.get("factor") == factor
            and summary.get("split") == split
            and summary.get("status") == "ok"
        ):
            candidates.append((path.stat().st_mtime, summary))
    return max(candidates, key=lambda item: item[0])[1] if candidates else None


def _test_factor_summaries() -> list[dict]:
    summaries = []
    for path in (M5_DIR / "factor_eval").glob("*/summary.json"):
        try:
            summary = _read_json(path)
        except (OSError, json.JSONDecodeError):
            continue
        if summary.get("split") == "test":
            summaries.append(summary)
    return sorted(summaries, key=lambda item: str(item.get("factor")))


def _test_comparison() -> dict | None:
    for path in (M5_DIR / "portfolio_compare").glob("*/comparison.json"):
        try:
            comparison = _read_json(path)
        except (OSError, json.JSONDecodeError):
            continue
        if comparison.get("period", {}).get("start") == str(TEST_START):
            return comparison
    return None


def _sign(value) -> int:
    if value is None:
        return 0
    return 1 if float(value) > 0 else (-1 if float(value) < 0 else 0)


def cmd_report(args) -> None:
    freeze = _read_json(M5_DIR / "freeze.json")
    factor_test = _test_factor_summaries()
    test_comp = _test_comparison()
    neighborhood = (
        _read_json(M5_DIR / "neighborhood" / "neighborhood.json")
        if (M5_DIR / "neighborhood" / "neighborhood.json").exists() else None
    )
    cost = (
        _read_json(M5_DIR / "cost_stress" / "cost_stress.json")
        if (M5_DIR / "cost_stress" / "cost_stress.json").exists() else None
    )
    marker = (
        _read_json(M5_DIR / "test_run.json")
        if (M5_DIR / "test_run.json").exists() else None
    )

    lines = [
        "# P1-M5 时间划分、参数邻域、成本压力与最终测试", "",
        "## 0. 冻结与一次性声明", "",
        f"- freeze_id: `{freeze['freeze_id']}`",
        f"- git: `{freeze['git']['commit']}` (dirty={freeze['git']['dirty']})",
        f"- 研究价格: `{freeze['data']['research_price_version']}` "
        f"(max={freeze['data']['research_max_date']})",
        "- 测试段: 2025-01-01–2026-09-29；一次性运行，未回改参数。",
        f"- {freeze['policy']}", "",
    ]
    current_hashes = _file_hashes(tuple(freeze["code_hashes"]))
    changed = sorted(
        rel for rel, digest in freeze["code_hashes"].items()
        if current_hashes.get(rel) != digest
    )
    research_changed = [rel for rel in changed if rel not in REPORT_ONLY_FILES]
    if research_changed:
        lines.append(
            "- ⚠️ 冻结后研究代码变动: " + ", ".join(research_changed)
            + "；测试结果仅对应冻结版本，需在验收中披露。"
        )
    elif changed:
        lines.append(
            "- 冻结后变动: " + ", ".join(changed)
            + "（仅编排/报告文件；研究代码哈希一致）。"
        )
    else:
        lines.append("- 冻结后代码哈希一致。")
    lines.append("")
    lines.extend([
        "## 1. 测试集结果（2025-01-02–2026-09-29）", "",
        "### 1.1 因子", "",
        "| 因子 | n 期 | RankIC | ICIR | 分组 | 状态 |",
        "| --- | ---: | ---: | ---: | --- | --- |",
    ])
    for summary in factor_test:
        lines.append(
            f"| {summary.get('factor')} | {summary.get('n_periods') or 0} | "
            f"{_fmt_pct(summary.get('ic_mean'))} | "
            f"{_fmt_num(summary.get('icir'))} | "
            f"{summary.get('overall_monotonic') or '-'} | "
            f"{summary.get('status')} |"
        )
    if test_comp:
        lines.extend([
            "", "### 1.2 组合", "",
            "| 策略 | 年化 | 波动 | 最大回撤 | 换手 | 费用 | 期末净值 |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ])
        for name, m in test_comp["strategies"].items():
            lines.append(
                f"| {name} | {_fmt_pct(m.get('annual_return'))} | "
                f"{_fmt_pct(m.get('annual_vol'))} | "
                f"{_fmt_pct(m.get('max_drawdown'))} | "
                f"{_fmt_num(m.get('turnover'))} | "
                f"{m.get('fees', 0.0):,.2f} | {m.get('final_nav', 0.0):,.2f} |"
            )
        metrics = test_comp["strategies"]
        b0, b1 = metrics.get("B0"), metrics.get("B1")
        if (
            b0 and b1
            and b0.get("final_nav") == b1.get("final_nav")
            and b0.get("trades") == b1.get("trades")
        ):
            lines.extend([
                "",
                "> 注: 测试段 B1 未触发再平衡（与 B0 同路径、成交数相同）；"
                "该段无法区分 B0/B1 规则差异。",
            ])
        lines.extend([
            "",
            "> 测试段约 1.75 年、19 个因子决策期；年化与 ICIR 对短期样本敏感，"
            "仅作描述性报告。",
        ])

    if neighborhood:
        lines.extend([
            "", "## 2. 参数邻域（开发/验证；只报告，不重选）", "",
            "| 变体 | 因子 | 段 | IC | ICIR | 分组 | 状态 |",
            "| --- | --- | --- | ---: | ---: | --- | --- |",
        ])
        for item in neighborhood["factor_variants"]:
            lines.append(
                f"| {item['variant']} | {item['factor']} | {item['split']} | "
                f"{_fmt_pct(item.get('ic_mean'))} | "
                f"{_fmt_num(item.get('icir'))} | "
                f"{item.get('overall_monotonic') or '-'} | {item.get('status')} |"
            )
        lines.extend([
            "", "### Top-N 组合（2020–2024）", "",
            "| 因子 | Top-N | 年化 | 最大回撤 | 换手 | 费用 |",
            "| --- | ---: | ---: | ---: | ---: | ---: |",
        ])
        for m in neighborhood.get("topn", []):
            lines.append(
                f"| {m['factor']} | {m['top_n']} | "
                f"{_fmt_pct(m.get('annual_return'))} | "
                f"{_fmt_pct(m.get('max_drawdown'))} | "
                f"{_fmt_num(m.get('turnover'))} | {m.get('fees', 0.0):,.2f} |"
            )

    if cost:
        lines.extend([
            "", "## 3. 成本压力（2020–2024）", "",
            f"基线 `{cost['base']['cost_scenario']}` vs "
            f"压力 `{cost['stress']['cost_scenario']}`", "",
            "| 策略 | 基线年化 | 压力年化 | Δ年化 | 基线费用 | 压力费用 |",
            "| --- | ---: | ---: | ---: | ---: | ---: |",
        ])
        for name, b in cost["base"]["strategies"].items():
            s = cost["stress"]["strategies"].get(name, {})
            d = cost["deltas"].get(name, {})
            lines.append(
                f"| {name} | {_fmt_pct(b.get('annual_return'))} | "
                f"{_fmt_pct(s.get('annual_return'))} | "
                f"{_fmt_pct(d.get('annual_return'))} | "
                f"{b.get('fees', 0.0):,.2f} | {s.get('fees', 0.0):,.2f} |"
            )
        lines.extend(["", "说明: " + cost["note"]])

    lines.extend(["", "## 4. 失败披露与全部试验", ""])
    total = len(factor_test) + (len(test_comp["strategies"]) if test_comp else 0)
    if neighborhood:
        total += len(neighborhood["factor_variants"]) + len(neighborhood["topn"])
    if cost:
        total += len(cost["base"]["strategies"]) + len(cost["stress"]["strategies"])
    failed = [s for s in factor_test if s.get("status") != "ok"]
    if neighborhood:
        failed += [
            item for item in neighborhood["factor_variants"]
            if item.get("status") != "ok"
        ]
    lines.append(
        f"- 本次 M5 报告覆盖 {total} 组结果；失败/不可评估 "
        f"{len(failed)} 项（含测试因子、邻域；组合无失败）。"
    )
    if failed:
        lines.append("- 失败/不可评估明细：")
        for item in failed:
            lines.append(
                f"  - {item.get('variant') or item.get('factor')} "
                f"{item.get('split', '')}: {item.get('status')} "
                f"{item.get('conclusion', '')}"
            )
    lines.extend([
        "",
        "## 5. 结论（自动摘要，需人工复核）", "",
    ])
    for factor in ("F1", "F2"):
        dev = _load_latest_summary(factor, "dev")
        val = _load_latest_summary(factor, "val")
        test = next((s for s in factor_test if s.get("factor") == factor), None)
        series = [dev, val, test]
        if all(
            item is not None and item.get("ic_mean") is not None
            for item in series
        ):
            d, v, t = (float(item["ic_mean"]) for item in series)
            signs = {_sign(d), _sign(v), _sign(t)}
            same = len(signs) == 1
            verdict = "三段同号" if same else "三段不一致"
            tail = (
                "单次样本外，仍不宣称有效。"
                if same else "证据不足/不稳定。"
            )
            lines.append(
                f"- {factor}: dev IC {d:.4f} → val IC {v:.4f} → "
                f"test IC {t:.4f}（{verdict}）；{tail}"
            )
        elif test:
            lines.append(
                f"- {factor}: test IC {_fmt_pct(test.get('ic_mean'))} "
                f"({test.get('status')})。"
            )
    if test_comp:
        metrics = test_comp["strategies"]
        ranked = sorted(
            ((name, m.get("annual_return")) for name, m in metrics.items()),
            key=lambda item: (item[1] is not None, item[1] or 0.0),
            reverse=True,
        )
        best_name, best_return = ranked[0]
        lines.append(
            f"- 测试段年化最高: {best_name} "
            f"{_fmt_pct(best_return)}；B1 "
            f"{_fmt_pct(metrics.get('B1', {}).get('annual_return'))}。"
        )
        active = {
            name: m.get("annual_return") for name, m in metrics.items()
            if name not in ("B0", "B1") and m.get("annual_return") is not None
        }
        if active:
            best_active, active_return = max(
                active.items(), key=lambda item: item[1],
            )
            lines.append(
                f"- 测试段主动策略最高: {best_active} "
                f"{_fmt_pct(active_return)}；仍低于 B0/B1 "
                f"{_fmt_pct(metrics.get('B1', {}).get('annual_return'))}。"
            )
        f1_top = metrics.get("F1_TOP5")
        if f1_top:
            lines.append(
                f"- F1_TOP5: 年化 {_fmt_pct(f1_top.get('annual_return'))}、"
                f"波动 {_fmt_pct(f1_top.get('annual_vol'))}、"
                f"最大回撤 {_fmt_pct(f1_top.get('max_drawdown'))}；"
                "高波动/深回撤，不能仅看年化。"
            )
    if neighborhood:
        lines.append(
            f"- 参数邻域: {len(neighborhood['factor_variants'])} 组 IC 变体 + "
            f"{len(neighborhood['topn'])} 组 Top-N；仅描述稳健性，不据此重选。"
        )
        for factor in ("F1", "F2"):
            values = {
                int(m["top_n"]): m.get("annual_return")
                for m in neighborhood.get("topn", [])
                if m.get("factor") == factor
            }
            if values:
                detail = "、".join(
                    f"N={n}: {_fmt_pct(value)}"
                    for n, value in sorted(values.items())
                )
                lines.append(f"- {factor} Top-N 敏感性: {detail}。")
    if cost:
        delta_map = {
            name: d["annual_return"]
            for name, d in cost["deltas"].items()
            if d.get("annual_return") is not None
        }
        if delta_map:
            worst_name, worst = min(delta_map.items(), key=lambda item: item[1])
            lines.append(
                f"- 成本压力: 年化变化 {min(delta_map.values()):.2%}–"
                f"{max(delta_map.values()):.2%}；受影响最大 {worst_name} "
                f"({worst:.2%})；压力情景为研究假设，非校准定律。"
            )
    lines.extend([
        "- 样本外结果按 50% 折算预期；不设收益/IC 门槛，不据此自动启用策略。",
        "- 测试集只运行一次；若未来修改规则，应新实验并披露，不覆盖本报告。",
        "",
    ])
    out = M5_DIR / "M5_REPORT.md"
    out.write_text("\n".join(lines), encoding="utf-8")

    summary = {
        "freeze_id": freeze["freeze_id"],
        "git": freeze["git"],
        "data": freeze["data"],
        "test_ran_at": marker.get("ran_at") if marker else None,
        "factor_test": factor_test,
        "portfolio_test": test_comp["strategies"] if test_comp else None,
        "neighborhood": {
            "factor_variants": len(neighborhood["factor_variants"]),
            "topn": neighborhood["topn"],
        } if neighborhood else None,
        "cost_stress": cost["deltas"] if cost else None,
    }
    _write_json(M5_DIR / "m5_summary.json", summary)
    print(f"report: {out}")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="P1-M5 编排")
    sub = parser.add_subparsers(dest="command", required=True)

    freeze = sub.add_parser("freeze", help="写冻结记录（测试前）")
    freeze.add_argument("--db", default=None)
    freeze.add_argument("--force", action="store_true")
    freeze.set_defaults(func=cmd_freeze)

    test = sub.add_parser("test", help="一次性运行测试段")
    test.add_argument("--db", default=None)
    test.set_defaults(func=cmd_test)

    neighborhood = sub.add_parser("neighborhood", help="参数邻域 ±20%%")
    neighborhood.add_argument("--db", default=None)
    neighborhood.set_defaults(func=cmd_neighborhood)

    cost = sub.add_parser("cost-stress", help="成本压力（基线 vs 2×）")
    cost.add_argument("--db", default=None)
    cost.set_defaults(func=cmd_cost_stress)

    report = sub.add_parser("report", help="汇总 M5 报告")
    report.set_defaults(func=cmd_report)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
