"""P1.6-M2 统一信号评估 CLI.

F1–F5 同代码/同数据/同预处理重跑（仅 dev/val）:
  - RankIC/ICIR/3 组；
  - 截面相关性矩阵；
  - 合成分 F1/F2/F5 等权 rank；
  - F3/F4 门控变体与命中率（描述性，不交易）。

默认只写报告；不写 experiments、不碰 2025–2026 测试段。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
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
    month_end_decisions,
    spearman_ic,
)
from factor_engineering.factors import (  # noqa: E402
    low_vol_20,
    ma_trend_200,
    momentum_12_1,
    short_reversal_5,
    vol_adjusted_momentum_60,
)

SPLITS = {
    "dev": (date(2019, 1, 2), date(2022, 12, 31)),
    "val": (date(2023, 1, 1), date(2024, 12, 31)),
}
FACTOR_FUNCS = {
    "F1": momentum_12_1,
    "F2": low_vol_20,
    "F3": vol_adjusted_momentum_60,
    "F4": ma_trend_200,
    "F5": short_reversal_5,
}
OUT_ROOT = PROJECT_ROOT / "data" / "backtests" / "phase16" / "signals"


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


def _panels(prices, calendar, registry) -> dict[str, dict[str, pl.DataFrame]]:
    result: dict[str, dict[str, pl.DataFrame]] = {}
    for fid, func in FACTOR_FUNCS.items():
        spec = registry["factors"][fid]
        params = _params(spec, func)
        result[fid] = {}
        for split, (start, end) in SPLITS.items():
            decisions = month_end_decisions(calendar, start, end, DEFAULT_HORIZON)
            result[fid][split] = build_factor_panel(
                prices, func, params,
                decision_dates=decisions, calendar=calendar,
                direction=str(spec["direction"]), horizon=DEFAULT_HORIZON,
            )
    return result


def _summary(
    panel: pl.DataFrame, fid: str, version: str, split: str,
    registry: dict, price_version: str,
) -> dict:
    spec = registry["factors"].get(fid, {"version": version, "direction": "正向"})
    start, end = SPLITS[split]
    result = evaluate_panel(
        panel,
        factor_id=fid, factor_version=str(spec.get("version", version)),
        direction=str(spec.get("direction", "正向")), split=split,
        split_start=start, split_end=end,
        horizon=DEFAULT_HORIZON, price_version=price_version,
        n_groups=DEFAULT_GROUPS, min_symbols=DEFAULT_MIN_SYMBOLS,
    )
    return result["summary"]


def _composite_panel(panels: dict[str, pl.DataFrame]) -> pl.DataFrame:
    base = None
    for fid in ("F1", "F2", "F5"):
        frame = panels[fid].select(
            "date", "symbol",
            pl.col("score_rank").alias(f"r_{fid}"),
            "forward_return", "label_date",
        )
        base = frame if base is None else base.join(
            frame, on=["date", "symbol", "forward_return", "label_date"], how="inner",
        )
    if base is None or base.is_empty():
        return pl.DataFrame()
    return base.with_columns(
        pl.mean_horizontal(["r_F1", "r_F2", "r_F5"]).alias("score_rank"),
    ).with_columns(pl.col("score_rank").alias("score"))


def _gate_panel(
    composite: pl.DataFrame, panels: dict[str, pl.DataFrame], gate: str,
) -> pl.DataFrame:
    frame = panels[gate].select(
        "date", "symbol", pl.col("score").alias(f"g_{gate}"),
    )
    merged = composite.join(frame, on=["date", "symbol"], how="inner")
    return merged.filter(pl.col(f"g_{gate}") > 0)


def _correlation(panels: dict[str, pl.DataFrame]) -> dict:
    merged = None
    for fid in ("F1", "F2", "F3", "F4", "F5"):
        frame = panels[fid].select(
            "date", "symbol", pl.col("score_rank").alias(fid),
        )
        merged = frame if merged is None else merged.join(
            frame, on=["date", "symbol"], how="inner",
        )
    if merged is None or merged.is_empty():
        return {}
    ids = ["F1", "F2", "F3", "F4", "F5"]
    out: dict[str, dict[str, float | None]] = {a: {} for a in ids}
    for i, a in enumerate(ids):
        for b in ids[i:]:
            if a == b:
                out[a][b] = 1.0
                continue
            values = []
            for group in merged.partition_by("date", maintain_order=True):
                clean = group.select([a, b]).drop_nulls()
                if clean.height >= 2:
                    value = spearman_ic(
                        clean[a].to_numpy().astype(float),
                        clean[b].to_numpy().astype(float),
                    )
                    if value is not None:
                        values.append(value)
            mean = float(sum(values) / len(values)) if values else None
            out[a][b] = mean
            out[b][a] = mean
    return out


def _timing_stats(panel: pl.DataFrame) -> dict:
    clean = panel.drop_nulls(["score", "forward_return"])
    if clean.is_empty():
        return {
            "n": 0, "hit_rate": None,
            "positive_mean": None, "negative_mean": None,
        }
    hit = (
        ((pl.col("score") > 0) & (pl.col("forward_return") > 0))
        | ((pl.col("score") < 0) & (pl.col("forward_return") < 0))
    )
    positive = clean.filter(pl.col("score") > 0)["forward_return"]
    negative = clean.filter(pl.col("score") < 0)["forward_return"]
    return {
        "n": int(clean.height),
        "hit_rate": float(clean.select(hit.mean()).item()),
        "positive_mean": float(positive.mean()) if positive.len() else None,
        "negative_mean": float(negative.mean()) if negative.len() else None,
    }


def _fmt(value, *, pct: bool = False) -> str:
    if value is None:
        return "—"
    return f"{value:.4%}" if pct else f"{value:.3f}"


def _write_report(payload: dict, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "summary.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    lines = [
        "# P1.6-M2 统一信号评估", "",
        f"研究价格 `{payload['price_version']}`；仅 dev/val；不碰 2025–2026。", "",
        "## 单因子（dev/val）", "",
        "| 因子 | 段 | n | RankIC | ICIR | 分组 | 状态 |",
        "| --- | --- | ---: | ---: | ---: | --- | --- |",
    ]
    for item in payload["factors"]:
        lines.append(
            f"| {item['factor']} | {item['split']} | {item['n_periods']} | "
            f"{_fmt(item['ic_mean'], pct=True)} | {_fmt(item['icir'])} | "
            f"{item['overall_monotonic']} | {item['status']} |"
        )
    lines.extend([
        "", "## 相关性矩阵（dev/val 平均截面 Spearman）", "",
        "| | F1 | F2 | F3 | F4 | F5 |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ])
    for split in ("dev", "val"):
        corr = payload["correlation"].get(split, {})
        for fid in ("F1", "F2", "F3", "F4", "F5"):
            row = [f"| {split}:{fid} "]
            for other in ("F1", "F2", "F3", "F4", "F5"):
                row.append(f"| {_fmt(corr.get(fid, {}).get(other))} ")
            lines.append("".join(row) + "|")
    lines.extend([
        "", "## 合成与门控", "",
        "| 组合 | 段 | n | RankIC | ICIR | 分组 | 状态 |",
        "| --- | --- | ---: | ---: | ---: | --- | --- |",
    ])
    for item in payload["composites"]:
        lines.append(
            f"| {item['factor']} | {item['split']} | {item['n_periods']} | "
            f"{_fmt(item['ic_mean'], pct=True)} | {_fmt(item['icir'])} | "
            f"{item['overall_monotonic']} | {item['status']} |"
        )
    lines.extend([
        "", "## F3/F4 时序命中率（描述性，不交易）", "",
        "| 因子 | 段 | n | 命中率 | 正分平均收益 | 负分平均收益 |",
        "| --- | --- | ---: | ---: | ---: | ---: |",
    ])
    for item in payload["timing"]:
        lines.append(
            f"| {item['factor']} | {item['split']} | {item['n']} | "
            f"{_fmt(item['hit_rate'], pct=True)} | "
            f"{_fmt(item['positive_mean'], pct=True)} | "
            f"{_fmt(item['negative_mean'], pct=True)} |"
        )
    lines.extend([
        "", "说明: 合成主口径=F1/F2/F5 等权 rank；F3/F4 门控只报告；"
        "相关性高不等于独立证据；不做权重优化/不选最优。",
    ])
    (out_dir / "summary.md").write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="P1.6-M2 统一信号评估")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    registry = _registry()
    prices, calendar, price_version = _load_prices()
    panels = _panels(prices, calendar, registry)

    factors = []
    composites = []
    timing = []
    correlation = {}
    for split in ("dev", "val"):
        for fid in ("F1", "F2", "F3", "F4", "F5"):
            summary = _summary(
                panels[fid][split], fid, "p16", split, registry, price_version,
            )
            factors.append({
                "factor": fid,
                "split": split,
                "n_periods": summary["n_periods"],
                "ic_mean": summary["ic_mean"],
                "icir": summary["icir"],
                "overall_monotonic": summary["overall_monotonic"],
                "status": summary["status"],
            })
            if fid in ("F3", "F4"):
                timing.append({
                    "factor": fid, "split": split,
                    **_timing_stats(panels[fid][split]),
                })
        composite = _composite_panel({
            fid: panels[fid][split] for fid in ("F1", "F2", "F5")
        })
        split_panels = {
            fid: panels[fid][split] for fid in ("F1", "F2", "F3", "F4", "F5")
        }
        for name, panel in (
            ("COMPOSITE", composite),
            ("COMPOSITE_GATE_F3", _gate_panel(composite, split_panels, "F3")),
            ("COMPOSITE_GATE_F4", _gate_panel(composite, split_panels, "F4")),
        ):
            summary = _summary(
                panel, name, "c1.0", split, registry, price_version,
            )
            composites.append({
                "factor": name,
                "split": split,
                "n_periods": summary["n_periods"],
                "ic_mean": summary["ic_mean"],
                "icir": summary["icir"],
                "overall_monotonic": summary["overall_monotonic"],
                "status": summary["status"],
            })
        correlation[split] = _correlation(split_panels)

    payload = {
        "price_version": price_version,
        "splits": {
            name: [str(start), str(end)] for name, (start, end) in SPLITS.items()
        },
        "factors": factors,
        "composites": composites,
        "correlation": correlation,
        "timing": timing,
        "note": "仅 dev/val；F1/F2 统一重跑，不拼接 Phase 1 旧结果；不碰 2025–2026。",
    }
    out_dir = Path(args.out) if args.out else OUT_ROOT
    _write_report(payload, out_dir)
    print(f"signals: {out_dir}")


if __name__ == "__main__":
    main()
