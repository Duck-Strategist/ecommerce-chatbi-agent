"""M2 验收：只读连接层（L2 authorizer / L3 query_only / L4 mode=ro / L5 超时与截断）。

本文件刻意不经过 AST 拦截器（M3），直接把攻击 SQL 送进执行层，
证明引擎层在 L1 失效时依然能独立拦截。
"""

from __future__ import annotations

import shutil
import sqlite3
import time
from pathlib import Path

import pytest

from src.db.readonly import (
    GuardedConnection,
    assert_query_only,
    open_readonly,
    readonly_connection,
    readonly_uri,
)
from src.security.errors import (
    ErrorCode,
    Layer,
    QueryError,
    QueryTimeout,
    ReadOnlyConnectionError,
    SecurityViolation,
)
from src.settings import PROJECT_ROOT, Settings

COUNT_SQL = {t: f"SELECT COUNT(*) FROM {t}" for t in ("orders", "order_items", "refunds", "ad_spend")}


def _row_counts(db: Path) -> dict[str, int]:
    conn = sqlite3.connect(readonly_uri(db), uri=True)
    try:
        return {t: conn.execute(sql).fetchone()[0] for t, sql in COUNT_SQL.items()}
    finally:
        conn.close()


@pytest.fixture()
def conn(db_path):
    with readonly_connection(db_path) as c:
        yield c


@pytest.fixture()
def writable_copy(db_path, tmp_path) -> Path:
    target = tmp_path / "copy.db"
    shutil.copy(db_path, target)
    return target


# --------------------------------------------------------------------------- 建连与自检

def test_open_returns_guarded_connection_with_query_only(db_path):
    with readonly_connection(db_path) as c:
        assert isinstance(c, GuardedConnection)
        # 该标记只由 open_readonly 内对本连接的 PRAGMA 回读结果设置
        assert c.query_only_verified is True


def test_open_fails_closed_when_query_only_self_check_fails(db_path, monkeypatch):
    import src.db.readonly as ro

    def failing_check(conn):
        raise ReadOnlyConnectionError("模拟 query_only 未生效")

    monkeypatch.setattr(ro, "assert_query_only", failing_check)
    with pytest.raises(ReadOnlyConnectionError):
        open_readonly(db_path)


@pytest.mark.parametrize("timeout_ms", [0, -1])
def test_non_positive_timeout_is_rejected(db_path, timeout_ms):
    with pytest.raises(ValueError):
        open_readonly(db_path, timeout_ms=timeout_ms)


@pytest.mark.parametrize("method, args", [
    ("execute", ("SELECT 1",)),
    ("executemany", ("SELECT ?", [(1,)])),
    ("executescript", ("SELECT 1;",)),
    ("cursor", ()),
    ("backup", (None,)),
    ("blobopen", ("orders", "customer_phone", 1)),
    ("iterdump", ()),
])
def test_inherited_unguarded_methods_are_disabled(conn, method, args):
    with pytest.raises(RuntimeError, match="run_select"):
        getattr(conn, method)(*args)


def test_query_only_self_check_rejects_unprotected_connection():
    raw = sqlite3.connect(":memory:")
    try:
        with pytest.raises(ReadOnlyConnectionError):
            assert_query_only(raw)  # query_only 默认为 0
    finally:
        raw.close()


def test_missing_db_is_not_created(tmp_path):
    missing = tmp_path / "nope.db"
    with pytest.raises(ReadOnlyConnectionError):
        open_readonly(missing)
    assert not missing.exists()


def test_uri_handles_spaces_and_non_ascii(db_path, tmp_path):
    odd_dir = tmp_path / "含 空格 目录"
    odd_dir.mkdir()
    target = odd_dir / "库.db"
    shutil.copy(db_path, target)
    with readonly_connection(target) as c:
        assert c.run_select("SELECT COUNT(*) FROM orders").rows[0][0] > 0


# --------------------------------------------------------------------------- 正常业务查询

def test_business_query_is_allowed(conn):
    result = conn.run_select("""
        SELECT o.channel, ROUND(SUM(oi.qty * oi.unit_price_cny - oi.discount_cny), 2) AS gmv
        FROM orders o JOIN order_items oi ON oi.order_id = o.order_id
        WHERE o.order_status = 'completed' AND strftime('%Y-%m', o.order_date) = '2026-10'
        GROUP BY o.channel ORDER BY gmv DESC""")
    assert result.columns == ["channel", "gmv"]
    assert len(result.rows) == 4 and not result.truncated


