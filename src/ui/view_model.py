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
    frame: pd.DataFrame
    x: str | None
    y: list[str]


def chart_data(spec: dict[str, Any] | None) -> ChartData | None:
    """把 `chart_spec` 转成 DataFrame；无数据返回 None。

    数值列以 `chart_spec.y` 为准，只保留确实存在且可转为数值的列；不满足作图条件时退化为表格。
    """
    if not spec or not spec.get("columns"):
        return None
    columns: list[str] = list(spec["columns"])
    rows = spec.get("rows") or []
    frame = pd.DataFrame(rows, columns=columns) if rows else pd.DataFrame(columns=columns)
    kind = spec.get("type") or "table"
    x = spec.get("x")
    y = [c for c in (spec.get("y") or []) if c in frame.columns and c != x]
    for col in y:
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
    y = [c for c in y if frame[c].notna().any()]
    if kind in ("line", "bar") and (frame.empty or x not in frame.columns or not y):
        kind = "table"
    return ChartData(kind=kind, frame=frame, x=x if kind != "table" else None, y=y if kind != "table" else [])


def format_cost(cost: float | None) -> str:
    return "—" if cost is None else f"¥{cost:.4f}"
