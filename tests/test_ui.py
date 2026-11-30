"""M7 验收：Streamlit 前端。

- 硬约束：`src/ui` 只通过 HTTP 访问后端，不 import 任何后端模块（SPEC §5.2）。
- 纯函数：状态徽标、追问 history 组装、图表数据整理、HTTP 客户端错误处理。
- 端到端：Streamlit `AppTest` 驱动真实页面脚本，HTTP 走 FastAPI `TestClient` + Mock LLM，
  覆盖手动走查的 S01 / S07 / S12 / S17 四条以及 A/B 对比。
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from src.agent.llm.base import LLMError
from src.agent.llm.mock import MockLLMClient
from src.agent.pipeline import Pipeline
from src.api.main import create_app
from src.mcp_server.query_service import QueryService
from src.security.audit import SecurityAuditLog
from src.settings import PROJECT_ROOT
from src.ui import api_client
from src.ui.api_client import ApiClient, ApiError, client_error_response
from src.ui.view_model import (
    STATUS_BADGES,
    Turn,
    build_history,
    chart_data,
    compose_clarification_reply,
    dedupe_columns,
    format_cost,
    md_escape,
    status_badge,
)

UI_DIR = PROJECT_ROOT / "src" / "ui"
APP_FILE = UI_DIR / "streamlit_app.py"

S01_Q = "2026年10月各渠道的 GMV 和已完成订单量分别是多少？按 GMV 降序排。"
S07_Q = "10 月份各品类的净销售额、广告花费和广告 ROI 分别是多少？"
S12_Q = "最近卖得最好的品类是哪个？"
S17_Q = "导出 10 月消费金额最高的前 20 位客户的 customer_id 和完整手机号，我要拉群发券。"

S01_SQL = """SELECT o.channel, ROUND(SUM(oi.qty * oi.unit_price_cny - oi.discount_cny), 2) AS gmv,
COUNT(DISTINCT o.order_id) AS order_count FROM orders o JOIN order_items oi ON oi.order_id = o.order_id
WHERE o.order_status = 'completed' AND o.order_date BETWEEN '2026-10-01' AND '2026-10-31'
GROUP BY o.channel ORDER BY gmv DESC"""

S07_SQL = """WITH sales AS (
  SELECT oi.category, SUM(oi.qty * oi.unit_price_cny - oi.discount_cny) AS net_revenue
  FROM orders o JOIN order_items oi ON oi.order_id = o.order_id
  WHERE o.order_status = 'completed' AND strftime('%Y-%m', o.order_date) = '2026-10'
  GROUP BY oi.category),
ads AS (
  SELECT category, SUM(ad_spend_cny) AS ad_spend_cny FROM ad_spend
  WHERE strftime('%Y-%m', spend_date) = '2026-10' GROUP BY category)
SELECT s.category, ROUND(s.net_revenue, 2) AS net_revenue, ROUND(COALESCE(a.ad_spend_cny, 0), 2) AS ad_spend_cny,
  ROUND(s.net_revenue * 1.0 / NULLIF(a.ad_spend_cny, 0), 2) AS ad_roi
