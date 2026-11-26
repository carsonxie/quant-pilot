"""`scripts/validate_registry.py` — factor-check 可执行包装 (P1-R2).

核心逻辑在 `factor_engineering.registry_check`（可导入，供 CI/测试复用）；
本文件保留 AGENTS/spec 约定的脚本路径，便于直接运行:

    uv run python scripts/validate_registry.py
    uv run factor-check
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from factor_engineering.registry_check import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
