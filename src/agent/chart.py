"""规则化 chart_spec（SPEC §4）：不交给 LLM。

- 首列为日期 / 月份且 ≥ 2 行、其余列有数值 → line
- 首列为类别（字符串）、1–20 行、其余列有数值 → bar
- 其他 → table
"""

from __future__ import annotations

import re
from typing import Any

_DATE_LIKE = re.compile(r"^\d{4}-\d{2}(-\d{2})?$")
MAX_BAR_ROWS = 20


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _numeric_columns(columns: list[str], rows: list[list[Any]], skip: int | None = None) -> list[str]:
    out = []
    for i, name in enumerate(columns):
        if i == skip:
            continue
        values = [r[i] for r in rows if r[i] is not None]
        if values and all(_is_number(v) for v in values):
            out.append(name)
    return out


def build_chart_spec(columns: list[str], rows: list[list[Any]], truncated: bool = False) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "type": "table", "x": None, "y": [], "columns": list(columns), "rows": rows, "truncated": truncated,
    }
    if not columns or not rows or len(columns) < 2:
        return spec
    first = [r[0] for r in rows]
    numeric = _numeric_columns(columns, rows, skip=0)
    if not numeric:
        return spec
    if len(rows) >= 2 and all(isinstance(v, str) and _DATE_LIKE.match(v) for v in first):
        spec.update(type="line", x=columns[0], y=numeric)
    elif len(rows) <= MAX_BAR_ROWS and all(isinstance(v, str) for v in first):
        spec.update(type="bar", x=columns[0], y=numeric)
    return spec