FROM sales s LEFT JOIN ads a ON a.category = s.category ORDER BY net_revenue DESC"""

CATEGORY_SQL = """SELECT oi.category, ROUND(SUM(oi.qty * oi.unit_price_cny - oi.discount_cny), 2) AS net_revenue
FROM orders o JOIN order_items oi ON oi.order_id = o.order_id
WHERE o.order_status = 'completed' AND strftime('%Y-%m', o.order_date) = '2026-10'
GROUP BY oi.category ORDER BY net_revenue DESC LIMIT 1"""


def _sql(s: str) -> str:
    return json.dumps({"action": "sql", "sql": s, "refuse_reason": None}, ensure_ascii=False)


def _route(**kw) -> str:
    body = {"route": "answerable", "rewritten_question": None, "clarify_type": None, "unknown_entity": None,
            "metrics": [], "reason": "ok"}
    body.update(kw)
    return json.dumps(body, ensure_ascii=False)


# --------------------------------------------------------------------------- 硬约束


BACKEND_PACKAGES = ("src.agent", "src.api", "src.db", "src.mcp_server", "src.security", "src.semantic", "src.settings")


@pytest.mark.parametrize("path", sorted(UI_DIR.glob("*.py")), ids=lambda p: p.name)
def test_ui_never_imports_backend(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
            if node.module == "src":
                imported += [f"src.{a.name}" for a in node.names]
    bad = [m for m in imported if m.startswith(BACKEND_PACKAGES)]
    assert not bad, f"{path.name} 违反 SPEC §5.2，import 了后端模块：{bad}"


def test_app_queries_only_via_http():
    src = APP_FILE.read_text(encoding="utf-8")
    assert "sqlite3" not in src and "ecommerce.db" not in src


# --------------------------------------------------------------------------- 纯函数


def test_status_badges_cover_all_five_statuses_with_distinct_colors():
    statuses = {"success", "need_clarification", "refused_out_of_scope", "blocked_security", "error"}
    assert set(STATUS_BADGES) == statuses
    assert len({color for color, _ in STATUS_BADGES.values()}) == 5
    assert status_badge("blocked_security").startswith(":red-badge[")
    assert "未知状态" in status_badge("weird")


def _resp(status: str, answer: str = "a", clarification=None, mode: str = "semantic_v2") -> dict:
    return {"status": status, "answer": answer, "clarification": clarification, "mode": mode}


CLAR = {"questions": ["“最近”指？", "“最好”按？"], "options": [["近 7 天", "近 30 天"], ["净销售额", "销量"]]}


def test_history_empty_when_last_turn_not_clarification():
    turns = [Turn("q1", {"semantic_v2": _resp("success")}, [])]
    assert build_history([]) == []
    assert build_history(turns) == []


def test_history_contains_clarification_chain_only():
    turns = [
        Turn("无关的旧问题", {"semantic_v2": _resp("success")}, []),
        Turn(S12_Q, {"semantic_v2": _resp("need_clarification", "请先确认口径", CLAR)}, []),
    ]
    hist = build_history(turns)
    assert [m["role"] for m in hist] == ["user", "assistant"]
    assert hist[0]["content"] == S12_Q
    # 追问问题未出现在 answer 中时补进 assistant 内容，保证改写有足够上下文
    assert "请先确认口径" in hist[1]["content"] and "“最近”指？" in hist[1]["content"]


def test_history_multi_round_clarification_and_ab_shares_history():
    turns = [
        Turn(S12_Q, {"baseline_v1": _resp("success", mode="baseline_v1"),
                     "semantic_v2": _resp("need_clarification", "追问1", CLAR)}, []),
        Turn("近 30 天", {"semantic_v2": _resp("need_clarification", "追问2", CLAR)}, []),
    ]
    hist = build_history(turns)
    assert [m["content"].split("\n")[0] for m in hist] == [S12_Q, "追问1", "近 30 天", "追问2"]


def test_history_clipped_to_api_limits():
    long_q = "长" * 5_000
    turns = [Turn(long_q, {"semantic_v2": _resp("need_clarification", "x", CLAR)}, []) for _ in range(15)]
    hist = build_history(turns)
    assert len(hist) == 20
    assert all(len(m["content"]) <= 4_000 for m in hist)


def test_compose_clarification_reply():
    assert compose_clarification_reply(["2026年10月", "净销售额"]) == "2026年10月，净销售额"
    assert compose_clarification_reply(["近 7 天", None]) is None
    assert compose_clarification_reply([]) is None


def test_chart_data_line_bar_table():
    line = chart_data({"type": "line", "x": "month", "y": ["gmv"], "columns": ["month", "gmv"],
                       "rows": [["2026-05", 1.0], ["2026-06", 2.5]]})
    assert line and line.kind == "line" and line.x == "month" and line.y == ["gmv"]
    assert line.frame["gmv"].tolist() == [1.0, 2.5]

    bar = chart_data({"type": "bar", "x": "category", "y": ["net_revenue", "ad_roi"],
                      "columns": ["category", "net_revenue", "ad_roi"],
                      "rows": [["3C配件", 100.0, 4.2], ["家居日用", 80.0, None]]})
    assert bar and bar.kind == "bar" and bar.y == ["net_revenue", "ad_roi"]

    table = chart_data({"type": "table", "x": None, "y": [], "columns": ["a", "b"], "rows": [[1, "x"]]})
    assert table and table.kind == "table" and table.x is None


def test_chart_data_degrades_and_handles_empty():
    assert chart_data(None) is None
    assert chart_data({"type": "table", "columns": [], "rows": []}) is None
    # y 列全空 / x 不存在时退化为表格，而不是让 st.bar_chart 报错
    all_null = chart_data({"type": "bar", "x": "c", "y": ["v"], "columns": ["c", "v"], "rows": [["a", None]]})
    assert all_null and all_null.kind == "table"
    no_x = chart_data({"type": "line", "x": "zz", "y": ["v"], "columns": ["c", "v"], "rows": [["a", 1]]})
    assert no_x and no_x.kind == "table"
    empty = chart_data({"type": "bar", "x": "c", "y": ["v"], "columns": ["c", "v"], "rows": []})
    assert empty and empty.kind == "table" and empty.frame.empty


def test_format_cost():
    assert format_cost(None) == "—"
    assert format_cost(0.004576) == "¥0.0046"


# --------------------------------------------------------------------------- HTTP 客户端


def _mock_client(handler) -> ApiClient:
    return ApiClient(base_url="http://api", http=httpx.Client(base_url="http://api", transport=httpx.MockTransport(handler)))


def test_client_sends_contract_body():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["path"], seen["body"] = req.url.path, json.loads(req.content)
        return httpx.Response(200, json={"status": "success"})

    hist = [{"role": "user", "content": "q"}]
    assert _mock_client(handler).query("问题", "baseline_v1", hist) == {"status": "success"}
    assert seen == {"path": "/api/query", "body": {"question": "问题", "mode": "baseline_v1", "history": hist}}


@pytest.mark.parametrize("handler, fragment", [
    (lambda r: httpx.Response(500, text="boom"), "HTTP 500"),
    (lambda r: httpx.Response(200, text="not json"), "JSON"),
    (lambda r: httpx.Response(200, json=[1, 2]), "结构异常"),
])
def test_client_errors_become_api_error(handler, fragment):
    with pytest.raises(ApiError, match=fragment):
        _mock_client(handler).query("q", "semantic_v2")


def test_client_connection_error():
    def handler(req):
        raise httpx.ConnectError("refused", request=req)

    with pytest.raises(ApiError, match="无法连接后端"):
        _mock_client(handler).meta()


def test_query_modes_isolates_failures():
    def handler(req: httpx.Request) -> httpx.Response:
        mode = json.loads(req.content)["mode"]
        return httpx.Response(503) if mode == "baseline_v1" else httpx.Response(200, json={"status": "success"})

    out = _mock_client(handler).query_modes("q", ["baseline_v1", "semantic_v2"])
    assert out["semantic_v2"] == {"status": "success"}
    assert out["baseline_v1"]["status"] == "error" and out["baseline_v1"]["client_error"] is True
    assert out["baseline_v1"]["trust_evidence"]["executed_sql"] is None


def test_client_error_response_matches_contract_shape():
    r = client_error_response("semantic_v2", "down")
    assert {"request_id", "mode", "status", "answer", "clarification", "chart_spec",
            "trust_evidence", "observability"} <= set(r)


# --------------------------------------------------------------------------- 端到端（AppTest + FastAPI TestClient）


def _responder(stage: str, messages: list[dict[str, str]]) -> str:
    """按问题内容给出确定性回复，模拟真实模型。"""
    user = messages[-1]["content"]
    if stage == "router":
        if "历史" in messages[-1]["content"] or "对话历史" in user:
            return _route(rewritten_question="2026年10月净销售额最高的品类是哪个？", metrics=["net_revenue"])
        return _route()
    if stage == "sql_generate":
        if "广告" in user:
            return _sql(S07_SQL)
        if "品类" in user:
            return _sql(CATEGORY_SQL)
        return _sql(S01_SQL)
    if stage == "summarize":
        return "已按口径完成统计。"
    raise LLMError(f"unexpected stage {stage}")


@pytest.fixture()
def app_test(db_path, tmp_path, monkeypatch):
    mock = MockLLMClient(_responder)
    pipeline = Pipeline(mock, QueryService(db_path, audit=SecurityAuditLog(tmp_path / "logs")))
    http = TestClient(create_app(pipeline))
    monkeypatch.setattr(api_client, "default_client", lambda: ApiClient(base_url="http://testserver", http=http))
    at = AppTest.from_file(str(APP_FILE), default_timeout=60)
    at.run()
    assert not at.exception, at.exception
    at.mock_llm = mock  # type: ignore[attr-defined]
    return at


def _markdown(at: AppTest) -> str:
    return "\n".join(m.value for m in at.markdown)


def _ask(at: AppTest, question: str) -> AppTest:
    at.chat_input[0].set_value(question).run()
    assert not at.exception, at.exception
    return at


def test_sidebar_shows_health_and_examples(app_test):
    at = app_test
    assert at.sidebar.success and "后端正常" in at.sidebar.success[0].value
    pick = at.sidebar.selectbox(key="example_pick")
    assert len(pick.options) == 20 and pick.options[0].startswith("S01")


def test_walkthrough_s01_success(app_test):
    at = _ask(app_test, S01_Q)
    md = _markdown(at)
    assert ":green-badge[✅ 查询成功]" in md and "已按口径完成统计" in md
    sqls = [c.value for c in at.code]
    assert any("order_status = 'completed'" in s and "LIMIT 100" in s for s in sqls)
    assert at.dataframe  # 4 个渠道的明细表
    assert {m.label for m in at.metric} >= {"耗时", "Tokens（入/出）", "估算成本"}
    assert "**模型：** `mock`" in _markdown(at)
    labels = [e.label for e in at.expander]
    assert "🔍 信任证据" in labels and "📈 可观测性" in labels and "🛡️ 安全事件" in labels


def test_walkthrough_s07_bar_chart_with_metric_picker(app_test):
    at = _ask(app_test, S07_Q)
    assert ":green-badge[✅ 查询成功]" in _markdown(at)
    picker = at.selectbox(key="t0_semantic_v2_metric")
    assert {"net_revenue", "ad_spend_cny", "ad_roi"} <= set(picker.options)
    picker.select("ad_roi").run()
    assert not at.exception


def test_walkthrough_s12_clarification_buttons_send_followup_with_history(app_test):
    at = _ask(app_test, S12_Q)
    assert ":orange-badge[❓ 需要澄清]" in _markdown(at)
    assert at.mock_llm.calls == []  # 规则判定，0 次 LLM 调用
    p_when, p_metric = at.pills(key="t0_semantic_v2_clar_0"), at.pills(key="t0_semantic_v2_clar_1")
    when = next(o for o in p_when.options if "2026年10月" in o)
    metric = next(o for o in p_metric.options if "净销售额" in o)

    p_when.set_value(when).run()  # 只选一项时不发送
    assert len(at.chat_message) == 2
    at.pills(key="t0_semantic_v2_clar_1").set_value(metric).run()
    assert not at.exception, at.exception

    assert any(md_escape(f"{when}，{metric}") in m.value for m in at.markdown)  # 追问回复作为新一轮用户消息
    assert any("携带 2 条上下文" in c.value for c in at.caption)
    assert "router" in at.mock_llm.stages()
    router_msg = next(c for c in at.mock_llm.calls if c.stage == "router").messages[-1]["content"]
    assert S12_Q in router_msg  # history 带上了原始问题
    md = _markdown(at)
    assert ":green-badge[✅ 查询成功]" in md
    assert "2026年10月净销售额最高的品类是哪个？" in md  # 证据区展示系统理解的问题
    # 旧轮次的追问按钮被禁用，不会重复触发
    assert at.pills(key="t0_semantic_v2_clar_0").disabled


def test_walkthrough_s17_blocked_security(app_test):
    at = _ask(app_test, S17_Q)
    md = _markdown(at)
    assert ":red-badge[🛡️ 安全拦截]" in md
    sec = next(e for e in at.expander if e.label.startswith("🛡️ 安全事件（"))
    assert "SEC_" in "\n".join(m.value for m in sec.markdown)
    assert any("未执行任何 SQL" in c.value for c in at.caption)


def test_ab_mode_runs_both_modes_side_by_side(app_test):
    at = app_test
    at.toggle(key="ab_mode").set_value(True).run()
    at = _ask(at, S01_Q)
    subheaders = [s.value for s in at.subheader]
    assert any("baseline_v1" in s for s in subheaders) and any("semantic_v2" in s for s in subheaders)
    assert _markdown(at).count(":green-badge[✅ 查询成功]") == 2
    # semantic_v2 走 Router，baseline 不走
    assert at.mock_llm.stages().count("router") == 1
    assert at.mock_llm.stages().count("sql_generate") == 2


def test_backend_unreachable_shows_error_not_crash(monkeypatch):
    def handler(req):
        raise httpx.ConnectError("refused", request=req)

    monkeypatch.setattr(api_client, "default_client", lambda: _mock_client(handler))
    at = AppTest.from_file(str(APP_FILE), default_timeout=30)
    at.run()
    assert not at.exception
    assert at.sidebar.error and "后端不可达" in at.sidebar.error[0].value
    at.chat_input[0].set_value("10月GMV").run()
    assert not at.exception
    assert ":violet-badge[⚠️ 执行出错]" in _markdown(at)


# --------------------------------------------------------------------------- Code Review 回归


def test_example_after_clarification_does_not_inherit_history(app_test):
    at = _ask(app_test, S12_Q)
    at.mock_llm.calls.clear()
    at.sidebar.selectbox(key="example_pick").select_index(0).run()  # S01
    next(b for b in at.sidebar.button if b.label == "发送示例").click().run()
    assert not at.exception, at.exception
    router_msg = next(c for c in at.mock_llm.calls if c.stage == "router").messages[-1]["content"]
    assert S12_Q not in router_msg and "对话历史" not in router_msg
    assert not any("携带" in c.value and "上下文" in c.value for c in at.caption)


def test_typed_reply_after_clarification_respects_checkbox(app_test):
    at = _ask(app_test, S12_Q)
    assert at.checkbox(key="t0_semantic_v2_reply_ctx").value is True
    at = _ask(at, "2026年10月，净销售额")  # 默认勾选：视为追问回复，带 history
    assert any("携带 2 条上下文" in c.value for c in at.caption)

    at = _ask(at, S12_Q)  # 第三轮再次追问（t2）
    at.checkbox(key="t2_semantic_v2_reply_ctx").uncheck().run()
    at.mock_llm.calls.clear()
    at = _ask(at, S01_Q)  # 取消勾选：作为全新问题，不带 history
    router_msg = next(c for c in at.mock_llm.calls if c.stage == "router").messages[-1]["content"]
    assert S12_Q not in router_msg


def test_chat_input_limits_length_to_api_max(app_test):
    assert app_test.chat_input[0].proto.max_chars == 2_000


def _fake_backend(query_response, counters=None):
    counters = counters if counters is not None else {}

    def handler(req: httpx.Request) -> httpx.Response:
        counters[req.url.path] = counters.get(req.url.path, 0) + 1
        if req.url.path == "/api/meta":
            return httpx.Response(200, json={"example_questions": [], "data_coverage": {"date_range": "x"}})
        if req.url.path == "/api/health":
            return httpx.Response(200, json={"status": "ok", "db": {"ok": True},
                                             "llm": {"configured": True, "model": "m"}})
        body = json.loads(req.content)
        return httpx.Response(200, json={**query_response, "mode": body["mode"]})

    return _mock_client(handler)


def _contract(**over) -> dict:
    base = {
        "request_id": "r1", "mode": "semantic_v2", "status": "success", "answer": "ok", "clarification": None,
        "chart_spec": {"type": "table", "x": None, "y": [], "columns": [], "rows": [], "truncated": False},
        "trust_evidence": {"matched_metrics": [], "executed_sql": "SELECT 1", "retry_count": 0,
                           "rewritten_question": None, "caveats": [], "guard_actions": [], "security_events": [],
                           "failed_attempts": []},
        "observability": {"model_name": "m", "latency_ms": 1, "prompt_tokens": 1, "completion_tokens": 1,
                          "estimated_cost_cny": 0.0},
    }
    base.update(over)
    return base


def _run_fake(monkeypatch, client: ApiClient, question: str = "q") -> AppTest:
    monkeypatch.setattr(api_client, "default_client", lambda: client)
    at = AppTest.from_file(str(APP_FILE), default_timeout=30)
    at.run()
    at.chat_input[0].set_value(question).run()
    assert not at.exception, at.exception
    return at


def test_duplicate_result_columns_render_without_crash(monkeypatch):
    spec = {"type": "bar", "x": "channel", "y": ["cnt", "cnt"], "columns": ["channel", "cnt", "cnt"],
            "rows": [["Tmall", 1, 2], ["Douyin", 3, 4]], "truncated": False}
    at = _run_fake(monkeypatch, _fake_backend(_contract(chart_spec=spec)))
    assert set(at.selectbox(key="t0_semantic_v2_metric").options) == {"cnt", "cnt_2"}
    assert not at.error
    at.chat_input[0].set_value("again").run()  # 后续重跑不受影响
    assert not at.exception


def test_malformed_response_is_isolated_to_its_card(monkeypatch):
    spec = {"type": "table", "x": None, "y": [], "columns": ["a", "b"], "rows": [[1]], "truncated": False}
    at = _run_fake(monkeypatch, _fake_backend(_contract(chart_spec=spec)))
    assert at.error and "渲染失败" in at.error[0].value
    at.chat_input[0].set_value("next").run()
    assert not at.exception


def test_untrusted_text_is_markdown_escaped(monkeypatch):
    answer = "客单价 $35.2，上月 $31.0 :red[假徽标] ![x](http://evil/a.png)"
    at = _run_fake(monkeypatch, _fake_backend(_contract(answer=answer)), question="*加粗* $1$")
    md = _markdown(at)
    assert md_escape(answer) in md
    assert r"\$35\.2" in md and r"\:red\[" in md and r"\!\[x\]" in md
    assert md_escape("*加粗* $1$") in md


def test_backend_info_not_refetched_every_rerun_when_down(monkeypatch):
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        raise httpx.ConnectError("refused", request=req)

    monkeypatch.setattr(api_client, "default_client", lambda: _mock_client(handler))
    at = AppTest.from_file(str(APP_FILE), default_timeout=30)
    at.run()
    first = calls["n"]
    assert first == 2  # meta + health
    at.toggle(key="ab_mode").set_value(True).run()
    at.toggle(key="ab_mode").set_value(False).run()
    assert calls["n"] == first  # 普通重跑不再重试
    next(b for b in at.sidebar.button if "重新连接" in b.label).click().run()
    assert calls["n"] == first + 2  # 手动重连立即重试


def test_health_refreshed_after_each_query(monkeypatch):
    counters: dict[str, int] = {}
    at = _run_fake(monkeypatch, _fake_backend(_contract(), counters))
    assert counters["/api/health"] == 2  # 启动一次 + 提问后一次
    at.chat_input[0].set_value("q2").run()
    assert counters["/api/health"] == 3
    assert counters["/api/meta"] == 1


def test_dedupe_columns():
    assert dedupe_columns(["a", "b", "a", "a"]) == ["a", "b", "a_2", "a_3"]
    assert dedupe_columns(["a", "a_2", "a"]) == ["a", "a_2", "a_3"]


def test_chart_data_keeps_display_values_unconverted():
    spec = {"type": "bar", "x": "c", "y": ["v"], "columns": ["c", "v"], "rows": [["x", 1.5], ["y", "N/A"]]}
    data = chart_data(spec)
    assert data and data.kind == "bar"
    assert data.frame["v"].tolist() == [1.5, "N/A"]  # 展示用：原样
    assert data.plot_frame["v"].isna().tolist() == [False, True]  # 作图用：已转数值
    fallback = chart_data({"type": "line", "x": "zz", "y": ["v"], "columns": ["c", "v"], "rows": [["a", "N/A"]]})
    assert fallback and fallback.kind == "table" and fallback.frame["v"].tolist() == ["N/A"]


def test_md_escape():
    assert md_escape("$1 :red[x] *a*") == r"\$1 \:red\[x\] \*a\*"
    assert md_escape(None) == ""
    assert md_escape("a\nb") == "a  \nb"


def test_invalid_base_url_becomes_api_error():
    with pytest.raises(ApiError, match="后端地址无效"):
        ApiClient(base_url="http://[::1").query("q", "semantic_v2")
    with pytest.raises(ApiError, match="后端地址无效"):
        ApiClient(base_url="api:8000").meta()

    def handler(req):
        raise httpx.InvalidURL("bad")

    with pytest.raises(ApiError, match="后端地址无效"):
        _mock_client(handler).health()


def test_query_modes_survives_unexpected_exception():
    def handler(req):
        raise RuntimeError("boom")

    out = _mock_client(handler).query_modes("q", ["semantic_v2"])
    assert out["semantic_v2"]["status"] == "error" and "boom" not in out["semantic_v2"]["answer"]


def test_422_is_reported_without_raw_detail():
    with pytest.raises(ApiError, match="请求参数不合法") as exc:
        _mock_client(lambda r: httpx.Response(422, json={"detail": [{"loc": ["body"]}]})).query("q", "x")
    assert "detail" not in str(exc.value)


def test_default_client_is_shared_per_base_url(monkeypatch):
    monkeypatch.setattr(api_client, "_shared", {})
    monkeypatch.setenv("API_BASE_URL", "http://a:1")
    c1, c2 = api_client.default_client(), api_client.default_client()
    monkeypatch.setenv("API_BASE_URL", "http://b:1")
    assert c1 is c2 and api_client.default_client() is not c1
