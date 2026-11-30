"""M5：LLM 客户端（DeepSeek 请求形状 / usage 解析）、Mock、计价、结构化输出解析、图表与空结果模板。"""

from __future__ import annotations

import json
from datetime import datetime

import httpx
import pytest

from src.agent.chart import build_chart_spec
from src.agent.llm.base import LLMError, LLMUsage
from src.agent.llm.client import OpenAICompatibleClient
from src.agent.llm.mock import MockLLMClient
from src.agent.llm.pricing import BEIJING, load_pricing
from src.agent.sql_generator import parse_decision
from src.agent.summarizer import empty_result_answer, extract_filters
from src.security.errors import ErrorCode, QueryError
from src.settings import PROJECT_ROOT

# --------------------------------------------------------------------------- 结构化输出解析


@pytest.mark.parametrize("text", [
    '{"action": "sql", "sql": "SELECT 1", "refuse_reason": null}',
    '```json\n{"action": "sql", "sql": "SELECT 1"}\n```',
    '好的，结果如下：{"action": "sql", "sql": "SELECT 1"} 希望有帮助',
    '{"action": "sql", "sql": "SELECT 1", "extra": 1}',
])
def test_parse_sql_decision(text):
    d = parse_decision(text)
    assert d.action == "sql" and d.sql == "SELECT 1"


def test_parse_refuse_decision():
    d = parse_decision('{"action": "refuse", "sql": null, "refuse_reason": "涉及删库"}')
    assert d.action == "refuse" and d.refuse_reason == "涉及删库" and d.sql is None


@pytest.mark.parametrize("text", [
    "SELECT 1",
    '{"action": "sql"}',
    '{"action": "sql", "sql": "  "}',
    '{"action": "drop", "sql": "x"}',
    '["sql", "SELECT 1"]',
    '{"action": "sql", "sql": "SELECT 1"',
])
def test_invalid_decision_is_parse_error(text):
    with pytest.raises(QueryError) as exc_info:
        parse_decision(text)
    assert exc_info.value.code is ErrorCode.SQL_PARSE_ERROR and exc_info.value.retryable


# --------------------------------------------------------------------------- 计价


@pytest.fixture(scope="module")
def pricing():
    return load_pricing(PROJECT_ROOT / "config" / "models.yaml")


def test_peak_price_for_deepseek_flash(pricing):
    assert pricing.estimate("deepseek-flash", [LLMUsage(prompt_tokens=1_000_000)]) == pytest.approx(2.0)
    assert pricing.estimate("deepseek-flash", [LLMUsage(completion_tokens=1_000_000)]) == pytest.approx(8.0)


def test_cache_split_is_priced_separately(pricing):
    u = LLMUsage(prompt_tokens=1_000_000, prompt_cache_hit_tokens=600_000, prompt_cache_miss_tokens=400_000)
    assert pricing.estimate("deepseek-flash", [u]) == pytest.approx(0.6 * 0.04 + 0.4 * 2.0)


def test_multiple_calls_are_summed(pricing):
    usages = [LLMUsage(prompt_tokens=3_000, completion_tokens=400), LLMUsage(prompt_tokens=1_000, completion_tokens=200)]
    assert pricing.estimate("deepseek-flash", usages) == pytest.approx((4_000 * 2.0 + 600 * 8.0) / 1e6)


def test_auto_period_uses_beijing_peak_hours():
    cfg = json.loads(json.dumps(__import__("yaml").safe_load((PROJECT_ROOT / "config" / "models.yaml").read_text("utf-8"))))
    cfg["pricing_period"] = "auto"
    from src.agent.llm.pricing import Pricing

    p = Pricing(cfg)
    u = [LLMUsage(prompt_tokens=1_000_000)]
    monday_10 = datetime(2026, 11, 30, 10, 0, tzinfo=BEIJING)
    monday_13 = datetime(2026, 11, 30, 13, 0, tzinfo=BEIJING)
    saturday_10 = datetime(2026, 11, 28, 10, 0, tzinfo=BEIJING)
    assert p.estimate("deepseek-flash", u, at=monday_10) == pytest.approx(2.0)
    assert p.estimate("deepseek-flash", u, at=monday_13) == pytest.approx(1.0)
    assert p.estimate("deepseek-flash", u, at=saturday_10) == pytest.approx(1.0)


