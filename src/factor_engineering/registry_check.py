"""factor-check：因子注册表 ↔ 代码双向一致性校验 (P1-R2).

检查:
  1. 必填字段完整、枚举值合法、metadata 计数一致；
  2. `factors` 与 `index` 双向一致（每个 ID 恰好一类，分类匹配）；
  3. `code_path` 可导入可调用，且函数的 `__factor_id__` 与注册 ID 一致；
  4. 双向覆盖：注册 ID ↔ `factor_engineering.factors` 中带 `@factor_entry` 的函数；
  5. 冒烟调用（合成总收益序列 320 点），返回等长 pl.Series；
  6. 重复 code_path 检测。

不修改数据、不评估因子有效性（IC 属 M3）。
"""

from __future__ import annotations

import importlib
import inspect
import sys
from pathlib import Path
from types import ModuleType

import polars as pl
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]
REGISTRY_PATH = PROJECT_ROOT / "config" / "factor_registry.yaml"
SMOKE_LENGTH = 320

REQUIRED_FIELDS = (
    "name", "version", "category", "direction", "status",
    "economic_hypothesis", "formula", "inputs", "units", "window",
    "availability", "missing_policy", "preprocessing", "horizon",
    "applicable_universe", "code_path", "added_phase", "added_date",
    "params", "evaluation",
)
VALID_DIRECTIONS = {"正向", "反向", "中性"}
VALID_STATUS = {"active", "deprecated", "evaluating"}
VALID_CATEGORIES = {"量价", "基本面", "宏观", "情绪"}


def load_registry(path: str | Path) -> dict:
    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ValueError("注册表根节点必须是 mapping")
    return data


def _resolve_code_path(code_path: str):
    if "::" not in code_path:
        raise ValueError(f"code_path 需为 module::function: {code_path!r}")
    module_name, func_name = code_path.split("::", 1)
    module = importlib.import_module(module_name)
    func = getattr(module, func_name, None)
    if func is None or not callable(func):
        raise ValueError(f"code_path 不可调用: {code_path!r}")
    return func


def _scan_factor_functions(module: ModuleType) -> tuple[dict[str, object], list[str]]:
    functions: dict[str, object] = {}
    errors: list[str] = []
    for name, obj in inspect.getmembers(module, inspect.isfunction):
        factor_id = getattr(obj, "__factor_id__", None)
        if factor_id is None:
            continue
        if factor_id in functions:
            errors.append(f"重复的因子标记: {factor_id} ({name})")
        functions[factor_id] = obj
    return functions, errors


def _smoke_call(func, params: dict) -> list[str]:
    errors: list[str] = []
    try:
        sig = inspect.signature(func)
    except (TypeError, ValueError) as exc:
        return [f"无法读取函数签名: {exc}"]

    kwargs = {
        key: value for key, value in (params or {}).items()
        if key in sig.parameters and key != "values"
    }
    for name, parameter in sig.parameters.items():
        if name == "values":
            continue
        if parameter.default is inspect.Parameter.empty and name not in kwargs:
            if parameter.kind in (
                inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD,
            ):
                continue
            errors.append(f"冒烟调用缺少必填参数: {name}")
    if errors:
        return errors

    values = pl.Series(
        "tr_index",
        [100.0 + i * 0.1 + (i % 5) * 0.01 for i in range(SMOKE_LENGTH)],
        dtype=pl.Float64,
    )
    try:
        result = func(values, **kwargs)
    except Exception as exc:  # noqa: BLE001 - 校验器需报告所有失败
        return [f"冒烟调用失败: {type(exc).__name__}: {exc}"]
    if not isinstance(result, pl.Series):
        errors.append(f"冒烟调用返回 {type(result)!r}, 期望 pl.Series")
    elif len(result) != SMOKE_LENGTH:
        errors.append(f"冒烟调用返回长度 {len(result)} ≠ {SMOKE_LENGTH}")
    return errors


