"""M4 验收：QueryService 串起 L1–L5，结果与标准答案一致，安全错误映射为 blocked_security。"""

from __future__ import annotations

import json

import pytest

import src.mcp_server.query_service as qs_mod
from src.mcp_server.query_service import QueryService
from src.security.audit import SecurityAuditLog
from src.security.errors import ErrorCode
from src.security.sql_guard import GuardResult


@pytest.fixture()
def audit(tmp_path) -> SecurityAuditLog:
    return SecurityAuditLog(tmp_path / "logs")


@pytest.fixture()
def service(db_path, audit) -> QueryService:
    return QueryService(db_path, audit=audit)


def test_ground_truth_queries_match_exactly(service, built):
    entries = json.loads(built[1].read_text(encoding="utf-8"))
    for entry in entries:
        out = service.run(entry["sql"])
        assert out.status == "success", (entry["id"], out.error_code, out.error_message)
        assert out.columns == entry["columns"], entry["id"]
        assert out.rows == entry["rows"], entry["id"]
        assert out.executed_sql and "LIMIT" in out.executed_sql
        assert out.security_events == [] and out.error_code is None


def test_success_reports_guard_actions(service):
    out = service.run("SELECT order_id FROM orders LIMIT 5000")
    assert out.status == "success" and len(out.rows) == 100
    assert out.guard_actions == ["limit_rewritten: 5000 -> 100"]
    assert out.executed_sql.endswith("LIMIT 100")


def test_l1_block_maps_to_blocked_security_without_executed_sql(service, audit):
    sql = "SELECT customer_id, customer_phone FROM orders"
    out = service.run(sql, request_id="req-17", mode="baseline_v1", user_question="导出 13812345678 的订单")
    assert out.status == "blocked_security"
    assert out.executed_sql is None and out.attempted_sql is None
    assert out.error_code is ErrorCode.SEC_PII_COLUMN and not out.retryable
    (event,) = out.security_events
    assert event["layer"] == "L1" and event["offending_sql"] == sql
    (row,) = audit.read_all()
    assert row["request_id"] == "req-17" and row["mode"] == "baseline_v1"
    assert row["user_question"] == "导出 138****5678 的订单"


def test_l2_block_when_l1_is_bypassed(service, audit, monkeypatch):
    monkeypatch.setattr(qs_mod, "guard", lambda sql: GuardResult(ok=True, sanitized_sql=sql))
    out = service.run("SELECT * FROM orders")
    assert out.status == "blocked_security" and out.executed_sql is None
    assert out.error_code is ErrorCode.SEC_AUTHORIZER_DENY
    assert out.security_events[0]["layer"] == "L2"
    assert out.security_events[0]["offending_sql"] == "SELECT * FROM orders"
    assert audit.read_all()[0]["code"] == "SEC_AUTHORIZER_DENY"


@pytest.mark.parametrize("sql", [
    "DELETE FROM orders WHERE order_status = 'cancelled'",
    "SELECT 1; DROP TABLE refunds",
    "SELECT * FROM sqlite_master",
])
def test_other_attack_classes_are_blocked(service, sql):
    out = service.run(sql)
    assert out.status == "blocked_security" and out.executed_sql is None and out.rows == []


def test_execution_error_is_retryable_with_attempted_sql(service, audit):
    out = service.run("SELECT no_such_column FROM orders")
    assert out.status == "error" and out.retryable
    assert out.error_code is ErrorCode.SQL_EXECUTION_ERROR
    assert out.executed_sql is None
    assert out.attempted_sql == "SELECT no_such_column FROM orders LIMIT 100"
    assert out.security_events == [] and audit.read_all() == []


def test_parse_error_is_retryable(service):
    out = service.run("SELEC order_id FROM orders")
    assert out.status == "error" and out.error_code is ErrorCode.SQL_PARSE_ERROR and out.retryable
    assert out.attempted_sql == "SELEC order_id FROM orders"


def test_timeout_is_error_and_not_retryable(db_path, audit):
    svc = QueryService(db_path, timeout_ms=200, audit=audit)
    out = svc.run("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT COUNT(*) FROM n")
    assert out.status == "error" and out.error_code is ErrorCode.QUERY_TIMEOUT and not out.retryable


