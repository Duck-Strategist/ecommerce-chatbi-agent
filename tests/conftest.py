"""共享 fixture：每个测试会话在临时目录生成一份独立的业务库，不依赖也不触碰 data/。"""

from __future__ import annotations

from pathlib import Path

import pytest

import generate_data as gd


@pytest.fixture(scope="session")
def built(tmp_path_factory) -> tuple[Path, Path, dict]:
    out = tmp_path_factory.mktemp("gen_a")
    db, gt = out / "ecommerce.db", out / "ground_truth.json"
    stats = gd.build(db, gt)
    return db, gt, stats


@pytest.fixture(scope="session")
def db_path(built) -> Path:
    return built[0]
