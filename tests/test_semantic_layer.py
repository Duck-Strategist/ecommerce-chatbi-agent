"""M4 验收：语义层 15 个指标可加载、依赖可解析、引用与 PII 定义校验、上下文按需裁剪。"""

from __future__ import annotations

import copy

import pytest
import yaml
from pydantic import ValidationError

from src.semantic.context import build_semantic_context
from src.semantic.loader import DEFAULT_PATH, SemanticLayer, load_semantic_layer

EXPECTED_METRICS = {
    "gmv", "approved_refund", "net_revenue", "gross_margin_rate", "contribution_profit", "ad_roi",
    "refund_rate", "active_customers", "sales_volume", "gross_profit", "customer_aov", "order_count",
    "order_aov", "shipping_fee", "platform_fee",
}


@pytest.fixture(scope="module")
def layer() -> SemanticLayer:
    return load_semantic_layer()


@pytest.fixture()
def raw() -> dict:
    return yaml.safe_load(DEFAULT_PATH.read_text(encoding="utf-8"))


def _before(order: list[str], a: str, b: str) -> bool:
    return order.index(a) < order.index(b)


# --------------------------------------------------------------------------- 加载

def test_all_15_metrics_load(layer):
    assert set(layer.metrics) == EXPECTED_METRICS
    assert all(m.key == k for k, m in layer.metrics.items())
    assert layer.aux_terms == {"cogs": "SUM(oi.qty * oi.unit_cost_cny) WHERE o.order_status = 'completed'"}
    assert layer.sql_guardrails and layer.interaction_rules.disambiguation_triggers


def test_measure_columns_map_fee_columns_to_metrics(layer):
    assert layer.measure_columns == {
        "refund_amount_cny": "approved_refund",
        "qty": "sales_volume",
        "shipping_fee_cny": "shipping_fee",
        "platform_fee_cny": "platform_fee",
    }


# --------------------------------------------------------------------------- 依赖解析

@pytest.mark.parametrize("key, deps", [
    ("gmv", []),
    ("net_revenue", ["gmv", "approved_refund"]),
    ("ad_roi", ["net_revenue"]),
    ("refund_rate", ["approved_refund", "gmv"]),
    ("gross_margin_rate", ["net_revenue", "cogs"]),
    ("gross_profit", ["net_revenue", "cogs"]),
    ("customer_aov", ["net_revenue", "active_customers"]),
    ("order_aov", ["net_revenue", "order_count"]),
    ("contribution_profit", ["net_revenue", "cogs", "platform_fee", "shipping_fee"]),
])
def test_direct_dependencies(layer, key, deps):
    assert layer.direct_dependencies(key) == deps


def test_resolve_puts_dependencies_first_and_excludes_unrelated(layer):
    order = layer.resolve(["ad_roi"])
    assert set(order) == {"gmv", "approved_refund", "net_revenue", "ad_roi"}
    assert _before(order, "gmv", "net_revenue") and _before(order, "net_revenue", "ad_roi")


def test_resolve_contribution_profit_pulls_fee_metrics(layer):
    order = layer.resolve(["contribution_profit"])
    assert {"cogs", "platform_fee", "shipping_fee", "net_revenue", "gmv", "approved_refund"} <= set(order)
    assert order[-1] == "contribution_profit"


def test_resolve_unknown_metric_raises(layer):
    with pytest.raises(KeyError):
        layer.resolve(["pet_supplies_return_rate"])


# --------------------------------------------------------------------------- 校验：YAML 漂移即拒绝启动

def test_unknown_column_is_rejected(raw):
    raw["metrics"]["gmv"]["formula"] = "SUM(oi.qty * oi.price - oi.discount_cny)"
    with pytest.raises(ValidationError, match="oi.price"):
        SemanticLayer.model_validate(raw)


def test_unknown_alias_is_rejected(raw):
    raw["metrics"]["sales_volume"]["formula"] = "SUM(x.qty)"
    with pytest.raises(ValidationError, match="别名"):
        SemanticLayer.model_validate(raw)


def test_unknown_bare_identifier_is_rejected(raw):
    raw["metrics"]["ad_roi"]["formula"] = "net_revenue / NULLIF(marketing_cost, 0)"
    with pytest.raises(ValidationError, match="marketing_cost"):
        SemanticLayer.model_validate(raw)


def test_filter_references_are_validated(raw):
    raw["metrics"]["order_count"]["filter"] = "o.status = 'completed'"
    with pytest.raises(ValidationError, match="o.status"):
        SemanticLayer.model_validate(raw)