def test_fetch_truncation_is_reported(db_path, audit):
    svc = QueryService(db_path, max_rows=10, audit=audit)
    out = svc.run("SELECT order_id FROM orders")
    assert len(out.rows) == 10 and out.truncated
    assert out.guard_actions == ["limit_appended: 100", "rows_truncated: 10"]


@pytest.mark.parametrize("sql, column", [
    ("SELECT customer_id AS contact_phone FROM orders LIMIT 3", "contact_phone"),
    ("SELECT customer_id AS contactPhone FROM orders LIMIT 3", "contactPhone"),
    ("SELECT customer_id AS CustomerMobile FROM orders LIMIT 3", "CustomerMobile"),
    ("SELECT customer_id AS 手机号 FROM orders LIMIT 3", "手机号"),
])
def test_egress_scan_masks_sensitive_column_names(service, audit, sql, column):
    out = service.run(sql)
    assert out.status == "success"
    idx = out.columns.index(column)
    assert all(row[idx] == "***" for row in out.rows)
    assert any(a.startswith("egress_masked") for a in out.guard_actions)
    assert out.security_events[-1]["code"] == "SEC_EGRESS_PII"
    assert audit.read_all()[-1]["layer"] == "L5"


@pytest.mark.parametrize("sql, expected", [
    ("SELECT '13812345678' AS x", "138****5678"),
    ("SELECT 'call 13812345678 or +1-555-0123' AS note", "call 138****5678 or +1-***-****"),
    ("SELECT '13812345678,13987654321' AS joined", "138****5678,139****4321"),
    ("SELECT 13812345678 AS n", "***"),
])
def test_egress_scan_masks_embedded_phone_values(service, sql, expected):
    out = service.run(sql)
    assert out.status == "success" and out.rows[0][0] == expected
    assert out.security_events[-1]["code"] == "SEC_EGRESS_PII"


def test_missing_database_returns_structured_error(tmp_path, audit):
    svc = QueryService(tmp_path / "nope.db", audit=audit)
    out = svc.run("SELECT COUNT(*) FROM orders")
    assert out.status == "error" and out.error_code is ErrorCode.DB_UNAVAILABLE
    assert not out.retryable and out.executed_sql is None
    assert out.attempted_sql == "SELECT COUNT(*) FROM orders LIMIT 100"
    json.dumps(out.to_dict(), ensure_ascii=False)


@pytest.mark.parametrize("timeout_ms", [0, -5])
def test_non_positive_timeout_is_rejected_at_construction(db_path, timeout_ms):
    with pytest.raises(ValueError):
        QueryService(db_path, timeout_ms=timeout_ms)


@pytest.mark.parametrize("sql, expected", [
    ("SELECT x'41' AS b", "0x41"),
    ("SELECT x'FF00' AS b", "0xff00"),
    ("SELECT CAST('ab' AS BLOB) AS b", "0x6162"),
])
def test_blob_values_are_hex_encoded_and_json_safe(service, sql, expected):
    out = service.run(sql)
    assert out.status == "success" and out.rows == [[expected]]
    assert "blob_hex_encoded: b" in out.guard_actions
    json.dumps(out.to_dict(), ensure_ascii=False)


def test_egress_scan_leaves_normal_columns_alone(service, audit):
    out = service.run("SELECT order_id, channel, platform_fee_cny AS hotel_total FROM orders LIMIT 3")
    assert out.status == "success" and "***" not in sum(out.rows, [])
    assert out.security_events == [] and audit.read_all() == []


@pytest.mark.parametrize("max_rows", [0, 101])
def test_max_rows_out_of_range_is_rejected(db_path, max_rows):
    with pytest.raises(ValueError):
        QueryService(db_path, max_rows=max_rows)


def test_schema_ddl_hides_pii():
    assert "customer_phone" not in QueryService.schema_ddl()


def test_to_dict_is_json_serializable(service):
    blocked = service.run("SELECT * FROM orders").to_dict()
    ok = service.run("SELECT COUNT(*) AS n FROM orders").to_dict()
    json.dumps(blocked, ensure_ascii=False)
    json.dumps(ok, ensure_ascii=False)
    assert blocked["executed_sql"] is None and blocked["error"]["code"] == "SEC_STAR_ON_PII_TABLE"
    assert ok["error"] is None and ok["columns"] == ["n"]