def validate_registry(
    path: str | Path = REGISTRY_PATH,
    factor_module: ModuleType | None = None,
) -> list[str]:
    """返回错误列表 (空 = 通过)。"""
    errors: list[str] = []
    try:
        data = load_registry(path)
    except Exception as exc:  # noqa: BLE001
        return [f"读取注册表失败: {type(exc).__name__}: {exc}"]

    factors = data.get("factors") or {}
    if not isinstance(factors, dict):
        return ["factors 段必须是 mapping"]
    if not factors:
        errors.append("factors 段为空 (至少注册 F1/F2)")

    metadata = data.get("metadata") or {}
    counts = {
        "total_factors": len(factors),
        "active_factors": sum(
            1 for item in factors.values() if item.get("status") == "active"
        ),
        "deprecated_factors": sum(
            1 for item in factors.values() if item.get("status") == "deprecated"
        ),
        "evaluating_factors": sum(
            1 for item in factors.values() if item.get("status") == "evaluating"
        ),
    }
    for key, expected in counts.items():
        if metadata.get(key) != expected:
            errors.append(
                f"metadata.{key}={metadata.get(key)!r}, 实际应为 {expected}"
            )

    index = data.get("index") or {}
    if not isinstance(index, dict):
        errors.append("index 段必须是 mapping")
        index = {}
    index_ids: list[str] = []
    for category, ids in index.items():
        if category not in VALID_CATEGORIES:
            errors.append(f"index 含未知分类: {category!r}")
        if not isinstance(ids, list):
            errors.append(f"index.{category} 必须是 list")
            continue
        index_ids.extend(str(item) for item in ids)
    if len(index_ids) != len(set(index_ids)):
        errors.append("index 中存在重复因子 ID")
    if set(index_ids) != set(factors):
        errors.append(
            f"index 与 factors 不一致: index={sorted(index_ids)}, "
            f"factors={sorted(factors)}"
        )
    for category, ids in index.items():
        for factor_id in ids:
            item = factors.get(str(factor_id))
            if item and item.get("category") != category:
                errors.append(
                    f"{factor_id} 分类不一致: index={category}, "
                    f"factor={item.get('category')}"
                )

    code_paths: dict[str, str] = {}
    for factor_id, item in factors.items():
        if not isinstance(item, dict):
            errors.append(f"{factor_id} 定义必须是 mapping")
            continue
        for field in REQUIRED_FIELDS:
            value = item.get(field)
            if value is None or (isinstance(value, str) and not value.strip()):
                errors.append(f"{factor_id} 缺少必填字段: {field}")
        if item.get("direction") not in VALID_DIRECTIONS:
            errors.append(f"{factor_id} direction 非法: {item.get('direction')!r}")
        if item.get("status") not in VALID_STATUS:
            errors.append(f"{factor_id} status 非法: {item.get('status')!r}")
        if item.get("category") not in VALID_CATEGORIES:
            errors.append(f"{factor_id} category 非法: {item.get('category')!r}")

        code_path = str(item.get("code_path") or "")
        if code_path in code_paths:
            errors.append(
                f"重复 code_path: {code_path} ({code_paths[code_path]} / {factor_id})"
            )
        code_paths[code_path] = factor_id
        try:
            func = _resolve_code_path(code_path)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{factor_id} code_path 解析失败: {exc}")
            continue
        marker = getattr(func, "__factor_id__", None)
        if marker != factor_id:
            errors.append(
                f"{factor_id} 函数标记不匹配: {code_path} __factor_id__={marker!r}"
            )
        errors.extend(
            f"{factor_id} {err}" for err in _smoke_call(func, item.get("params") or {})
        )

    try:
        module = factor_module or importlib.import_module("factor_engineering.factors")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"导入 factor_engineering.factors 失败: {exc}")
        module = None
    if module is not None:
        functions, scan_errors = _scan_factor_functions(module)
        errors.extend(scan_errors)
        missing = set(factors) - set(functions)
        extra = set(functions) - set(factors)
        if missing:
            errors.append(f"注册但缺少实现: {sorted(missing)}")
        if extra:
            errors.append(f"实现但未注册: {sorted(extra)}")

    return errors


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    errors = validate_registry()
    if errors:
        print(f"factor-check FAILED ({len(errors)} error(s)):")
        for error in errors:
            print(f"  - {error}")
        return 1
    data = load_registry(REGISTRY_PATH)
    factors = data.get("factors") or {}
    print(
        f"factor-check OK: {len(factors)} 个因子 "
        f"({', '.join(sorted(factors))}); 注册表 ↔ 代码双向一致。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
