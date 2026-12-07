"""pytest 公共配置：在导入应用前把示例数据指向独立的测试数据库。"""
from __future__ import annotations

import os
from pathlib import Path

_TEST_DB = Path(__file__).resolve().parent.parent / "runtime" / "pytest.sqlite3"
_TEST_DB.parent.mkdir(parents=True, exist_ok=True)
if _TEST_DB.exists():
    _TEST_DB.unlink()
os.environ["WORKBENCH_DB"] = str(_TEST_DB)
