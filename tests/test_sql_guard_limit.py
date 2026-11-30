"""M3 验收：LIMIT 强制改写（CLAUDE.md §4.4 / SPEC §2.5）。"""

from __future__ import annotations

import pytest
import sqlglot

from src.db.readonly import readonly_connection
from src.security.sql_guard import MAX_LIMIT, guard


def _limit_sql(sanitized: str) -> str | None:
    root = sqlglot.parse_one(sanitized, read="sqlite")
    limit = root.args.get("limit")
    return None if limit is None else limit.expression.sql(dialect="sqlite")


@pytest.mark.parametrize("sql, expected_limit, expected_actions", [
    ("SELECT order_id FROM orders", "100", ["limit_appended: 100"]),
    ("SELECT order_id FROM orders LIMIT 500", "100", ["limit_rewritten: 500 -> 100"]),
    ("SELECT order_id FROM orders LIMIT 101", "100", ["limit_rewritten: 101 -> 100"]),
    ("SELECT order_id FROM orders LIMIT 100", "100", []),
    ("SELECT order_id FROM orders LIMIT 10", "10", []),
    ("SELECT order_id FROM orders LIMIT 0", "0", []),
    ("SELECT order_id FROM orders LIMIT -1", "100", None),
    ("SELECT order_id FROM orders LIMIT (SELECT 5000)", "100", ["limit_rewritten: (SELECT 5000) -> 100"]),
    ("SELECT order_id FROM orders LIMIT 2 * 1000", "100", None),
    ("SELECT order_id FROM orders LIMIT '500'", "100", None),
])
def test_outer_limit_is_capped(sql, expected_limit, expected_actions):
    result = guard(sql)
    assert result.ok, result.reason
    assert _limit_sql(result.sanitized_sql) == expected_limit
    if expected_actions is not None:
        assert result.guard_actions == expected_actions
    else:
        assert len(result.guard_actions) == 1 and result.guard_actions[0].startswith("limit_rewritten")


def test_offset_is_preserved():
    result = guard("SELECT order_id FROM orders LIMIT 5 OFFSET 10")
    assert result.ok and result.guard_actions == []
    assert "LIMIT 5 OFFSET 10" in result.sanitized_sql


def test_comma_limit_form_is_capped_and_offset_kept():
    result = guard("SELECT order_id FROM orders LIMIT 10, 500")
    assert result.ok
    assert "LIMIT 100 OFFSET 10" in result.sanitized_sql


def test_set_operation_limit_applies_to_outer_query():
    result = guard("SELECT channel FROM orders UNION SELECT channel FROM ad_spend LIMIT 500")
    assert result.ok
    assert result.sanitized_sql.endswith("LIMIT 100")
    assert result.guard_actions == ["limit_rewritten: 500 -> 100"]


def test_set_operation_without_limit_gets_outer_limit():
    result = guard("SELECT channel FROM orders UNION SELECT channel FROM ad_spend")
    assert result.ok and result.sanitized_sql.endswith("LIMIT 100")


def test_inner_subquery_limit_is_untouched():
    result = guard("SELECT x.sku_id FROM (SELECT sku_id FROM order_items LIMIT 1000) AS x")
    assert result.ok
    assert "LIMIT 1000" in result.sanitized_sql
    assert result.sanitized_sql.endswith("LIMIT 100")


def test_cte_query_gets_outer_limit():
    result = guard("WITH t AS (SELECT order_id FROM orders) SELECT order_id FROM t")
    assert result.ok and result.sanitized_sql.endswith("LIMIT 100")


def test_rewrite_is_idempotent():
    first = guard("SELECT order_id FROM orders LIMIT 999")
    second = guard(first.sanitized_sql)
    assert second.ok and second.sanitized_sql == first.sanitized_sql and second.guard_actions == []


def test_rewritten_query_returns_at_most_100_rows(db_path):
    result = guard("SELECT order_id FROM orders LIMIT 5000")
    with readonly_connection(db_path) as conn:
        out = conn.run_select(result.sanitized_sql, max_rows=MAX_LIMIT)
    assert len(out.rows) == MAX_LIMIT and not out.truncated
