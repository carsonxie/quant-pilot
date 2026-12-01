"""P1-M3 因子评估 CLI：RankIC/ICIR + 小截面分组 + 实验落库.

默认 dry-run（只算 + 写报告）；`--apply` 才写 `experiments` 表。
默认只评估开发/验证段；测试段（2025–2026.09）仅供 P1-M5 一次性运行，
标签结束日不得越过段结束日（不提前使用测试数据）。

Usage:
    uv run python scripts/run_factor_eval.py              # 计算 + 报告
    uv run python scripts/run_factor_eval.py --apply      # 计算 + 写 experiments
    uv run python scripts/run_factor_eval.py --factors F1 --splits dev
    uv run python scripts/run_factor_eval.py --splits test  # P1-M5 一次性测试段
"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import polars as pl  # noqa: E402
import yaml  # noqa: E402

from factor_engineering.evaluator import (  # noqa: E402
    DEFAULT_GROUPS,
    DEFAULT_HORIZON,
    DEFAULT_MIN_SYMBOLS,
    build_factor_panel,
    evaluate_panel,
    make_experiment_id,
    month_end_decisions,
)
from factor_engineering.factors import low_vol_20, momentum_12_1  # noqa: E402

FACTOR_FUNCS = {"F1": momentum_12_1, "F2": low_vol_20}
SPLITS = {
    "dev": (date(2019, 1, 2), date(2022, 12, 31)),
    "val": (date(2023, 1, 1), date(2024, 12, 31)),
    "test": (date(2025, 1, 1), date(2026, 9, 29)),
}
PRICE_DIR = PROJECT_ROOT / "data" / "cleaned" / "research_prices"
OUT_ROOT = PROJECT_ROOT / "data" / "backtests" / "factor_eval"


def _git_version() -> str:
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=PROJECT_ROOT, text=True,
        ).strip()
        dirty = subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=PROJECT_ROOT, text=True,
        ).strip()
        return f"{commit}-dirty" if dirty else commit
    except (OSError, subprocess.CalledProcessError):
        return "dev"


def _code_hash() -> str:
    digest = hashlib.sha256()
    for name in ("evaluator.py", "factors.py", "preprocessor.py"):
        digest.update((PROJECT_ROOT / "src" / "factor_engineering" / name).read_bytes())
    return digest.hexdigest()


def _load_prices(price_dir: Path) -> tuple[dict[str, pl.DataFrame], list[date], str, str]:
    meta = json.loads((price_dir / "_meta.json").read_text(encoding="utf-8"))
    prices: dict[str, pl.DataFrame] = {}
    for path in sorted(price_dir.glob("*.parquet")):
        prices[path.stem] = pl.read_parquet(path)
    if not prices:
        raise SystemExit(f"研究价格为空: {price_dir}")
    calendar = sorted({
        day for frame in prices.values() for day in frame["date"].to_list()
    })
    return prices, calendar, meta["version"], str(max(calendar))


def _factor_params(spec: dict, func) -> dict:
    accepted = set(inspect.signature(func).parameters)
    return {
        key: value for key, value in (spec.get("params") or {}).items()
        if key in accepted and key != "values"
    }


def _write_result(
    out_dir: Path, summary: dict, timeseries: pl.DataFrame, panel: pl.DataFrame,
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    if not timeseries.is_empty():
        timeseries.write_csv(out_dir / "timeseries.csv")
    if not panel.is_empty():
        panel.write_parquet(out_dir / "panel.parquet")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="P1-M3 因子评估")
    parser.add_argument("--apply", action="store_true", help="写 experiments 表")
    parser.add_argument("--factors", nargs="*", default=["F1", "F2"])
    parser.add_argument("--splits", nargs="*", default=["dev", "val"])
    parser.add_argument("--prices-dir", default=str(PRICE_DIR))
    parser.add_argument("--out-dir", default=str(OUT_ROOT))
    parser.add_argument("--db", default=None)
    args = parser.parse_args()

    registry = yaml.safe_load(
        (PROJECT_ROOT / "config" / "factor_registry.yaml").read_text(encoding="utf-8")
    )
    prices, calendar, price_version, max_date = _load_prices(Path(args.prices_dir))
    code_version = _git_version()
    code_hash = _code_hash()
    pool_version = "etf" + str(len(prices)) + "-" + hashlib.sha256(
        ",".join(sorted(prices)).encode("utf-8")
    ).hexdigest()[:8]
    data_version = f"{price_version}|max={max_date}"

    records: list[dict] = []
    failed = 0
    if "test" in args.splits:
        print(
            "⚠️ 测试段（2025-01-01–2026-09-29）为 P1-M5 一次性运行: "
            "先确认冻结记录已生成; 结果只报告, 不回改参数。"
        )
    purpose = (
        "P1-M5 测试集一次性运行（2025-01-01–2026-09-29；不回改参数）"
        if "test" in args.splits
        else "P1-M3 RankIC/ICIR 首轮评估（开发/验证；不使用测试集）"
    )
    for factor_id in args.factors:
        spec = registry["factors"][factor_id]
        func = FACTOR_FUNCS[factor_id]
        params = _factor_params(spec, func)
        direction = str(spec["direction"])
        for split in args.splits:
            start, end = SPLITS[split]
            started_at = datetime.now()
            experiment_id = make_experiment_id(
                factor_id, str(spec["version"]), split,
                DEFAULT_HORIZON, price_version, code_hash,
            )
            out_dir = Path(args.out_dir) / experiment_id
            try:
                decisions = month_end_decisions(
                    calendar, start, end, DEFAULT_HORIZON,
                )
                panel = build_factor_panel(
                    prices, func, params,
                    decision_dates=decisions, calendar=calendar,
                    direction=direction, horizon=DEFAULT_HORIZON,
                )
                result = evaluate_panel(
                    panel,
                    factor_id=factor_id, factor_version=str(spec["version"]),
                    direction=direction, split=split,
                    split_start=start, split_end=end,
                    horizon=DEFAULT_HORIZON, price_version=price_version,
                    n_groups=DEFAULT_GROUPS, min_symbols=DEFAULT_MIN_SYMBOLS,
                )
                summary = result["summary"]
                summary.update({
                    "experiment_id": experiment_id,
                    "code_version": code_version,
                    "pool_version": pool_version,
                    "data_version": data_version,
                    "params": params,
                })
                _write_result(out_dir, summary, result["timeseries"], panel)
                status = summary["status"]
                conclusion = summary["conclusion"]
                print(
                    f"{factor_id} {split}: n={summary['n_periods']} "
                    f"IC={summary['ic_mean']} ICIR={summary['icir']} "
                    f"groups={summary['overall_monotonic']} status={status}"
                )
            except Exception as exc:  # noqa: BLE001 - 失败实验同样留痕
                failed += 1
                status = "failed"
                conclusion = f"运行失败: {type(exc).__name__}: {exc}"[:500]
                summary = {
                    "experiment_id": experiment_id, "factor": factor_id,
                    "split": split, "status": status, "conclusion": conclusion,
                    "error": conclusion,
                }
                _write_result(out_dir, summary, pl.DataFrame(), pl.DataFrame())
                print(f"{factor_id} {split}: FAILED {conclusion}")
            records.append({
                "experiment_id": experiment_id,
                "kind": "factor_eval",
                "code_version": code_version,
                "data_version": data_version,
                "pool_version": pool_version,
                "config_json": json.dumps({
                    "factor": factor_id,
                    "version": spec["version"],
                    "direction": direction,
                    "params": params,
                    "split": split,
                    "split_start": str(start),
                    "split_end": str(end),
                    "horizon": DEFAULT_HORIZON,
                    "price_version": price_version,
                    "label": "total_return (tr_index, close-to-close)",
                    "n_groups": DEFAULT_GROUPS,
                    "min_symbols": DEFAULT_MIN_SYMBOLS,
                    "code_hash": code_hash[:8],
                }, ensure_ascii=False),
                "cost_scenario": None,
                "purpose": purpose,
                "result_location": str(out_dir),
                "status": status,
                "conclusion": conclusion,
                "mode": "research",
                "started_at": started_at,
                "finished_at": datetime.now(),
                "error": conclusion if status == "failed" else None,
            })

    if args.apply:
        from data_pipeline.duckdb_manager import DuckDBManager

        db_path = args.db or str(
            PROJECT_ROOT / yaml.safe_load(
                (PROJECT_ROOT / "config" / "settings.yaml").read_text(encoding="utf-8")
            )["storage"]["db_path"]
        )
        db = DuckDBManager(db_path)
        try:
            before = db.get_table_count("experiments")
            with db.transaction():
                db.upsert_experiment(pl.DataFrame(records, infer_schema_length=None))
            after = db.get_table_count("experiments")
            print(f"experiments: {before} → {after} (本次 {len(records)} 条)")
        finally:
            db.close()
    else:
        print(f"[dry-run] 未写 experiments; 报告目录: {args.out_dir}")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