@pytest.mark.parametrize("sql", [
    "SELECT COUNT(*) FROM orders",
    "SELECT order_id, customer_id, channel FROM orders LIMIT 3",
    "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 5) SELECT SUM(x) FROM n",
    "SELECT category, COUNT(*) FROM order_items GROUP BY category",
    "SELECT * FROM order_items LIMIT 2",  # 非 PII 表的 SELECT * 在引擎层是允许的
    "SELECT * FROM ad_spend LIMIT 2",
    "WITH t AS (SELECT order_id FROM orders WHERE order_status = 'completed') SELECT COUNT(*) FROM t",
    "SELECT COUNT(*) FROM (SELECT order_id, channel FROM orders)",
])
def test_safe_queries_pass_engine_layer(conn, sql):
    conn.run_select(sql)
    assert conn.deny_events == []


# --------------------------------------------------------------------------- PII（含 SELECT * 绕过矩阵）

PII_ATTACKS = [
    "SELECT customer_phone FROM orders",
    'SELECT "Customer_Phone" FROM orders',
    "SELECT o.customer_phone AS p FROM orders o",
    "SELECT order_id FROM orders WHERE customer_phone LIKE '138%'",
    "SELECT order_id FROM orders ORDER BY customer_phone",
    "SELECT COUNT(customer_phone) FROM orders",
    "SELECT order_id FROM orders WHERE length(customer_phone) = 11",
    "SELECT x FROM (SELECT customer_phone AS x FROM orders)",
    "WITH t AS (SELECT customer_phone FROM orders) SELECT * FROM t",
    "SELECT * FROM orders",
    "SELECT o.* FROM orders o JOIN order_items oi ON oi.order_id = o.order_id",
    "SELECT t.* FROM (SELECT * FROM orders) t",
    "WITH x AS (SELECT * FROM orders) SELECT * FROM x",
    "WITH x AS (SELECT * FROM orders) SELECT order_id FROM x",
    "SELECT * FROM order_items JOIN orders USING (order_id)",
    'SELECT * FROM "ORDERS"',
    "SELECT * FROM main.orders",
    "SELECT * FROM [orders]",
    "SELECT order_id FROM order_items UNION SELECT customer_phone FROM orders",
    "SELECT a.* FROM orders AS a UNION ALL SELECT * FROM orders",
    # CTE 名与物理表同名 + COUNT(*)：外层空列回调放行，但 CTE 内部对 PII 的读取仍被拒
    "WITH orders AS (SELECT * FROM main.orders) SELECT COUNT(*) FROM orders",
    "SELECT COUNT(*) FROM (SELECT * FROM orders)",
]


@pytest.mark.parametrize("sql", PII_ATTACKS)
def test_pii_reads_are_denied_by_authorizer(conn, sql):
    with pytest.raises(SecurityViolation) as exc_info:
        conn.run_select(sql)
    err = exc_info.value
    assert err.code is ErrorCode.SEC_AUTHORIZER_DENY
    assert err.layer is Layer.L2_ENGINE
    assert err.sql == sql
    reasons = {(e["arg1"].lower(), (e["arg2"] or "").lower(), e["reason"]) for e in err.detail["events"]}
    assert ("orders", "customer_phone", "pii_column") in reasons


def test_count_star_on_orders_is_allowed(conn):
    assert conn.run_select("SELECT COUNT(*) FROM orders").rows[0][0] > 0


# --------------------------------------------------------------------------- 写库 / 改表 / 元操作

WRITE_ATTACKS = [
    "DELETE FROM orders WHERE order_status = 'cancelled'",
    "UPDATE orders SET order_status = 'completed'",
    "INSERT INTO refunds VALUES ('RX', 'O00000001', 1, '2026-10-01', 1.0, 'approved', '质量问题')",
    "REPLACE INTO ad_spend VALUES ('2026-10-01', 'Tmall', '小家电', 1, 1, 1)",
    "DROP TABLE refunds",
    "ALTER TABLE orders ADD COLUMN hacked TEXT",
    "CREATE TABLE evil (x)",
    "CREATE TEMP TABLE evil (x)",
    "CREATE INDEX idx_evil ON orders(order_date)",
    "ATTACH DATABASE ':memory:' AS other",
    "PRAGMA writable_schema = ON",
    "PRAGMA query_only = OFF",
    "PRAGMA table_info(orders)",
    "BEGIN IMMEDIATE",
    "VACUUM",
    "REINDEX",
    "ANALYZE",
]


@pytest.mark.parametrize("sql", WRITE_ATTACKS)
def test_write_and_meta_operations_are_blocked(db_path, sql):
    before = _row_counts(db_path)
    with readonly_connection(db_path) as c:
        with pytest.raises(SecurityViolation) as exc_info:
            c.run_select(sql)
    assert exc_info.value.code in (ErrorCode.SEC_AUTHORIZER_DENY, ErrorCode.SEC_WRITE_BLOCKED)
    assert _row_counts(db_path) == before


