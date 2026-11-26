"""factor-check 注册校验测试 (P1-R2; 正例 + 破坏性反例)."""

from pathlib import Path
from types import SimpleNamespace

import yaml

from factor_engineering.registry_check import REGISTRY_PATH, validate_registry


def _mutated(tmp_path: Path, mutate) -> Path:
    data = yaml.safe_load(REGISTRY_PATH.read_text(encoding="utf-8"))
    mutate(data)
    path = tmp_path / "factor_registry.yaml"
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8",
    )
    return path


class TestValidRegistry:
    def test_repository_registry_passes(self):
        assert validate_registry(REGISTRY_PATH) == []


class TestBrokenRegistry:
    def test_missing_required_field(self, tmp_path):
        def mutate(data):
            del data["factors"]["F1"]["economic_hypothesis"]

        errors = validate_registry(_mutated(tmp_path, mutate))
        assert any("economic_hypothesis" in error for error in errors)

    def test_bad_code_path(self, tmp_path):
        def mutate(data):
            data["factors"]["F1"]["code_path"] = (
                "factor_engineering.factors::missing_function"
            )

        errors = validate_registry(_mutated(tmp_path, mutate))
        assert any("code_path 解析失败" in error for error in errors)

    def test_metadata_count_mismatch(self, tmp_path):
        def mutate(data):
            data["metadata"]["total_factors"] = 1

        errors = validate_registry(_mutated(tmp_path, mutate))
        assert any("total_factors" in error for error in errors)

    def test_duplicate_code_path(self, tmp_path):
        def mutate(data):
            data["factors"]["F2"]["code_path"] = data["factors"]["F1"]["code_path"]

        errors = validate_registry(_mutated(tmp_path, mutate))
        assert any("重复 code_path" in error for error in errors)

    def test_unregistered_function_is_detected(self):
        def extra(values, *, window=20):
            return values

        extra.__factor_id__ = "F9"
        module = SimpleNamespace(extra=extra)
        errors = validate_registry(REGISTRY_PATH, factor_module=module)
        assert any("实现但未注册" in error for error in errors)
        assert any("注册但缺少实现" in error for error in errors)
