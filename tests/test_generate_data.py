"""M1 验收：造数可复现、5 大脏坑真实存在、标准答案结构与口径正确、--skip-if-exists 行为。"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from pathlib import Path

import pytest

import generate_data as gd
from src.db import schema

EXPECTED_GT_IDS = {
    "CORE_TOTALS", "S01", "S02", "S03", "S03_refund_date", "S04", "S05", "S06",
    "S07", "S08", "S09", "S10", "S11", "S16", "S16_category",
}


@pytest.fixture(scope="session")
def built(tmp_path_factory) -> tuple[Path, Path, dict]:
    out = tmp_path_factory.mktemp("gen_a")
    db, gt = out / "ecommerce.db", out / "ground_truth.json"
    stats = gd.build(db, gt)
    return db, gt, stats


@pytest.fixture()
def ro_conn(built):
    conn = gd.connect_ro(built[0])
    yield conn
    conn.close()


@pytest.fixture(scope="session")
def ground_truth(built) -> dict[str, dict]:
    entries = json.loads(built[1].read_text(encoding="utf-8"))
    return {e["id"]: e for e in entries}


def _logical_digest(db: Path) -> str:
    conn = gd.connect_ro(db)
    try:
        return hashlib.sha256("\n".join(conn.iterdump()).encode("utf-8")).hexdigest()
    finally:
        conn.close()


# --------------------------------------------------------------------------- 可复现与规模

def test_same_seed_is_reproducible(built, tmp_path):
    db_a, gt_a, _ = built
    db_b, gt_b = tmp_path / "ecommerce.db", tmp_path / "ground_truth.json"
    gd.build(db_b, gt_b)
    assert _logical_digest(db_a) == _logical_digest(db_b)
    assert gt_a.read_bytes() == gt_b.read_bytes()


def test_row_counts_in_expected_range(built):
    stats = built[2]
    assert 9_500 <= stats["orders"] <= 10_500
    assert stats["order_items"] > stats["orders"]
    assert stats["refunds"] > 0
    assert stats["ad_spend_rows"] > 0


def test_date_coverage(ro_conn):
    assert ro_conn.execute("SELECT MIN(order_date), MAX(order_date) FROM orders").fetchone() == (
        "2026-05-01", "2026-10-31")
    assert ro_conn.execute("SELECT MAX(refund_date) FROM refunds").fetchone()[0] <= "2026-10-31"


# --------------------------------------------------------------------------- 5 大脏坑

def test_all_pitfall_assertions_hold(ro_conn):
    stats = gd.check_pitfalls(ro_conn)  # 内部逐条 assert
    assert stats["p1_multi_sku_share"] >= 0.30
    assert stats["p1_shipping_inflation"] > 0.20
    assert stats["p2_ad_join_inflation"] > 0
    assert stats["p3_unfiltered_gmv_gap"] > 0.05
    assert stats["p3_rejected_then_approved_items"] > 0
    assert stats["p4_cross_month_share"] >= 0.25
    assert stats["p4_sep_order_oct_refund"] > 0
    assert stats["p4_oct_basis_gap"] > 0.10
    assert (stats["p5_inner_join_categories"], stats["p5_left_join_categories"]) == (3, 4)
    assert 0.40 <= stats["s16_tiktok_roi_ratio"] <= 0.60
    assert stats["s11_high_refund_skus"] >= 3


def test_ad_spend_has_no_order_id_and_no_natural_category(ro_conn):
    cols = [r[1] for r in ro_conn.execute("PRAGMA table_info(ad_spend)")]
    assert "order_id" not in cols
    assert ro_conn.execute("SELECT COUNT(*) FROM ad_spend WHERE category = '家居日用'").fetchone()[0] == 0


def test_enums_match_schema(ro_conn):
    def distinct(sql):
        return {r[0] for r in ro_conn.execute(sql)}

    assert distinct("SELECT DISTINCT category FROM order_items") == set(schema.CATEGORIES)
    assert distinct("SELECT DISTINCT channel FROM orders") == set(schema.CHANNELS)
    assert distinct("SELECT DISTINCT order_status FROM orders") == set(schema.ORDER_STATUSES)
    assert distinct("SELECT DISTINCT refund_status FROM refunds") == set(schema.REFUND_STATUSES)
    assert distinct("SELECT DISTINCT refund_reason FROM refunds") <= set(schema.REFUND_REASONS)
    assert distinct("SELECT DISTINCT market FROM orders WHERE channel IN ('Tmall','Douyin')") == {"CN"}
    assert distinct("SELECT DISTINCT market FROM orders WHERE channel IN ('Amazon_US','TikTok_US')") == {"US"}


def test_pii_column_exists_in_physical_table(ro_conn):
    # 拦截能力需要以真实存在的 PII 列为前提（M2/M3 才实现拦截）
    cols = [r[1] for r in ro_conn.execute("PRAGMA table_info(orders)")]
    assert "customer_phone" in cols


# --------------------------------------------------------------------------- 标准答案

def test_ground_truth_structure(ground_truth):
    assert set(ground_truth) == EXPECTED_GT_IDS
    for entry in ground_truth.values():
        assert {"id", "description", "time_basis", "sql", "columns", "rows", "tolerance"} <= entry.keys()
        assert entry["rows"], entry["id"]
        assert all(len(row) == len(entry["columns"]) for row in entry["rows"])
        assert entry["tolerance"] == gd.GT_TOLERANCE


def test_ground_truth_semantics(ground_truth, ro_conn):
    s01 = ground_truth["S01"]["rows"]
    assert len(s01) == 4 and [r[1] for r in s01] == sorted((r[1] for r in s01), reverse=True)

    s05 = ground_truth["S05"]["rows"]
    assert [r[0] for r in s05] == ["2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10"]

    # S06：订单级费用必须等于 orders 单表聚合，而不是 JOIN 明细后的膨胀值
    expected_fee = ro_conn.execute("""
        SELECT ROUND(SUM(platform_fee_cny), 2) FROM orders
        WHERE order_status = 'completed' AND order_date BETWEEN '2026-10-01' AND '2026-10-31'""").fetchone()[0]
    assert round(sum(r[1] for r in ground_truth["S06"]["rows"]), 2) == pytest.approx(expected_fee, abs=0.05)

    # S07：自然流量品类保留且 ROI 为 NULL
    s07 = {r[0]: r for r in ground_truth["S07"]["rows"]}
    assert set(s07) == set(schema.CATEGORIES)
    assert s07["家居日用"][2] == 0 and s07["家居日用"][3] is None

    # S08：4 个渠道，贡献利润按降序
    s08 = ground_truth["S08"]["rows"]
    assert len(s08) == 4 and [r[-1] for r in s08] == sorted((r[-1] for r in s08), reverse=True)

    # S11：最多 3 个 SKU，退款率均 > 15%
    assert 1 <= len(ground_truth["S11"]["rows"]) <= 3
    assert all(r[-1] > 0.15 for r in ground_truth["S11"]["rows"])

    # S16：10 月 ROI 约为 9 月一半
    sep, oct_ = ground_truth["S16"]["rows"]
    assert (sep[0], oct_[0]) == ("2026-09", "2026-10")
    assert 0.40 <= oct_[-1] / sep[-1] <= 0.60

    # S03 两种时间口径结果不同
    assert ground_truth["S03"]["rows"] != ground_truth["S03_refund_date"]["rows"]


def test_ground_truth_sql_files_carry_metadata():
    files = sorted(gd.GT_SQL_DIR.glob("*.sql"))
    assert {gd._parse_sql_file(f)["id"] for f in files} == EXPECTED_GT_IDS


# --------------------------------------------------------------------------- 写库安全与原子性

def test_readonly_connection_rejects_writes(built):
    conn = gd.connect_ro(built[0])
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM orders")
    finally:
        conn.close()


def test_failed_assertion_leaves_no_partial_db(tmp_path, monkeypatch):
    def boom(conn):
        raise AssertionError("模拟脏坑断言失败")

    monkeypatch.setattr(gd, "check_pitfalls", boom)
    db, gt = tmp_path / "ecommerce.db", tmp_path / "ground_truth.json"
    with pytest.raises(AssertionError):
        gd.build(db, gt)
    assert list(tmp_path.iterdir()) == []


# --------------------------------------------------------------------------- --skip-if-exists / --force

@pytest.fixture()
def copied_outputs(built, tmp_path) -> tuple[Path, Path]:
    db, gt = tmp_path / "ecommerce.db", tmp_path / "ground_truth.json"
    shutil.copy(built[0], db)
    shutil.copy(built[1], gt)
    return db, gt


def test_skip_if_exists_skips_when_complete(copied_outputs):
    db, gt = copied_outputs
    before = (db.stat().st_mtime_ns, gt.stat().st_mtime_ns)
    assert gd.run(db, gt, skip_if_exists=True) == "skipped"
    assert (db.stat().st_mtime_ns, gt.stat().st_mtime_ns) == before


def test_skip_if_exists_rebuilds_when_ground_truth_missing(copied_outputs):
    db, gt = copied_outputs
    gt.unlink()
    assert gd.run(db, gt, skip_if_exists=True) == "built"
    assert gt.is_file()


def test_skip_if_exists_rebuilds_when_db_corrupted(copied_outputs):
    db, gt = copied_outputs
    db.write_bytes(b"not a sqlite database")
    assert gd.run(db, gt, skip_if_exists=True) == "built"
    assert gd.existing_outputs_ok(db, gt)


def test_cli_force_and_skip_are_mutually_exclusive(copied_outputs):
    db, gt = copied_outputs
    with pytest.raises(SystemExit):
        gd.main(["--force", "--skip-if-exists", "--db", str(db), "--ground-truth", str(gt)])


def test_cli_force_rebuilds(copied_outputs):
    db, gt = copied_outputs
    before = db.stat().st_mtime_ns
    assert gd.main(["--force", "--db", str(db), "--ground-truth", str(gt)]) == 0
    assert db.stat().st_mtime_ns != before


# --------------------------------------------------------------------------- schema

def test_model_visible_ddl_hides_pii_and_is_valid_sql():
    ddl = schema.model_visible_ddl()
    assert "customer_phone" not in ddl
    for table in schema.BUSINESS_TABLES:
        assert f"CREATE TABLE {table}" in ddl
    conn = sqlite3.connect(":memory:")
    try:
        conn.executescript(ddl)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(orders)")]
        assert "customer_phone" not in cols and "customer_id" in cols
    finally:
        conn.close()


def test_full_ddl_keeps_pii_column():
    assert any("customer_phone" in stmt for stmt in schema.full_ddl())