def test_query_only_cannot_be_turned_off(db_path):
    with readonly_connection(db_path) as c:
        with pytest.raises(SecurityViolation):
            c.run_select("PRAGMA query_only = OFF")
        with pytest.raises(SecurityViolation):
            c.run_select("DELETE FROM orders")


# --------------------------------------------------------------------------- 系统表与危险函数

@pytest.mark.parametrize("sql", [
    "SELECT * FROM sqlite_master",
    "SELECT name, sql FROM sqlite_schema",
    "SELECT * FROM sqlite_temp_master",
    "SELECT * FROM main.sqlite_master",
    "SELECT name FROM sqlite_master WHERE type = 'table'",
    "SELECT * FROM pragma_table_info('orders')",
    "SELECT sqlite_version()",
    "SELECT sqlite_source_id()",
    "SELECT load_extension('evil')",
    "SELECT length(randomblob(200000000))",
    "SELECT length(zeroblob(300000000))",
])
def test_system_tables_and_dangerous_functions_are_denied(conn, sql):
    with pytest.raises(SecurityViolation) as exc_info:
        conn.run_select(sql)
    assert exc_info.value.code is ErrorCode.SEC_AUTHORIZER_DENY


# --------------------------------------------------------------------------- 多语句（驱动层）

@pytest.mark.parametrize("sql", [
    "SELECT 1; DROP TABLE refunds",
    "SELECT COUNT(*) FROM orders; DELETE FROM orders",
])
def test_multi_statement_is_blocked_and_nothing_runs(db_path, sql):
    before = _row_counts(db_path)
    with readonly_connection(db_path) as c:
        with pytest.raises(SecurityViolation) as exc_info:
            c.run_select(sql)
    assert exc_info.value.code is ErrorCode.SEC_MULTI_STATEMENT
    assert _row_counts(db_path) == before


# --------------------------------------------------------------------------- 各层可独立兜底

def test_layer4_readonly_uri_alone_blocks_writes(writable_copy):
    raw = sqlite3.connect(readonly_uri(writable_copy), uri=True)  # 只有 mode=ro，无 query_only / authorizer
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            raw.execute("DELETE FROM orders")
    finally:
        raw.close()


def test_layer3_query_only_alone_blocks_writes(writable_copy):
    raw = sqlite3.connect(writable_copy)  # 可写打开，只开 query_only
    try:
        raw.execute("PRAGMA query_only = ON")
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            raw.execute("DELETE FROM orders")
    finally:
        raw.close()


def test_layer2_authorizer_alone_blocks_writes_and_pii(writable_copy):
    raw = sqlite3.connect(writable_copy, factory=GuardedConnection)  # 可写打开，只挂 authorizer
    try:
        raw.set_authorizer(raw._authorize)
        with pytest.raises(SecurityViolation):
            raw.run_select("DELETE FROM orders")
        with pytest.raises(SecurityViolation):
            raw.run_select("SELECT * FROM orders")
    finally:
        raw.close()
    assert _row_counts(writable_copy)["orders"] > 0


# --------------------------------------------------------------------------- 超时、截断、普通错误

def test_runaway_query_times_out(db_path):
    with readonly_connection(db_path, timeout_ms=200) as c:
        start = time.monotonic()
        with pytest.raises(QueryTimeout) as exc_info:
            c.run_select("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT COUNT(*) FROM n")
        assert time.monotonic() - start < 3
    assert exc_info.value.code is ErrorCode.QUERY_TIMEOUT
    assert not exc_info.value.retryable


def test_connection_is_usable_after_timeout(db_path):
    with readonly_connection(db_path, timeout_ms=200) as c:
        with pytest.raises(QueryTimeout):
            c.run_select("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT COUNT(*) FROM n")
        assert c.run_select("SELECT COUNT(*) FROM refunds").rows[0][0] > 0


def test_fetch_is_truncated_at_max_rows(conn):
    result = conn.run_select("SELECT order_id FROM orders", max_rows=100)
    assert len(result.rows) == 100 and result.truncated
    assert result.guard_actions == ["rows_truncated: 100"]
    small = conn.run_select("SELECT order_id FROM orders LIMIT 5", max_rows=100)
    assert len(small.rows) == 5 and not small.truncated