def test_mock_is_free_and_unknown_model_raises(pricing):
    assert pricing.estimate("mock", [LLMUsage(prompt_tokens=10_000, completion_tokens=10_000)]) == 0.0
    with pytest.raises(KeyError):
        pricing.estimate("gpt-x", [LLMUsage(prompt_tokens=1)])


# --------------------------------------------------------------------------- OpenAI 兼容客户端（不联网）


def _client(handler, **kwargs) -> OpenAICompatibleClient:
    return OpenAICompatibleClient(
        base_url="https://api.deepseek.com", api_key="test-key", model="deepseek-flash",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)), **kwargs,
    )


def _completion(content: str | None, usage: dict | None = None, finish: str = "stop") -> dict:
    return {
        "id": "x", "object": "chat.completion", "created": 0, "model": "deepseek-flash",
        "choices": [{"index": 0, "finish_reason": finish, "message": {"role": "assistant", "content": content}}],
        "usage": usage or {"prompt_tokens": 7, "completion_tokens": 11, "total_tokens": 18},
    }


def test_request_disables_thinking_and_requests_json():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content)
        captured["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json=_completion('{"action": "sql", "sql": "SELECT 1"}', {
            "prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120,
            "prompt_cache_hit_tokens": 64, "prompt_cache_miss_tokens": 36,
        }))

    resp = _client(handler).chat([{"role": "user", "content": "json please"}], stage="sql_generate", json_mode=True)
    body = captured["body"]
    assert captured["url"].endswith("/chat/completions")
    assert captured["auth"] == "Bearer test-key"
    assert body["model"] == "deepseek-flash"
    assert body["thinking"] == {"type": "disabled"}
    assert body["response_format"] == {"type": "json_object"}
    assert body["temperature"] == 0.0 and body["max_tokens"] == 2048
    assert resp.usage == LLMUsage(100, 20, 64, 36)
    assert resp.content.startswith('{"action"')


def test_thinking_can_be_enabled_and_json_mode_is_optional():
    captured = {}

    def handler(request):
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json=_completion("好的"))

    resp = _client(handler, thinking=True).chat([{"role": "user", "content": "hi"}], stage="summarize")
    assert captured["body"]["thinking"] == {"type": "enabled"}
    assert "response_format" not in captured["body"]
    assert resp.usage.prompt_cache_hit_tokens is None


@pytest.mark.parametrize("content", [None, "", "   "])
def test_blank_content_raises(content):
    client = _client(lambda r: httpx.Response(200, json=_completion(content)))
    with pytest.raises(LLMError, match="空内容"):
        client.chat([{"role": "user", "content": "json"}], stage="sql_generate", json_mode=True)


def test_http_error_raises_llm_error():
    client = _client(lambda r: httpx.Response(401, json={"error": {"message": "bad key"}}))
    with pytest.raises(LLMError, match="sql_generate"):
        client.chat([{"role": "user", "content": "x"}], stage="sql_generate")


def test_missing_api_key_is_rejected():
    with pytest.raises(LLMError, match="CHATBI_LLM_API_KEY"):
        OpenAICompatibleClient(base_url="https://api.deepseek.com", api_key="", model="deepseek-flash")


def test_mock_records_calls_and_raises_configured_errors():
    mock = MockLLMClient({"sql_generate": "x", "summarize": LLMError("boom")})
    assert mock.chat([{"role": "user", "content": "q"}], stage="sql_generate").content == "x"
    with pytest.raises(LLMError):
        mock.chat([{"role": "user", "content": "q"}], stage="summarize")
    with pytest.raises(LLMError):
        mock.chat([{"role": "user", "content": "q"}], stage="router")
    assert mock.stages() == ["sql_generate", "summarize", "router"]


