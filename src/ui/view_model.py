"""与 Streamlit 无关的纯函数：状态徽标、多轮 history 组装、追问回复拼接、图表数据整理。

单独成模块是为了让 pytest 不启动 Streamlit 也能覆盖前端的关键逻辑。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pandas as pd

MODES = ("baseline_v1", "semantic_v2")
MODE_LABELS = {"baseline_v1": "baseline_v1 · 裸模型对照组", "semantic_v2": "semantic_v2 · 语义层生产版"}

# 5 种 status 各自的颜色与文案（SPEC §5.2）
STATUS_BADGES: dict[str, tuple[str, str]] = {
    "success": ("green", "✅ 查询成功"),
    "need_clarification": ("orange", "❓ 需要澄清"),
    "refused_out_of_scope": ("gray", "🚫 超出范围"),
    "blocked_security": ("red", "🛡️ 安全拦截"),
    "error": ("violet", "⚠️ 执行出错"),
}

MAX_HISTORY_MESSAGES = 20  # 与 QueryRequest.history 上限一致
MAX_MESSAGE_CHARS = 4_000  # 与 Message.content 上限一致


def status_badge(status: str) -> str:
    """返回 Streamlit markdown 徽标语法，例如 `:green-badge[✅ 查询成功]`。"""
    color, label = STATUS_BADGES.get(status, ("gray", f"未知状态 {status}"))
    return f":{color}-badge[{label}]"


# --------------------------------------------------------------------------- 多轮追问


@dataclass
class Turn:
    """一次提问：同一个问题可能同时发给多个 mode（A/B 对比）。"""

    question: str
    responses: dict[str, dict[str, Any]]
    history: list[dict[str, str]]

    def clarifying_response(self) -> dict[str, Any] | None:
        """本轮触发追问的响应（优先 semantic_v2；baseline 无 Router，理论上不会追问）。"""
        for mode in reversed(MODES):
            r = self.responses.get(mode)
            if r and r.get("status") == "need_clarification" and r.get("clarification"):
                return r
        return None


def _clip(text: str) -> str:
    return text if len(text) <= MAX_MESSAGE_CHARS else text[: MAX_MESSAGE_CHARS - 1] + "…"


def build_history(turns: list[Turn]) -> list[dict[str, str]]:
    """下一次请求要携带的 history。

    只有当最近一轮是追问（need_clarification）时才携带上下文：从最后一轮往前收集连续的追问轮次，
    组成「用户问题 → 助手追问 → 用户回答 → ……」。普通的新问题不带 history，避免额外的改写调用与 token。
    A/B 模式下两种 mode 使用同一份 history，保证对比公平。
    """
    chain: list[Turn] = []
    for turn in reversed(turns):
        if turn.clarifying_response() is None:
            break
        chain.append(turn)
    if not chain:
        return []
    messages: list[dict[str, str]] = []
    for turn in reversed(chain):
        resp = turn.clarifying_response()
        assert resp is not None
        messages.append({"role": "user", "content": _clip(turn.question)})
        messages.append({"role": "assistant", "content": _clip(_assistant_text(resp))})
    return messages[-MAX_HISTORY_MESSAGES:]


def _assistant_text(resp: dict[str, Any]) -> str:
    answer = (resp.get("answer") or "").strip()
    questions = (resp.get("clarification") or {}).get("questions") or []
    missing = [q for q in questions if q not in answer]
    return "\n".join([answer, *missing]).strip() or "请补充问题细节。"


def compose_clarification_reply(selections: list[str | None]) -> str | None:
    """把每个追问问题的选项拼成一句回答；有问题未选时返回 None（不发请求）。"""
    if not selections or any(not s for s in selections):
        return None
    return "，".join(s for s in selections if s)


# --------------------------------------------------------------------------- 图表


@dataclass
class ChartData:
    kind: str  # line | bar | table
    frame: pd.DataFrame  # 原样展示用（不做类型转换，保证与执行结果一致）
    plot_frame: pd.DataFrame  # 作图用：y 列已转为数值
    x: str | None
    y: list[str]


def dedupe_columns(columns: list[Any]) -> list[str]:
    """SQL 结果可能出现同名列（如两个未起别名的 COUNT(*)），DataFrame / Arrow 不接受，按出现顺序加 `_2`、`_3` 后缀。"""
    seen: dict[str, int] = {}
    taken = {str(c) for c in columns}
    out: list[str] = []
    for col in columns:
        name = str(col)
        if name not in seen:
            seen[name] = 1
            out.append(name)
            continue
        n = seen[name]
        while True:
            n += 1
            candidate = f"{name}_{n}"
            if candidate not in taken:
                break
        seen[name] = n
        taken.add(candidate)
        out.append(candidate)
    return out


def chart_data(spec: dict[str, Any] | None) -> ChartData | None:
    """把 `chart_spec` 转成 DataFrame；无数据返回 None。

    数值列以 `chart_spec.y` 为准，只保留确实存在且可转为数值的列；不满足作图条件时退化为表格。
    """
    if not spec or not spec.get("columns"):
        return None
    raw_columns = list(spec["columns"])
    columns = dedupe_columns(raw_columns)
    rows = spec.get("rows") or []
    frame = pd.DataFrame(rows, columns=columns) if rows else pd.DataFrame(columns=columns)

    # 同名列去重后，spec 中的列名可能对应多列：x 取第一列，y 展开为全部同名列
    by_name: dict[str, list[str]] = {}
    for raw, uniq in zip(raw_columns, columns, strict=True):
        by_name.setdefault(str(raw), []).append(uniq)
    x_raw = spec.get("x")
    x = by_name[str(x_raw)][0] if x_raw is not None and str(x_raw) in by_name else None
    y: list[str] = []
    for name in spec.get("y") or []:
        for col in by_name.get(str(name), []):
            if col != x and col not in y:
                y.append(col)

    plot_frame = frame.copy()
    for col in y:
        plot_frame[col] = pd.to_numeric(plot_frame[col], errors="coerce")
    y = [c for c in y if plot_frame[c].notna().any()]
    kind = spec.get("type") or "table"
    if kind not in ("line", "bar") or frame.empty or x is None or not y:
        kind = "table"
    if kind == "table":
        return ChartData(kind="table", frame=frame, plot_frame=frame, x=None, y=[])
    return ChartData(kind=kind, frame=frame, plot_frame=plot_frame, x=x, y=y)


_MD_SPECIAL = set("\\`*_{}[]()#+-.!|$<>:~=^")


def md_escape(text: Any) -> str:
    """转义不可信文本（用户问题、模型回答、改写问句、安全事件说明）中的 Markdown / LaTeX / Streamlit 指令字符。

    防止 `$35.2 … $31.0` 被渲染成公式、`:red[...]` / `![](url)` 被解释执行；换行保留。
    """
    s = "" if text is None else str(text)
    return "".join("\\" + ch if ch in _MD_SPECIAL else ch for ch in s).replace("\n", "  \n")


def format_cost(cost: float | None) -> str:
    return "—" if cost is None else f"¥{cost:.4f}"