def test_string_literals_are_not_treated_as_identifiers(raw):
    raw["metrics"]["order_count"]["filter"] = "o.order_status = 'some_unknown_word'"
    SemanticLayer.model_validate(raw)


def test_cycle_is_rejected(raw):
    raw["metrics"]["gmv"]["formula"] = "net_revenue + 0"
    with pytest.raises(ValidationError, match="循环依赖"):
        SemanticLayer.model_validate(raw)


def test_typo_field_is_rejected(raw):
    raw["metrics"]["gmv"]["fitler"] = "o.order_status = 'completed'"
    with pytest.raises(ValidationError):
        SemanticLayer.model_validate(raw)


def test_pii_definition_must_match_schema(raw):
    raw["security_redlines"]["blocked_columns"] = ["orders.customer_id"]
    with pytest.raises(ValidationError, match="PII"):
        SemanticLayer.model_validate(raw)


def test_model_is_immutable(layer):
    with pytest.raises(ValidationError):
        layer.metrics["gmv"].formula = "1"  # type: ignore[misc]


def test_cached_singleton_containers_are_immutable():
    from src.semantic.loader import get_semantic_layer

    layer = get_semantic_layer()
    with pytest.raises(TypeError):
        layer.metrics["evil"] = layer.metrics["gmv"]  # type: ignore[index]
    with pytest.raises(TypeError):
        del layer.metrics["gmv"]  # type: ignore[attr-defined]
    with pytest.raises(AttributeError):
        layer.sql_guardrails.append("x")  # type: ignore[attr-defined]
    with pytest.raises(AttributeError):
        layer.interaction_rules.disambiguation_triggers.append("x")  # type: ignore[attr-defined]
    assert "gmv" in get_semantic_layer().metrics and len(get_semantic_layer().metrics) == 15


def test_model_still_serializes(layer):
    dumped = layer.model_dump()
    assert set(dumped["metrics"]) == EXPECTED_METRICS
    assert dumped["metrics"]["gmv"]["formula"] == layer.metrics["gmv"].formula


@pytest.mark.parametrize("field, value", [
    ("formula", "COUNT(DISTINCT o.customer_phone)"),
    ("formula", "COUNT(DISTINCT customer_phone)"),
    ("filter", "o.customer_phone IS NOT NULL"),
])
def test_pii_column_in_formula_or_filter_is_rejected(raw, field, value):
    raw["metrics"]["active_customers"][field] = value
    with pytest.raises(ValidationError, match="PII"):
        SemanticLayer.model_validate(raw)


def test_ambiguous_measure_column_is_rejected(raw):
    raw["metrics"]["all_shipping_fee"] = {"name": "全部运费", "formula": "SUM(o.shipping_fee_cny)"}
    with pytest.raises(ValidationError, match="歧义"):
        SemanticLayer.model_validate(raw)


# --------------------------------------------------------------------------- 上下文裁剪

def test_context_contains_only_matched_and_dependencies(layer):
    ctx = build_semantic_context(["ad_roi"], layer)
    assert ctx.matched_metrics == ["ad_roi"]
    assert set(ctx.resolved_metrics) == {"gmv", "approved_refund", "net_revenue", "ad_roi"}
    assert "### ad_roi" in ctx.text and "### net_revenue — 净销售额（被依赖）" in ctx.text
    assert "### refund_rate" not in ctx.text and "### contribution_profit" not in ctx.text
    for rule in layer.sql_guardrails:
        assert rule in ctx.text
    assert "o = orders" in ctx.text


def test_context_surfaces_caveats(layer):
    ctx = build_semantic_context(["contribution_profit"], layer)
    assert "### cogs（辅助术语）" in ctx.text
    assert "### platform_fee — 平台佣金总额（被依赖）" in ctx.text
    assert any("严禁在 JOIN order_items 后直接 SUM" in c for c in ctx.caveats)
    assert any("o.order_date" in c for c in ctx.caveats)  # 有效退款额的默认时间口径


def test_context_dedupes_matched_keys(layer):
    ctx = build_semantic_context(["gmv", "gmv", "refund_rate"], layer)
    assert ctx.matched_metrics == ["gmv", "refund_rate"]


def test_context_is_much_smaller_than_full_layer(layer):
    small = build_semantic_context(["gmv"], layer).text
    full = build_semantic_context(list(layer.metrics), layer).text
    assert len(small) < len(full) / 3


def test_loader_does_not_mutate_input(raw):
    snapshot = copy.deepcopy(raw)
    SemanticLayer.model_validate(raw)
    assert raw == snapshot
