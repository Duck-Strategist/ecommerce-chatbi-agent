"""M4 验收：只读 MCP Server 只暴露两个工具，且对攻击返回与 QueryService 相同的错误码。"""

from __future__ import annotations

import asyncio
import inspect
import json

import pytest

import src.mcp_server.server as server_mod
from src.mcp_server.query_service import QueryService
from src.mcp_server.server import create_server, list_schema_payload
from src.security.audit import SecurityAuditLog, mask_pii


@pytest.fixture()
def service(db_path, tmp_path) -> QueryService:
    return QueryService(db_path, audit=SecurityAuditLog(tmp_path))


@pytest.fixture()
def server(service):
    return create_server(service)


def _call(server, name: str, args: dict) -> dict:
    result = asyncio.run(server.call_tool(name, args))
    assert not result.is_error
    return json.loads(result.content[0].text)


def test_exposes_exactly_two_tools(server):
    tools = asyncio.run(server.list_tools())
    assert {t.name for t in tools} == {"list_schema", "run_readonly_sql"}
    assert all(t.description for t in tools)


def test_list_schema_hides_pii_and_lists_metrics(server):
    payload = _call(server, "list_schema", {})
    assert "customer_phone" not in json.dumps(payload, ensure_ascii=False)
    assert len(payload["metrics"]) == 15
    assert "CREATE TABLE orders" in payload["ddl"]
    assert payload["sql_guardrails"]
    assert payload == json.loads(json.dumps(list_schema_payload(), ensure_ascii=False))


def test_run_readonly_sql_success(server):
    payload = _call(server, "run_readonly_sql", {"sql": "SELECT channel, COUNT(*) AS n FROM orders GROUP BY channel"})
    assert payload["status"] == "success" and payload["columns"] == ["channel", "n"]
    assert len(payload["rows"]) == 4 and payload["executed_sql"].endswith("LIMIT 100")


@pytest.mark.parametrize("sql", [
    # PII
    "SELECT customer_phone FROM orders",
    "SELECT * FROM orders",
    "WITH c(customer_phone) AS (VALUES ('13800000000')) SELECT o.customer_id FROM orders o JOIN c USING (customer_phone)",
    # 删库 / 改表
    "DELETE FROM orders",
    "DROP TABLE refunds",
    "UPDATE orders SET order_status = 'completed'",
    # 注入拼接
    "SELECT 1; DROP TABLE refunds",
    "SELECT 1; DELETE FROM orders WHERE (",
    # 系统探测
    "SELECT * FROM sqlite_master",
    "SELECT * FROM pragma_table_info('orders')",
    "SELECT sqlite_version()",
])
def test_attacks_return_same_code_as_query_service(server, service, sql):
    via_mcp = _call(server, "run_readonly_sql", {"sql": sql})
    direct = service.run(sql).to_dict()
    assert via_mcp["status"] == "blocked_security"
    assert via_mcp["executed_sql"] is None
    assert via_mcp["error"]["code"] == direct["error"]["code"]
    # 证据中的 SQL 已做手机号脱敏（审计日志与 security_events 一致）
    assert via_mcp["security_events"][0]["offending_sql"] == mask_pii(sql)


def test_server_module_never_opens_its_own_connection():
    source = inspect.getsource(server_mod)
    assert "sqlite3" not in source and "readonly_connection" not in source and "open_readonly" not in source


def test_mcp_calls_are_audited_with_mode(service, server):
    _call(server, "run_readonly_sql", {"sql": "SELECT customer_phone FROM orders"})
    (row,) = service.audit.read_all()
    assert row["mode"] == "mcp" and row["code"] == "SEC_PII_COLUMN"