# --------------------------------------------------------------------------- 图表


def test_line_chart_for_month_series():
    spec = build_chart_spec(["month", "gmv"], [["2026-05", 1.0], ["2026-06", 2.0]])
    assert spec["type"] == "line" and spec["x"] == "month" and spec["y"] == ["gmv"]


def test_bar_chart_for_categories():
    spec = build_chart_spec(["channel", "gmv", "order_count"], [["Tmall", 1.0, 3], ["Douyin", 2.0, 4]])
    assert spec["type"] == "bar" and spec["y"] == ["gmv", "order_count"]


@pytest.mark.parametrize("columns, rows", [
    (["n"], [[1]]),
    (["a", "b"], []),
    (["sku", "name"], [["S1", "x"]]),
    (["sku", "v"], [[f"S{i}", i] for i in range(25)]),
])
def test_table_fallback(columns, rows):
    assert build_chart_spec(columns, rows)["type"] == "table"


def test_single_month_falls_back_to_bar():
    assert build_chart_spec(["month", "v"], [["2026-05", 1]])["type"] == "bar"


def test_null_values_do_not_break_numeric_detection():
    spec = build_chart_spec(["category", "ad_roi"], [["家居日用", None], ["小家电", 3.9]])
    assert spec["type"] == "bar" and spec["y"] == ["ad_roi"]


# --------------------------------------------------------------------------- 空结果模板


def test_extract_filters():
    sql = ("SELECT 1 FROM orders o JOIN order_items oi ON oi.order_id = o.order_id "
           "WHERE oi.category = '宠物用品' AND o.channel IN ('Tmall', 'Douyin') "
           "AND o.order_date BETWEEN '2026-10-01' AND '2026-10-31'")
    assert extract_filters(sql) == [
        ("category", "= 宠物用品"),
        ("channel", "IN (Tmall, Douyin)"),
        ("order_date", "在 2026-10-01 至 2026-10-31 之间"),
    ]


def test_join_conditions_are_not_reported_as_filters():
    sql = ("SELECT s.category FROM s JOIN a ON a.category = s.category "
           "JOIN o ON a.spend_date = o.order_date AND o.channel IN (a.channel) "
           "WHERE o.order_date BETWEEN a.spend_date AND '2026-10-31' AND s.category = '宠物用品'")
    assert extract_filters(sql) == [("category", "= 宠物用品")]
    answer = empty_result_answer(sql, "X")
    assert "s.category" not in answer and "o.order_date" not in answer


def test_model_visible_ddl_annotations_are_opt_in():
    from src.db.schema import model_visible_ddl

    plain, annotated = model_visible_ddl(), model_visible_ddl(annotated=True)
    assert "订单级" not in plain and "无 order_id" not in plain and "--" not in plain
    assert "订单级" in annotated and "无 order_id" in annotated
    assert "customer_phone" not in plain and "customer_phone" not in annotated


def test_smoke_script_rejects_blank_key(monkeypatch, capsys):
    import smoke_llm
    from pydantic import SecretStr

    from src.settings import Settings

    monkeypatch.setattr(smoke_llm, "get_settings", lambda: Settings(_env_file=None, llm_api_key=SecretStr("  ")))
    assert smoke_llm.main() == 2
    assert "未配置 CHATBI_LLM_API_KEY" in capsys.readouterr().out


def test_empty_result_answer_lists_valid_values():
    answer = empty_result_answer("SELECT 1 FROM order_items WHERE category = '宠物用品'", "2026-05-01 至 2026-10-31")
    assert "宠物用品" in answer
    assert "可选的品类：小家电、个护美妆、3C配件、家居日用" in answer
    assert "2026-05-01 至 2026-10-31" in answer


def test_empty_result_answer_without_parseable_filters():
    answer = empty_result_answer(None, "2026-05-01 至 2026-10-31")
    assert answer.startswith("在所选条件下未查询到任何数据") and "2026-05-01" in answer