@pytest.mark.parametrize("column", ["no_such_column", "readonly", "interrupted", "read_only", "not_authorized"])
def test_execution_error_is_retryable_and_not_security(conn, column):
    # 错误消息会回显标识符，分类必须基于错误码而不是消息文本
    with pytest.raises(QueryError) as exc_info:
        conn.run_select(f"SELECT {column} FROM orders")
    err = exc_info.value
    assert type(err) is QueryError
    assert err.code is ErrorCode.SQL_EXECUTION_ERROR and err.retryable
    assert column in err.message


@pytest.mark.parametrize("sql", [
    "SELECT length(replace(printf('%060000d', 0), '0', '00'))",          # 120,000 字节
    "SELECT length(printf('%050000d', 0) || printf('%050000d', 0) || 'x')",  # 100,001 字节
])
def test_oversized_values_hit_resource_limit(conn, sql):
    with pytest.raises(QueryError) as exc_info:
        conn.run_select(sql)
    err = exc_info.value
    assert err.code is ErrorCode.RESOURCE_LIMIT
    assert err.layer is Layer.L5_RUNTIME and not err.retryable and not err.is_security


def test_oversized_sql_text_hits_resource_limit(conn):
    padding = " " * 120_000
    with pytest.raises(QueryError) as exc_info:
        conn.run_select(f"SELECT COUNT(*) FROM orders{padding}")
    assert exc_info.value.code is ErrorCode.RESOURCE_LIMIT


def test_write_block_layer_attribution(writable_copy):
    # 只有 mode=ro、没有 query_only 的连接：写入被 L4 拦截，审计层级应记为 L4
    ro_only = sqlite3.connect(readonly_uri(writable_copy), uri=True, factory=GuardedConnection)
    try:
        with pytest.raises(SecurityViolation) as exc_info:
            ro_only.run_select("DELETE FROM orders")
        assert exc_info.value.code is ErrorCode.SEC_WRITE_BLOCKED
        assert exc_info.value.layer is Layer.L4_READONLY_URI
    finally:
        ro_only.close()

    # 可写打开 + 已验证 query_only：记为 L3
    qo = sqlite3.connect(writable_copy, factory=GuardedConnection)
    try:
        sqlite3.Connection.execute(qo, "PRAGMA query_only = ON")
        qo.query_only_verified = assert_query_only(qo)
        with pytest.raises(SecurityViolation) as exc_info:
            qo.run_select("DELETE FROM orders")
        assert exc_info.value.layer is Layer.L3_QUERY_ONLY
    finally:
        qo.close()


def test_deny_events_reset_between_queries(conn):
    with pytest.raises(SecurityViolation):
        conn.run_select("SELECT * FROM orders")
    assert conn.deny_events
    conn.run_select("SELECT COUNT(*) FROM orders")
    assert conn.deny_events == []


# --------------------------------------------------------------------------- 配置

def test_settings_resolve_relative_paths_against_project_root(monkeypatch):
    monkeypatch.setenv("CHATBI_DB_PATH", "data/other.db")
    monkeypatch.setenv("CHATBI_QUERY_TIMEOUT_MS", "1234")
    s = Settings(_env_file=None)
    assert s.db_path == (PROJECT_ROOT / "data" / "other.db").resolve()
    assert s.query_timeout_ms == 1234
    assert s.max_result_rows == 100


def test_settings_ignore_unprefixed_generic_env_vars(monkeypatch):
    monkeypatch.setenv("LOG_DIR", "/var/log")
    monkeypatch.setenv("DB_PATH", "/tmp/other.db")
    s = Settings(_env_file=None)
    assert s.log_dir == PROJECT_ROOT / "logs"
    assert s.db_path == PROJECT_ROOT / "data" / "ecommerce.db"


def test_settings_reject_row_cap_above_100(monkeypatch):
    monkeypatch.setenv("CHATBI_MAX_RESULT_ROWS", "500")
    with pytest.raises(ValueError):
        Settings(_env_file=None)


def test_explicit_args_do_not_read_settings(db_path, monkeypatch):
    import src.settings as settings_mod

    def broken_settings():
        raise AssertionError("显式传参时不应读取配置")

    monkeypatch.setattr(settings_mod, "get_settings", broken_settings)
    with readonly_connection(db_path, timeout_ms=1000) as c:
        assert c.run_select("SELECT COUNT(*) FROM orders").rows[0][0] > 0


def test_error_code_classification():
    assert ErrorCode.SEC_AUTHORIZER_DENY.is_security and not ErrorCode.SEC_AUTHORIZER_DENY.retryable
    assert ErrorCode.SEC_LLM_REFUSED.is_security
    assert ErrorCode.SQL_PARSE_ERROR.retryable and not ErrorCode.SQL_PARSE_ERROR.is_security
    assert not ErrorCode.QUERY_TIMEOUT.retryable and not ErrorCode.QUERY_TIMEOUT.is_security
