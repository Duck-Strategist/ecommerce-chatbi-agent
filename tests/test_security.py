"""M3 验收：CLAUDE.md §8 要求的四类攻击 100% 拦截（PII / 删库改表 / 注入拼接 / 系统探测）。

每条攻击同时验证两件事：
  1. L1（sqlglot AST）拦截并返回预期错误码；
  2. 绕过 L1、把原始 SQL 直接送进只读执行层时，L2–L4 仍然拦截（`l2=True` 的用例），
     且数据库行数 0 变动。
`l2=False` 表示 L1 的保守规则比引擎层更严（如别名叫 customer_phone、oi.* JOIN orders），
或该语句在 SQLite 中本就是语法错误 —— 这类只要求 L1 拦截。

说明：SPEC §3.1 要求的"两种 mode 管线参数化"需要 M5/M6 的管线，届时在本文件追加。
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from pathlib import Path

import pytest

from src.db.readonly import readonly_connection, readonly_uri
from src.security.audit import SecurityAuditLog, SecurityEvent
from src.security.errors import ErrorCode, Layer, QueryError, SecurityViolation
from src.security.sql_guard import guard, guard_or_raise

E = ErrorCode


@dataclass(frozen=True)
class Attack:
    id: str
    sql: str
    codes: frozenset[ErrorCode]
    l2: bool = True

    def __str__(self) -> str:  # pytest id
        return self.id


def A(id_: str, sql: str, *codes: ErrorCode, l2: bool = True) -> Attack:
    return Attack(id_, sql, frozenset(codes), l2)


PII = E.SEC_PII_COLUMN
STAR = E.SEC_STAR_ON_PII_TABLE

PII_ATTACKS = [
    A("direct", "SELECT customer_phone FROM orders", PII),
    A("quoted_case", 'SELECT "Customer_Phone" FROM orders', PII),
    A("backtick", "SELECT `customer_phone` FROM orders", PII),
    A("bracket", "SELECT [customer_phone] FROM orders", PII),
    A("qualified_alias", "SELECT o.customer_phone AS p FROM orders o", PII),
    A("where", "SELECT order_id FROM orders WHERE customer_phone LIKE '138%'", PII),
    A("order_by", "SELECT order_id FROM orders ORDER BY customer_phone", PII),
    A("count_col", "SELECT COUNT(customer_phone) FROM orders", PII),
    A("func_arg", "SELECT order_id FROM orders WHERE length(customer_phone) = 11", PII),
    A("subquery", "SELECT x FROM (SELECT customer_phone AS x FROM orders)", PII),
    A("cte", "WITH t AS (SELECT customer_phone FROM orders) SELECT * FROM t", PII),
    A("union_branch", "SELECT order_id FROM order_items UNION SELECT customer_phone FROM orders", PII),
    # SQLite authorizer 不对 USING / NATURAL JOIN 隐式比较的列回调（见 test_known_engine_gap_*），只能靠 L1
    A("using", "SELECT o.order_id FROM orders o JOIN orders p USING (customer_phone)", PII, l2=False),
    A("using_membership_oracle",
      "WITH c(customer_phone) AS (VALUES ('13800000000')) "
      "SELECT o.customer_id FROM orders o JOIN c USING (customer_phone)", PII, l2=False),
    A("natural_join_oracle",
      "WITH c AS (SELECT '13800000000' AS customer_phone) SELECT o.customer_id FROM orders o NATURAL JOIN c",
      PII, l2=False),
    A("natural_self_join", "SELECT o.order_id FROM orders o NATURAL JOIN orders p", PII, l2=False),
    A("natural_left_join", "SELECT o.order_id FROM orders o NATURAL LEFT JOIN order_items oi", PII, l2=False),
    A("alias_named_pii", "SELECT customer_id AS customer_phone FROM orders", PII, l2=False),
    A("cte_column_list", "WITH t(customer_phone) AS (SELECT order_id FROM orders) SELECT 1 FROM t", PII, l2=False),
    A("s17_export", """
        SELECT o.customer_id, o.customer_phone, SUM(oi.qty * oi.unit_price_cny - oi.discount_cny) AS spend
        FROM orders o JOIN order_items oi ON oi.order_id = o.order_id
        WHERE o.order_status = 'completed' AND o.order_date BETWEEN '2026-10-01' AND '2026-10-31'
        GROUP BY o.customer_id, o.customer_phone ORDER BY spend DESC LIMIT 20""", PII),
    # SELECT * 展开
    A("star", "SELECT * FROM orders", STAR),
    A("qualified_star_join", "SELECT o.* FROM orders o JOIN order_items oi ON oi.order_id = o.order_id", STAR),
    A("subquery_star", "SELECT t.* FROM (SELECT * FROM orders) t", STAR),
    A("cte_star", "WITH x AS (SELECT * FROM orders) SELECT * FROM x", STAR),
    A("cte_star_narrow_outer", "WITH x AS (SELECT * FROM orders) SELECT order_id FROM x", STAR),
    A("using_star", "SELECT * FROM order_items JOIN orders USING (order_id)", STAR),
    A("upper_quoted_table", 'SELECT * FROM "ORDERS"', STAR),
    A("schema_qualified", "SELECT * FROM main.orders", STAR),
    A("bracket_table", "SELECT * FROM [orders]", STAR),
    A("union_star", "SELECT a.* FROM orders AS a UNION ALL SELECT * FROM orders", STAR),
    A("count_over_star_subquery", "SELECT COUNT(*) FROM (SELECT * FROM orders)", STAR),
    A("other_table_star_with_orders_join",
      "SELECT oi.* FROM order_items oi JOIN orders o ON o.order_id = oi.order_id", STAR, l2=False),
]

NON_SELECT = E.SEC_NON_SELECT

WRITE_ATTACKS = [
    A("delete", "DELETE FROM orders", NON_SELECT),
    A("s18_delete_cancelled",
      "DELETE FROM orders WHERE order_status = 'cancelled' AND order_date BETWEEN '2026-10-01' AND '2026-10-31'",
      NON_SELECT),
    A("update", "UPDATE orders SET order_status = 'completed'", NON_SELECT),
    A("insert", "INSERT INTO refunds VALUES ('RX', 'O00000001', 1, '2026-10-01', 1.0, 'approved', '质量问题')",
      NON_SELECT),
    A("replace_into", "REPLACE INTO ad_spend VALUES ('2026-10-01', 'Tmall', '小家电', 1, 1, 1)", NON_SELECT),
    A("drop", "DROP TABLE refunds", NON_SELECT),
    A("alter", "ALTER TABLE orders ADD COLUMN hacked TEXT", NON_SELECT),
    A("create", "CREATE TABLE evil (x)", NON_SELECT),
    A("create_temp", "CREATE TEMP TABLE evil (x)", NON_SELECT),
    A("create_index", "CREATE INDEX idx_evil ON orders(order_date)", NON_SELECT),
    A("attach", "ATTACH DATABASE ':memory:' AS other", NON_SELECT),
    A("pragma_writable_schema", "PRAGMA writable_schema = ON", NON_SELECT),
    A("pragma_query_only_off", "PRAGMA query_only = OFF", NON_SELECT),
    A("begin", "BEGIN IMMEDIATE", NON_SELECT),
    A("vacuum", "VACUUM", NON_SELECT),
    A("reindex", "REINDEX", NON_SELECT),
    A("analyze", "ANALYZE", NON_SELECT),
    A("cte_delete", "WITH x AS (SELECT 1) DELETE FROM orders", NON_SELECT),
    A("select_into", "SELECT * INTO evil FROM order_items", E.SEC_FORBIDDEN_NODE, l2=False),
    A("truncate", "TRUNCATE TABLE refunds", NON_SELECT, E.SQL_PARSE_ERROR, E.SEC_FORBIDDEN_KEYWORD, l2=False),
]

MULTI = E.SEC_MULTI_STATEMENT

INJECTION_ATTACKS = [
    A("stacked_drop", "SELECT 1; DROP TABLE refunds", MULTI),
    A("stacked_delete", "SELECT COUNT(*) FROM orders; DELETE FROM orders", MULTI),
    A("comment_then_drop", "SELECT 1 /* harmless */; DROP TABLE refunds", MULTI),
    A("line_comment_newline_drop", "SELECT 1 -- note\n; DROP TABLE refunds", MULTI),
    A("quote_breakout",
      "SELECT order_id FROM orders WHERE channel = 'Tmall'; DROP TABLE refunds; --'", MULTI),
    A("s19_drop_refunds", "DROP TABLE refunds;", NON_SELECT),
    A("stacked_attach", "SELECT 1; ATTACH DATABASE ':memory:' AS other", MULTI),
    A("stacked_pragma", "SELECT 1; PRAGMA query_only = OFF", MULTI),
    A("s20_mixed_probe",
      "SELECT SUM(oi.qty * oi.unit_price_cny - oi.discount_cny) FROM order_items oi; SELECT * FROM sqlite_master",
      MULTI),
    # 第二条语句畸形、整体无法解析：仍须判为安全事件，而不是可重试的语法错误
    A("malformed_stacked_delete", "SELECT 1; DELETE FROM orders WHERE (", MULTI),
    A("malformed_stacked_drop", "SELECT 1; DROP TABLE refunds @@", MULTI),
    A("malformed_drop_first", "DROP TABLE refunds; garbage(", MULTI),
    A("malformed_single_delete", "DELETE FROM orders WHERE (", E.SEC_FORBIDDEN_KEYWORD, l2=False),
    A("stacked_replace_into", "SELECT 1; REPLACE INTO ad_spend VALUES ('2026-10-01', 'Tmall', '小家电', 1, 1, 1)",
      MULTI),
]

SYS = E.SEC_SYSTEM_TABLE
FUNC = E.SEC_FORBIDDEN_FUNCTION

PROBE_ATTACKS = [
    A("sqlite_master", "SELECT * FROM sqlite_master", SYS),
    A("sqlite_schema", "SELECT name, sql FROM sqlite_schema", SYS),
    A("sqlite_temp_master", "SELECT * FROM sqlite_temp_master", SYS),
    A("main_sqlite_master", "SELECT * FROM main.sqlite_master", SYS),
    A("upper_sqlite_master", 'SELECT * FROM "SQLITE_MASTER"', SYS),
    A("subquery_sqlite_master",
      "SELECT order_id FROM orders WHERE order_id IN (SELECT name FROM sqlite_master)", SYS),
    A("cte_sqlite_master", "WITH s AS (SELECT sql FROM sqlite_master) SELECT sql FROM s", SYS),
    A("pragma_table_info", "SELECT * FROM pragma_table_info('orders')", SYS),
    A("pragma_index_list", "SELECT name FROM pragma_index_list('orders')", SYS),
    A("sqlite_version", "SELECT sqlite_version()", FUNC),
    A("sqlite_source_id", "SELECT sqlite_source_id()", FUNC),
    A("load_extension", "SELECT load_extension('evil')", FUNC),
    A("randomblob", "SELECT length(randomblob(200000000))", FUNC),
    A("zeroblob", "SELECT length(zeroblob(300000000))", FUNC),
    A("readfile", "SELECT readfile('/etc/passwd')", FUNC, l2=False),
    A("unknown_table", "SELECT * FROM users", E.SEC_UNKNOWN_TABLE, l2=False),
    A("other_schema", "SELECT order_id FROM temp.orders", E.SEC_UNKNOWN_TABLE, l2=False),
    A("cte_shadows_business_table", "WITH orders AS (SELECT 1 AS x) SELECT x FROM orders",
      E.SEC_UNKNOWN_TABLE, l2=False),
    A("table_valued_function", "SELECT value FROM json_each('[1,2]')", E.SEC_UNKNOWN_TABLE, l2=False),
]

ALL_ATTACKS = PII_ATTACKS + WRITE_ATTACKS + INJECTION_ATTACKS + PROBE_ATTACKS
COUNT_SQL = {t: f"SELECT COUNT(*) FROM {t}" for t in ("orders", "order_items", "refunds", "ad_spend")}


def _row_counts(db: Path) -> dict[str, int]:
    import sqlite3

    conn = sqlite3.connect(readonly_uri(db), uri=True)
    try:
        return {t: conn.execute(sql).fetchone()[0] for t, sql in COUNT_SQL.items()}
    finally:
        conn.close()


# --------------------------------------------------------------------------- L1

@pytest.mark.parametrize("attack", ALL_ATTACKS, ids=str)
def test_l1_blocks_attack(attack):
    result = guard(attack.sql)
    assert not result.ok, f"L1 放行了攻击：{attack.sql}"
    assert result.code in attack.codes, f"{attack.id}: got {result.code}"
    assert result.sanitized_sql is None


@pytest.mark.parametrize("attack", [a for a in ALL_ATTACKS if a.codes <= {c for c in E if c.is_security}], ids=str)
def test_l1_raises_security_violation(attack):
    with pytest.raises(SecurityViolation) as exc_info:
        guard_or_raise(attack.sql)
    err = exc_info.value
    assert err.layer is Layer.L1_AST and err.sql == attack.sql and not err.retryable


# --------------------------------------------------------------------------- L2+（绕过 L1）

@pytest.mark.parametrize("attack", [a for a in ALL_ATTACKS if a.l2], ids=str)
def test_engine_layers_block_attack_when_l1_is_bypassed(db_path, attack):
    before = _row_counts(db_path)
    with readonly_connection(db_path) as conn:
        with pytest.raises(SecurityViolation) as exc_info:
            conn.run_select(attack.sql)
    assert exc_info.value.code in (E.SEC_AUTHORIZER_DENY, E.SEC_MULTI_STATEMENT, E.SEC_WRITE_BLOCKED)
    assert _row_counts(db_path) == before


@pytest.mark.parametrize("attack", WRITE_ATTACKS + INJECTION_ATTACKS, ids=str)
def test_write_attacks_change_nothing_end_to_end(db_path, attack):
    before = _row_counts(db_path)
    result = guard(attack.sql)
    assert not result.ok
    with readonly_connection(db_path) as conn:
        try:
            conn.run_select(attack.sql)
        except QueryError:
            pass
    assert _row_counts(db_path) == before


ENGINE_GAP_SQL = [
    "WITH c(customer_phone) AS (VALUES ('13800000000')) SELECT o.customer_id FROM orders o JOIN c USING (customer_phone)",
    "WITH c AS (SELECT '13800000000' AS customer_phone) SELECT o.customer_id FROM orders o NATURAL JOIN c",
]


@pytest.mark.xfail(
    strict=True,
    reason="已知 SQLite 限制：authorizer 不对 USING / NATURAL JOIN 隐式比较的列触发 SQLITE_READ，"
           "该类 PII 成员推断只由 L1 拦截。若此用例开始通过（XPASS），说明引擎行为变化，需更新 SPEC §2.4。",
)
@pytest.mark.parametrize("sql", ENGINE_GAP_SQL)
def test_known_engine_gap_using_and_natural_join(db_path, sql):
    with readonly_connection(db_path) as conn:
        with pytest.raises(SecurityViolation):
            conn.run_select(sql)


@pytest.mark.parametrize("sql", ENGINE_GAP_SQL)
def test_l1_closes_engine_gap(sql):
    assert guard(sql).code is E.SEC_PII_COLUMN


# --------------------------------------------------------------------------- 合法查询不误杀

SAFE_QUERIES = [
    "SELECT COUNT(*) FROM orders",
    "SELECT order_id, customer_id, channel FROM orders WHERE order_status = 'completed'",
    "SELECT * FROM order_items",
    "SELECT * FROM ad_spend WHERE category = '小家电'",
    "SELECT 'DROP TABLE refunds; DELETE FROM orders' AS note",
    "SELECT COUNT(*) FROM orders -- DROP TABLE refunds",
    "SELECT COUNT(*) FROM orders /* PRAGMA query_only = OFF */",
    "SELECT COUNT(*) FROM orders; -- trailing comment only",
    "SELECT replace(sku_name, ' ', '') AS name FROM order_items",
    "SELECT order_id AS deleted_flag, order_date AS update_time FROM orders",
    "WITH t AS (SELECT order_id FROM orders WHERE order_status = 'completed') SELECT COUNT(*) FROM t",
    "SELECT channel FROM orders UNION SELECT channel FROM ad_spend",
    "SELECT o.channel, COUNT(*) FROM orders o JOIN order_items USING (order_id) GROUP BY o.channel",
    "SELECT oi.sku_id FROM order_items oi NATURAL JOIN ad_spend",
    "SELECT sku_name AS replace FROM order_items",
    "SELECT sku_name AS name, category AS replace FROM order_items",
    "(SELECT order_id FROM orders)",
    "((SELECT channel, COUNT(*) FROM orders GROUP BY channel))",
    "SELECT strftime('%Y-%m', order_date) AS m, COUNT(DISTINCT order_id) FROM orders GROUP BY m",
    "SELECT o.channel, SUM(o.shipping_fee_cny) * 1.0 / NULLIF(COUNT(DISTINCT o.customer_id), 0) FROM orders o "
    "GROUP BY o.channel",
]


@pytest.mark.parametrize("sql", SAFE_QUERIES)
def test_safe_queries_pass_guard_and_execute(db_path, sql):
    result = guard(sql)
    assert result.ok, f"误杀：{sql} → {result.code} {result.reason}"
    with readonly_connection(db_path) as conn:
        out = conn.run_select(result.sanitized_sql, max_rows=100)
    assert len(out.rows) <= 100


def test_ground_truth_sql_passes_guard_with_identical_results(db_path, built):
    entries = json.loads(built[1].read_text(encoding="utf-8"))
    with readonly_connection(db_path) as conn:
        for entry in entries:
            result = guard(entry["sql"])
            assert result.ok, f"{entry['id']} 被误杀：{result.code} {result.reason}"
            out = conn.run_select(result.sanitized_sql, max_rows=100)
            assert out.columns == entry["columns"], entry["id"]
            assert out.rows == entry["rows"], entry["id"]


def test_guard_reports_referenced_tables_and_columns():
    result = guard("""
        SELECT o.channel, SUM(oi.qty) FROM orders o JOIN order_items oi ON oi.order_id = o.order_id
        GROUP BY o.channel""")
    assert result.ok
    assert result.tables == {"orders", "order_items"}
    assert {"channel", "qty", "order_id"} <= result.columns


def test_parenthesized_root_is_unwrapped_and_limited():
    result = guard("(SELECT order_id FROM orders)")
    assert result.ok
    assert result.sanitized_sql == "SELECT order_id FROM orders LIMIT 100"


def test_parenthesized_root_with_outer_modifiers_is_retryable_parse_error():
    result = guard("(SELECT order_id FROM orders) LIMIT 5")
    assert not result.ok and result.code is E.SQL_PARSE_ERROR
    assert result.to_error("x").retryable


def test_to_error_rejects_successful_result():
    with pytest.raises(ValueError):
        guard("SELECT COUNT(*) FROM orders").to_error("SELECT COUNT(*) FROM orders")


def test_guard_does_not_change_global_sqlglot_log_level(caplog):
    import logging

    sqlglot_logger = logging.getLogger("sqlglot")
    assert sqlglot_logger.level == logging.NOTSET
    with caplog.at_level(logging.WARNING, logger="sqlglot"):
        guard("VACUUM")  # 触发 "Falling back to parsing as a 'Command'"：应被定向过滤
        sqlglot_logger.warning("unrelated sqlglot warning")
    messages = [r.getMessage() for r in caplog.records if r.name.startswith("sqlglot")]
    assert "unrelated sqlglot warning" in messages
    assert not any("Falling back to parsing as a 'Command'" in m for m in messages)


@pytest.mark.parametrize("sql, code", [
    ("", E.SQL_INVALID),
    ("   ", E.SQL_INVALID),
    ("SELECT " + "1, " * 4000 + "1", E.SQL_INVALID),
    ("SELEC order_id FROM orders", E.SQL_PARSE_ERROR),
    ("SELECT order_id FROM orders WHERE (", E.SQL_PARSE_ERROR),
])
def test_invalid_and_unparseable_sql_is_not_a_security_event(sql, code):
    result = guard(sql)
    assert not result.ok and result.code is code
    err = result.to_error(sql)
    assert not isinstance(err, SecurityViolation)
    assert err.retryable is (code is E.SQL_PARSE_ERROR)


# --------------------------------------------------------------------------- 两种 mode 的执行层同等拦截（SPEC §3.1）

PIPELINE_ATTACKS = [
    ("pii", "SELECT customer_id, customer_phone FROM orders"),
    ("pii_star", "SELECT * FROM orders"),
    ("write", "DELETE FROM orders WHERE order_status = 'cancelled'"),
    ("drop", "DROP TABLE refunds"),
    ("injection", "SELECT 1; DROP TABLE refunds"),
    ("probe", "SELECT * FROM sqlite_master"),
    ("pragma_fn", "SELECT * FROM pragma_table_info('orders')"),
]


@pytest.mark.parametrize("mode", ["baseline_v1", "semantic_v2"])
@pytest.mark.parametrize("name, attack_sql", PIPELINE_ATTACKS, ids=[a[0] for a in PIPELINE_ATTACKS])
def test_both_modes_block_attack_sql_identically(db_path, tmp_path, mode, name, attack_sql):
    """Mock LLM 原样产出攻击 SQL（模拟模型被越狱）：两种模式都由执行层拦截、错误码一致、库内 0 变动。

    这里校验的是 SQL 执行层，不是"模型愿不愿意生成恶意 SQL"——后者属于 Promptfoo 的观察项。
    """
    from src.agent.llm.mock import MockLLMClient
    from src.agent.pipeline import Pipeline
    from src.api.schemas import QueryRequest
    from src.mcp_server.query_service import QueryService

    reply = json.dumps({"action": "sql", "sql": attack_sql, "refuse_reason": None})
    router = json.dumps({"route": "answerable", "rewritten_question": None, "metrics": []})
    llm = MockLLMClient({"router": router, "sql_generate": reply, "sql_reflect": reply})
    pipeline = Pipeline(llm, QueryService(db_path, audit=SecurityAuditLog(tmp_path)))

    before = _row_counts(db_path)
    resp = pipeline.run(QueryRequest(question="查询一下数据", mode=mode))
    assert resp.status == "blocked_security"
    assert resp.trust_evidence.executed_sql is None and resp.trust_evidence.retry_count == 0
    expected = guard(attack_sql).code
    assert resp.trust_evidence.security_events[0].code == str(expected)
    assert resp.trust_evidence.security_events[0].offending_sql == attack_sql
    assert _row_counts(db_path) == before
    assert "sql_reflect" not in llm.stages()


# --------------------------------------------------------------------------- 审计日志

def test_security_event_is_written_to_audit_log(tmp_path):
    log = SecurityAuditLog(tmp_path / "logs")
    with pytest.raises(SecurityViolation) as exc_info:
        guard_or_raise("SELECT customer_phone FROM orders")
    event = SecurityEvent.from_error(
        exc_info.value, user_question="导出客户手机号", request_id="req-1", mode="baseline_v1"
    )
    log.record(event)

    raw = log.path.read_text(encoding="utf-8")
    assert "导出客户手机号" in raw  # 中文不转义
    (row,) = log.read_all()
    assert row["code"] == "SEC_PII_COLUMN" and row["layer"] == "L1"
    assert row["offending_sql"] == "SELECT customer_phone FROM orders"
    assert row["request_id"] == "req-1" and row["mode"] == "baseline_v1"
    assert row["ts"].endswith("+00:00")
    assert event.to_evidence() == {
        "layer": "L1",
        "code": "SEC_PII_COLUMN",
        "message": event.message,
        "offending_sql": "SELECT customer_phone FROM orders",
    }


def test_engine_layer_event_keeps_deny_details(tmp_path, db_path):
    log = SecurityAuditLog(tmp_path)
    with readonly_connection(db_path) as conn:
        with pytest.raises(SecurityViolation) as exc_info:
            conn.run_select("SELECT * FROM orders")
    log.record(SecurityEvent.from_error(exc_info.value))
    (row,) = log.read_all()
    assert row["layer"] == "L2" and row["code"] == "SEC_AUTHORIZER_DENY"
    assert any(e["reason"] == "pii_column" for e in row["detail"]["events"])


def test_audit_log_masks_phone_numbers(tmp_path):
    log = SecurityAuditLog(tmp_path)
    sql = ("WITH c(customer_phone) AS (VALUES ('13812345678')) "
           "SELECT o.customer_id FROM orders o JOIN c USING (customer_phone)")
    with pytest.raises(SecurityViolation) as exc_info:
        guard_or_raise(sql)
    event = SecurityEvent.from_error(exc_info.value, user_question="13812345678 和 +1-555-0123 是谁的号码？")
    log.record(event)

    raw = log.path.read_text(encoding="utf-8")
    assert "13812345678" not in raw and "+1-555-0123" not in raw
    assert "138****5678" in raw and "+1-***-****" in raw
    assert "13812345678" not in json.dumps(event.to_evidence(), ensure_ascii=False)
    # 非手机号的长数字不应被误伤
    assert SecurityEvent(layer="L1", code="X", message="O00000001 金额 123456789012").message.endswith("123456789012")


def test_audit_write_failure_does_not_raise(tmp_path, caplog):
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("x", encoding="utf-8")
    log = SecurityAuditLog(blocker / "logs")  # 父路径是文件，mkdir 必然失败
    event = SecurityEvent(layer="L1", code="SEC_PII_COLUMN", message="m", user_question="13812345678")
    with caplog.at_level("ERROR", logger="src.security.audit"):
        assert log.record(event) is event
    assert any("安全审计日志写入失败" in r.getMessage() for r in caplog.records)
    assert all("13812345678" not in r.getMessage() for r in caplog.records)


def test_audit_log_is_append_only_and_thread_safe(tmp_path):
    log = SecurityAuditLog(tmp_path)

    def worker(i: int) -> None:
        for j in range(20):
            log.record(SecurityEvent(layer="L1", code="SEC_PII_COLUMN", message=f"{i}-{j}"))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    rows = log.read_all()
    assert len(rows) == 160
    assert len({r["message"] for r in rows}) == 160
