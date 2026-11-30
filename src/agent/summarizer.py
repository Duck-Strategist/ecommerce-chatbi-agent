"""结果 → 业务结论（SPEC §3.3）。

- 非空结果：LLM 总结，只允许使用结果中的数字；
- 空结果：**不调用 LLM**，用确定性模板回显识别到的筛选条件、合法枚举值与数据覆盖范围（D3 第二道兜底），
  杜绝模型对空结果编造数字。
"""

from __future__ import annotations

import json
from typing import Any

import sqlglot
from sqlglot import exp

from src.agent.llm.base import LLMClient, LLMResponse
from src.agent.modes import load_prompt
from src.db.schema import CATEGORIES, CHANNELS, MARKETS, ORDER_STATUSES, REFUND_REASONS, REFUND_STATUSES

MAX_ROWS_IN_PROMPT = 50

_ENUMS: dict[str, tuple[str, ...]] = {
    "category": CATEGORIES,
    "channel": CHANNELS,
    "market": MARKETS,
    "order_status": ORDER_STATUSES,
    "refund_status": REFUND_STATUSES,
    "refund_reason": REFUND_REASONS,
}
_ENUM_LABELS = {"category": "品类", "channel": "渠道", "market": "市场", "order_status": "订单状态",
                "refund_status": "退款状态", "refund_reason": "退款原因"}
_DATE_COLUMNS = {"order_date", "refund_date", "spend_date"}


def _literal(node: exp.Expression) -> str:
    return node.this if isinstance(node, exp.Literal) else node.sql(dialect="sqlite")


def extract_filters(sql: str) -> list[tuple[str, str]]:
    """从 SQL 中提取 `列 = 值` / `列 IN (...)` / `列 BETWEEN a AND b` 形式的维度与日期筛选。"""
    try:
        root = sqlglot.parse_one(sql, read="sqlite")
    except Exception:
        return []
    found: list[tuple[str, str]] = []
    wanted = set(_ENUMS) | _DATE_COLUMNS
    kinds = (exp.EQ, exp.In, exp.Between, exp.GTE, exp.LTE, exp.GT, exp.LT)
    for node in root.walk(bfs=False):  # 深度优先 = 与 SQL 书写顺序一致
        if not isinstance(node, kinds):
            continue
        col = node.this
        if not isinstance(col, exp.Column) or col.name.lower() not in wanted:
            continue
        name = col.name.lower()
        # 只认"列 与 字面量"的比较；`a.category = s.category` 之类的 JOIN 条件不是用户筛选
        if isinstance(node, exp.In):
            if not node.expressions or not all(isinstance(e, exp.Literal) for e in node.expressions):
                continue
            found.append((name, "IN (" + ", ".join(_literal(e) for e in node.expressions) + ")"))
        elif isinstance(node, exp.Between):
            low, high = node.args.get("low"), node.args.get("high")
            if not (isinstance(low, exp.Literal) and isinstance(high, exp.Literal)):
                continue
            found.append((name, f"在 {_literal(low)} 至 {_literal(high)} 之间"))
        elif not isinstance(node.expression, exp.Literal):
            continue
        elif isinstance(node, exp.EQ):
            found.append((name, f"= {_literal(node.expression)}"))
        else:
            op = {exp.GTE: ">=", exp.LTE: "<=", exp.GT: ">", exp.LT: "<"}[type(node)]
            found.append((name, f"{op} {_literal(node.expression)}"))
    return list(dict.fromkeys(found))


def empty_result_answer(executed_sql: str | None, date_range: str) -> str:
    filters = extract_filters(executed_sql) if executed_sql else []
    lines = ["在所选条件下未查询到任何数据。"]
    if filters:
        lines.append("系统识别到的筛选条件：" + "；".join(f"{c} {cond}" for c, cond in filters) + "。")
        for col in dict.fromkeys(c for c, _ in filters):
            if col in _ENUMS:
                lines.append(f"可选的{_ENUM_LABELS[col]}：{'、'.join(_ENUMS[col])}。")
    lines.append(f"当前数据覆盖范围：{date_range}。请调整筛选条件后重试。")
    return "\n".join(lines)


def _caveat_block(caveats: list[str] | None) -> str:
    if not caveats:
        return ""
    return "\n回答末尾需用一句话向业务方说明以下口径：\n" + "\n".join(f"- {c}" for c in caveats)


def summarize(
    llm: LLMClient,
    question: str,
    executed_sql: str,
    columns: list[str],
    rows: list[list[Any]],
    *,
    truncated: bool = False,
    caveats: list[str] | None = None,
) -> LLMResponse:
    system = load_prompt("summarize.md").replace("{{CAVEATS}}", _caveat_block(caveats))
    payload = {
        "question": question,
        "executed_sql": executed_sql,
        "columns": columns,
        "rows": rows[:MAX_ROWS_IN_PROMPT],
        "row_count": len(rows),
        "truncated": truncated or len(rows) > MAX_ROWS_IN_PROMPT,
    }
    return llm.chat(
        [{"role": "system", "content": system},
         {"role": "user", "content": json.dumps(payload, ensure_ascii=False, default=str)}],
        stage="summarize",
        temperature=0.3,
    )


def fallback_answer(columns: list[str], rows: list[list[Any]], truncated: bool) -> str:
    """总结节点失败时的确定性兜底：不给结论，只说明查询已成功并引导查看图表。"""
    suffix = "（结果已截断，仅展示前 100 行）" if truncated else ""
    return f"查询已成功执行，共返回 {len(rows)} 行、{len(columns)} 列数据{suffix}。自动总结暂不可用，请直接查看下方图表 / 表格。"
