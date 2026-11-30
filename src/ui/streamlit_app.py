"""Streamlit 前端（SPEC §5.2）。

启动：`uv run streamlit run src/ui/streamlit_app.py`（后端地址取环境变量 `API_BASE_URL`，默认 http://localhost:8000）

硬约束：只通过 HTTP 调用 `/api/query`、`/api/meta`、`/api/health`，禁止 import `src.agent` 等后端模块。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

# `streamlit run` 只把脚本所在目录放进 sys.path，这里补上项目根目录以便 `import src.ui.*`
_ROOT = str(Path(__file__).resolve().parents[2])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import logging  # noqa: E402
import time  # noqa: E402

import streamlit as st  # noqa: E402

from src.ui import api_client  # noqa: E402
from src.ui.view_model import (  # noqa: E402
    MODE_LABELS,
    MODES,
    Turn,
    build_history,
    chart_data,
    compose_clarification_reply,
    format_cost,
    md_escape,
    status_badge,
)

_logger = logging.getLogger(__name__)

META_RETRY_INTERVAL_S = 30.0  # 后端不可达时自动重试 meta / health 的最小间隔（手动「重新连接」不受限）
MAX_QUESTION_CHARS = 2_000  # 与 QueryRequest.question 上限一致
REPLY_CTX_SUFFIX = "_reply_ctx"

st.set_page_config(page_title="电商多渠道可信智能问数", page_icon="📊", layout="wide")

ss = st.session_state
ss.setdefault("turns", [])  # list[Turn]
ss.setdefault("pending", None)  # 待发送的请求 {"question", "is_reply"}（来自示例按钮或追问选项）
if "client" not in ss:
    ss.client = api_client.default_client()
client: api_client.ApiClient = ss.client


def md_code(value: Any) -> str:
    """把不可信短文本放进行内代码；去掉反引号以免提前闭合。"""
    return f"`{str(value).replace('`', '')}`"


def _load_meta() -> dict[str, Any] | None:
    try:
        return client.meta()
    except api_client.ApiError:
        return None


def _load_health() -> dict[str, Any] | None:
    try:
        return client.health()
    except api_client.ApiError:
        return None


def refresh_backend_info() -> None:
    ss.meta, ss.health = _load_meta(), _load_health()
    ss.backend_checked_at = time.monotonic()


# 失败时不在每次重跑都重试（不可达主机会让每次点击都卡在连接超时上），按间隔退避
if ss.get("meta") is None and time.monotonic() - ss.get("backend_checked_at", float("-inf")) >= META_RETRY_INTERVAL_S:
    refresh_backend_info()


def queue(question: str, *, is_reply: bool = False) -> None:
    ss.pending = {"question": question, "is_reply": is_reply}


# --------------------------------------------------------------------------- 侧边栏

with st.sidebar:
    st.header("📊 可信智能问数")
    health = ss.get("health")
    if health is None:
        st.error(f"后端不可达：{client.base_url}")
    elif health.get("status") == "ok":
        st.success(f"后端正常 · 模型 {health.get('llm', {}).get('model')}")
    else:
        db_ok = health.get("db", {}).get("ok")
        llm_ok = health.get("llm", {}).get("configured")
        audit_ok = health.get("audit_log", {}).get("writable", True)
        st.warning(f"后端降级 · 数据库 {'✓' if db_ok else '✗'} · LLM {'✓' if llm_ok else '✗'}"
                   f" · 审计日志 {'✓' if audit_ok else '✗'}")
    if st.button("🔄 重新连接", width="stretch"):
        refresh_backend_info()
        st.rerun()

    st.divider()
    ab_mode = st.toggle("A/B 对比（两种 mode 同时请求）", key="ab_mode")
    mode = st.radio(
        "问数模式",
        MODES,
        index=MODES.index("semantic_v2"),
        format_func=MODE_LABELS.get,
        key="mode",
        disabled=ab_mode,
    )

    meta = ss.get("meta") or {}
    examples = meta.get("example_questions") or []
    if examples:
        st.divider()
        st.subheader("示例问题")
        picked = st.selectbox(
            "取自 seed evals",
            examples,
            format_func=lambda e: f"{e['id']} · {e['question'][:28]}{'…' if len(e['question']) > 28 else ''}",
            key="example_pick",
        )
        st.caption(f"类别：{picked['category']}")
        # 示例问题永远是全新问题，不继承追问上下文
        st.button("发送示例", on_click=queue, args=(picked["question"],), width="stretch")
    if cov := meta.get("data_coverage"):
        st.caption(f"数据范围：{cov.get('date_range', '?')}")

    st.divider()
    if st.button("🗑️ 清空对话", width="stretch"):
        ss.turns, ss.pending = [], None
        st.rerun()


# --------------------------------------------------------------------------- 渲染


def render_chart(resp: dict[str, Any], key: str) -> None:
    spec = resp.get("chart_spec") or {}
    data = chart_data(spec)
    if data is None:
        return
    if data.kind in ("line", "bar"):
        metric = data.y[0]
        if len(data.y) > 1:
            metric = st.selectbox("图表指标", data.y, key=f"{key}_metric")
        if data.kind == "line":
            st.line_chart(data.plot_frame, x=data.x, y=metric)
        else:
            st.bar_chart(data.plot_frame, x=data.x, y=metric, sort=False)  # 保留 SQL 的 ORDER BY 顺序
        with st.expander(f"📋 数据明细（{len(data.frame)} 行）"):
            st.dataframe(data.frame, hide_index=True, width="stretch")
    elif not data.frame.empty:
        st.dataframe(data.frame, hide_index=True, width="stretch")
    if spec.get("truncated"):
        st.caption("⚠️ 结果已按 100 行上限截断")


def render_clarification(resp: dict[str, Any], key: str, interactive: bool) -> None:
    clar = resp.get("clarification") or {}
    questions: list[str] = clar.get("questions") or []
    options: list[list[str]] = clar.get("options") or []
    if not options:
        return
    selections: list[str | None] = []
    for i, opts in enumerate(options):
        label = md_escape(questions[i]) if i < len(questions) else f"请选择（{i + 1}）"
        selections.append(st.pills(label, opts, key=f"{key}_clar_{i}", disabled=not interactive))
    if not interactive:
        return
    reply = compose_clarification_reply(selections)
    if len(options) > 1 and reply is None:
        st.caption("请为每个问题各选一项，选齐后自动发送。")
    # 直接在输入框打字时，默认视为对本追问的回复；取消勾选则作为全新问题发送（不带上下文）
    st.checkbox("在输入框中直接回复本追问（携带上下文）", value=True, key=f"{key}{REPLY_CTX_SUFFIX}")
    if reply is not None and ss.pending is None:
        # 不在这里 rerun：本轮脚本末尾会消费 pending 并发请求，追加新轮次后该追问即不再是最后一轮
        queue(reply, is_reply=True)


def render_evidence(resp: dict[str, Any]) -> None:
    ev = resp.get("trust_evidence") or {}
    with st.expander("🔍 信任证据", expanded=resp.get("status") == "success"):
        if ev.get("rewritten_question"):
            st.markdown(f"**系统理解的问题：** {md_escape(ev['rewritten_question'])}")
        metrics = ev.get("matched_metrics") or []
        st.markdown("**命中口径：** " + (" ".join(md_code(m) for m in metrics) if metrics else "—"))
        st.markdown(f"**ReAct 纠错次数：** {ev.get('retry_count', 0)}")
        st.markdown("**实际执行的 SQL：**")
        if ev.get("executed_sql"):
            st.code(ev["executed_sql"], language="sql", wrap_lines=True)
        else:
            st.caption("未执行任何 SQL")
        if caveats := ev.get("caveats"):
            st.markdown("**口径披露：**")
            for c in caveats:
                st.markdown(f"- {md_escape(c)}")
        if failed := ev.get("failed_attempts"):
            st.markdown("**失败尝试：**")
            for i, f in enumerate(failed, 1):
                st.markdown(f"{i}\\. {md_code(f.get('error_code'))} {md_escape(f.get('error_message') or '')}")
                if f.get("sql"):
                    st.code(f["sql"], language="sql", wrap_lines=True)

    obs = resp.get("observability")
    with st.expander("📈 可观测性"):
        if not obs:
            st.caption("无（请求未到达后端）")
        else:
            st.markdown(f"**模型：** {md_code(obs.get('model_name') or '—')}")  # 模型名较长，不放进 metric 以免被截断
            c1, c2, c3 = st.columns(3)
            c1.metric("耗时", f"{obs.get('latency_ms', 0)} ms")
            c2.metric("Tokens（入/出）", f"{obs.get('prompt_tokens', 0)} / {obs.get('completion_tokens', 0)}")
            c3.metric("估算成本", format_cost(obs.get("estimated_cost_cny")))
            if resp.get("request_id"):
                st.caption(f"request_id: {resp['request_id']}")

    events = ev.get("security_events") or []
    guards = ev.get("guard_actions") or []
    label = f"🛡️ 安全事件（{len(events)}）" if events else "🛡️ 安全事件"
    with st.expander(label, expanded=bool(events)):
        if not events and not guards:
            st.caption("无安全事件")
        for e in events:
            st.markdown(f"**\\[{md_escape(e.get('layer'))}\\] {md_code(e.get('code'))}** — {md_escape(e.get('message'))}")
            if e.get("offending_sql"):
                st.caption("被拦截的原始 SQL（未执行）：")
                st.code(e["offending_sql"], language="sql", wrap_lines=True)
        if guards:
            st.markdown("**护栏改写：** " + "，".join(md_code(g) for g in guards))


def render_response(resp: dict[str, Any], key: str, interactive: bool) -> None:
    """单条结果渲染失败只影响这一条，不能让持久化在 session 中的坏结果拖垮之后每一次重跑。"""
    try:
        st.markdown(status_badge(resp.get("status", "error")))
        st.markdown(md_escape(resp.get("answer") or ""))
        if resp.get("status") == "need_clarification":
            render_clarification(resp, key, interactive)
        render_chart(resp, key)
        render_evidence(resp)
    except Exception:
        _logger.exception("渲染结果失败 key=%s", key)
        st.error("该条结果渲染失败（数据结构异常），原始 JSON 如下：")
        st.json(resp, expanded=False)


def render_turn(turn: Turn, idx: int, is_last: bool) -> None:
    with st.chat_message("user"):
        st.markdown(md_escape(turn.question))
        if turn.history:
            st.caption(f"↩︎ 携带 {len(turn.history)} 条上下文（追问回复）")
    with st.chat_message("assistant"):
        modes = [m for m in MODES if m in turn.responses]
        if len(modes) == 1:
            render_response(turn.responses[modes[0]], f"t{idx}_{modes[0]}", is_last)
            st.caption(f"mode: {modes[0]}")
        else:
            cols = st.columns(len(modes))
            for col, m in zip(cols, modes, strict=True):
                with col:
                    st.subheader(MODE_LABELS[m])
                    render_response(turn.responses[m], f"t{idx}_{m}", is_last)


# --------------------------------------------------------------------------- 主区

st.title("电商多渠道可信智能问数 Agent")
st.caption("内贸（Tmall / Douyin）与跨境（Amazon_US / TikTok_US）· 数据截至 2026-10-31 · 只读查询")

turns: list[Turn] = ss.turns
for i, t in enumerate(turns):
    render_turn(t, i, is_last=i == len(turns) - 1)

def typed_reply_enabled(turns: list[Turn]) -> bool:
    """输入框直接打字时是否视为对上一轮追问的回复（由追问下方的勾选框决定，默认是）。"""
    if not turns:
        return False
    last = turns[-1]
    resp = last.clarifying_response()
    if resp is None:
        return False
    return bool(ss.get(f"t{len(turns) - 1}_{resp.get('mode')}{REPLY_CTX_SUFFIX}", True))


typed = st.chat_input("用自然语言提问，例如：2026年10月各渠道的 GMV 和已完成订单量？", max_chars=MAX_QUESTION_CHARS)
request = {"question": typed, "is_reply": typed_reply_enabled(turns)} if typed else ss.pending
if request:
    ss.pending = None
    question = request["question"]
    modes = list(MODES) if ab_mode else [mode]
    # 只有追问选项 / 明确的追问回复才携带上下文；示例问题与全新问题一律不带
    history = build_history(turns) if request["is_reply"] else []
    with st.chat_message("user"):
        st.markdown(md_escape(question))
    with st.spinner("分析中……" if len(modes) == 1 else "两种模式并发分析中……"):
        responses = client.query_modes(question, modes, history)
    turns.append(Turn(question=question, responses=responses, history=history))
    # 每次提问后刷新侧边栏健康状态（后端可能已恢复 / 宕机 / 补配了 Key）
    if ss.get("meta") is None:
        refresh_backend_info()
    else:
        ss.health = _load_health()
    st.rerun()
