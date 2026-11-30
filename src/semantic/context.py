"""按命中指标裁剪语义层片段，注入给 semantic_v2 的 SQL 生成节点（SPEC §3.2）。

只拼接命中指标及其传递依赖的 name / formula / filter / note，加上全部 sql_guardrails，
控制 prompt 长度；baseline_v1 不调用本模块。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from src.semantic.loader import TABLE_ALIASES, SemanticLayer, get_semantic_layer


@dataclass(frozen=True)
class SemanticContext:
    text: str
    matched_metrics: list[str]          # 命中的指标（原样写入 trust_evidence.matched_metrics）
    resolved_metrics: list[str]         # 命中 + 依赖，依赖在前
    caveats: list[str] = field(default_factory=list)  # 需在回答中向业务方披露的口径说明


def build_semantic_context(
    metric_keys: list[str], layer: SemanticLayer | None = None
) -> SemanticContext:
    layer = layer or get_semantic_layer()
    matched = list(dict.fromkeys(metric_keys))
    resolved = layer.resolve(matched)
    aux = layer.aux_terms

    lines = [
        f"# 语义层口径（{layer.domain}，v{layer.version}）",
        f"数据范围：{layer.data_coverage.date_range}；币种：{layer.data_coverage.base_currency}",
        "表别名约定：" + "、".join(f"{a} = {t}" for a, t in TABLE_ALIASES.items()),
        "",
        "## 指标定义（依赖在前）",
    ]
    caveats: list[str] = []
    for key in resolved:
        if key in aux:
            lines.append(f"### {key}（辅助术语）")
            lines.append(f"- 定义：{aux[key]}")
            continue
        m = layer.metrics[key]
        tag = "" if key in matched else "（被依赖）"
        lines.append(f"### {key} — {m.name}{tag}")
        lines.append(f"- 公式：{m.formula}")
        if m.filter:
            lines.append(f"- 过滤：{m.filter}")
        if m.cogs_definition:
            lines.append(f"- 成本定义：{m.cogs_definition}")
        if m.default_time_basis:
            lines.append(f"- 时间口径：{m.default_time_basis}")
            caveats.append(f"{m.name}：{m.default_time_basis}")
        if m.note:
            lines.append(f"- 说明：{m.note}")
            if key in matched:
                caveats.append(f"{m.name}：{m.note}")

    lines += ["", "## SQL 护栏（必须遵守）"]
    lines += [f"- {rule}" for rule in layer.sql_guardrails]
    return SemanticContext(
        text="\n".join(lines),
        matched_metrics=matched,
        resolved_metrics=resolved,
        caveats=caveats,
    )
