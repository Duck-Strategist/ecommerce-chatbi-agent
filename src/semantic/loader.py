"""语义层加载与校验（SPEC §3.2）：`config/semantic_layer.yaml` 是口径唯一事实来源。

启动时做三类校验，任何一项不通过都直接拒绝启动，防止 YAML 与库表悄悄漂移：
  1. 结构：Pydantic 严格模型（未知字段即报错）；
  2. 引用：公式 / 过滤条件里出现的 `别名.列` 必须是 4 张表的真实列，裸标识符必须是
     指标 key、辅助术语（如 cogs）、物理列名或 SQL 关键字；
  3. 依赖：指标之间的引用不得成环；`security_redlines.blocked_columns` 必须与
     `src/db/schema.py` 的 PII 定义一致。
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Mapping
from functools import lru_cache
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from types import MappingProxyType

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator

from src.db.schema import PII_COLUMNS, TABLE_DDLS

# 语义层公式中约定的表别名（与 YAML 公式保持一致）
TABLE_ALIASES: dict[str, str] = {"o": "orders", "oi": "order_items", "r": "refunds", "a": "ad_spend"}

_SQL_WORDS = frozenset({
    "SUM", "COUNT", "DISTINCT", "COALESCE", "NULLIF", "WHERE", "AND", "OR", "NOT", "IN",
    "CAST", "AS", "REAL", "CASE", "WHEN", "THEN", "ELSE", "END", "IS", "NULL", "AVG", "MIN", "MAX",
})
_STRING_LITERAL = re.compile(r"'(?:[^']|'')*'")
_QUALIFIED = re.compile(r"\b([A-Za-z_]\w*)\.([A-Za-z_]\w*)\b")
_IDENT = re.compile(r"\b[A-Za-z_]\w*\b")

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "config" / "semantic_layer.yaml"


def _physical_columns() -> dict[str, set[str]]:
    conn = sqlite3.connect(":memory:")
    try:
        for ddl in TABLE_DDLS.values():
            conn.execute(ddl)
        return {t: {row[1] for row in conn.execute(f"PRAGMA table_info({t})")} for t in TABLE_DDLS}
    finally:
        conn.close()


_COLUMNS = _physical_columns()
_ALL_COLUMN_NAMES = frozenset(c for cols in _COLUMNS.values() for c in cols)
_PII_QUALIFIED = frozenset((t.lower(), c.lower()) for t, c in PII_COLUMNS)
_PII_NAMES = frozenset(c.lower() for _, c in PII_COLUMNS)
_MEASURE_FORMULA = re.compile(r"\s*SUM\(\s*[A-Za-z_]\w*\.([A-Za-z_]\w*)\s*\)\s*")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Metric(_Strict):
    key: str
    name: str
    formula: str
    filter: str | None = None
    note: str | None = None
    default_time_basis: str | None = None
    cogs_definition: str | None = None


class DataCoverage(_Strict):
    date_range: str
    base_currency: str


# 所有容器字段都是不可变类型：get_semantic_layer() 返回的是进程级单例，任何调用方都不能改动它
class InteractionRules(_Strict):
    disambiguation_triggers: tuple[str, ...]
    out_of_scope_refusal: tuple[str, ...]


class SecurityRedlines(_Strict):
    allowed_statements: tuple[str, ...]
    blocked_keywords: tuple[str, ...]
    blocked_columns: tuple[str, ...]


class SemanticLayer(_Strict):
    version: str
    domain: str
    data_coverage: DataCoverage
    metrics: Mapping[str, Metric]
    sql_guardrails: tuple[str, ...] = Field(min_length=1)
    interaction_rules: InteractionRules
    security_redlines: SecurityRedlines

    @field_validator("metrics", mode="after")
    @classmethod
    def _freeze_metrics(cls, value: Mapping[str, Metric]) -> Mapping[str, Metric]:
        return MappingProxyType(dict(value))

    @field_serializer("metrics")
    def _serialize_metrics(self, value: Mapping[str, Metric]) -> dict[str, dict]:
        return {k: m.model_dump() for k, m in value.items()}

    @model_validator(mode="before")
    @classmethod
    def _inject_metric_keys(cls, data: dict) -> dict:
        metrics = data.get("metrics")
        if isinstance(metrics, dict):
            data = {**data, "metrics": {k: {"key": k, **(v or {})} for k, v in metrics.items()}}
        return data

    # ---- 派生信息 ----------------------------------------------------------

    @property
    def aux_terms(self) -> dict[str, str]:
        """公式中引用、但不是独立指标的辅助术语（目前只有 cogs，定义挂在毛利率下）。"""
        return {"cogs": m.cogs_definition for m in self.metrics.values() if m.cogs_definition}

    def _measure_candidates(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for key, metric in self.metrics.items():
            m = _MEASURE_FORMULA.fullmatch(metric.formula)
            if m:
                out.setdefault(m.group(1), []).append(key)
        return out

    @property
    def measure_columns(self) -> dict[str, str]:
        """`SUM(别名.列)` 形式的单列指标：列名 → 指标 key（如 platform_fee_cny → platform_fee）。

        其他公式里裸写该列名时，视为依赖该指标，从而把"禁止 JOIN 明细后直接 SUM"等口径一并注入。
        同一列对应多个指标属于歧义，加载时即被 `_validate_measure_columns` 拒绝。
        """
        return {col: keys[0] for col, keys in self._measure_candidates().items() if len(keys) == 1}

    def direct_dependencies(self, key: str) -> list[str]:
        """某指标公式直接引用的其他指标 / 辅助术语（按出现顺序去重）。"""
        formula = _STRING_LITERAL.sub("", self.metrics[key].formula)
        formula = _QUALIFIED.sub(" ", formula)
        known = set(self.metrics) | set(self.aux_terms)
        measures = self.measure_columns
        seen: list[str] = []
        for ident in _IDENT.findall(formula):
            dep = ident if ident in known else measures.get(ident)
            if dep is not None and dep != key and dep not in seen:
                seen.append(dep)
        return seen

    def resolve(self, keys: list[str] | tuple[str, ...]) -> list[str]:
        """返回命中指标及其全部传递依赖，依赖在前（拓扑序），用于按需注入口径。"""
        unknown = [k for k in keys if k not in self.metrics]
        if unknown:
            raise KeyError(f"语义层中不存在指标：{', '.join(unknown)}")
        graph: dict[str, list[str]] = {}
        stack = list(keys)
        while stack:
            k = stack.pop()
            if k in graph:
                continue
            deps = self.direct_dependencies(k) if k in self.metrics else []
            graph[k] = deps
            stack.extend(deps)
        order = list(TopologicalSorter(graph).static_order())
        return order

    # ---- 校验 --------------------------------------------------------------

    @model_validator(mode="after")
    def _validate_references(self) -> SemanticLayer:
        known_bare = set(self.metrics) | set(self.aux_terms) | _ALL_COLUMN_NAMES
        for key, metric in self.metrics.items():
            for label, text in (("formula", metric.formula), ("filter", metric.filter),
                                ("cogs_definition", metric.cogs_definition)):
                if not text:
                    continue
                stripped = _STRING_LITERAL.sub("", text)
                for alias, column in _QUALIFIED.findall(stripped):
                    table = TABLE_ALIASES.get(alias)
                    if table is None:
                        raise ValueError(f"指标 {key}.{label} 使用了未约定的表别名：{alias}")
                    if column not in _COLUMNS[table]:
                        raise ValueError(f"指标 {key}.{label} 引用了不存在的列：{alias}.{column}（{table}）")
                    if (table, column.lower()) in _PII_QUALIFIED:
                        raise ValueError(f"指标 {key}.{label} 不得引用 PII 字段：{alias}.{column}")
                bare = _QUALIFIED.sub(" ", stripped)
                for ident in _IDENT.findall(bare):
                    if ident.lower() in _PII_NAMES:
                        raise ValueError(f"指标 {key}.{label} 不得引用 PII 字段：{ident}")
                    if ident.upper() in _SQL_WORDS or ident in known_bare:
                        continue
                    raise ValueError(f"指标 {key}.{label} 引用了未知标识符：{ident}")
        return self

    @model_validator(mode="after")
    def _validate_dependency_graph(self) -> SemanticLayer:
        graph = {k: [d for d in self.direct_dependencies(k) if d in self.metrics] for k in self.metrics}
        try:
            tuple(TopologicalSorter(graph).static_order())
        except CycleError as exc:
            raise ValueError(f"语义层指标存在循环依赖：{exc.args[1]}") from exc
        return self

    @model_validator(mode="after")
    def _validate_measure_columns(self) -> SemanticLayer:
        dupes = {col: keys for col, keys in self._measure_candidates().items() if len(keys) > 1}
        if dupes:
            detail = "；".join(f"{col} ← {', '.join(keys)}" for col, keys in dupes.items())
            raise ValueError(f"多个指标都是同一列的 SUM，依赖解析存在歧义：{detail}")
        return self

    @model_validator(mode="after")
    def _validate_disambiguation_triggers(self) -> SemanticLayer:
        trigger_options(self)  # 缺少"最好 / 最近"触发规则或选项不足时抛 ValueError
        return self

    @model_validator(mode="after")
    def _validate_pii_consistency(self) -> SemanticLayer:
        declared = {c.lower() for c in self.security_redlines.blocked_columns}
        expected = {f"{t}.{c}".lower() for t, c in PII_COLUMNS}
        if declared != expected:
            raise ValueError(f"security_redlines.blocked_columns {sorted(declared)} 与 schema PII 定义 {sorted(expected)} 不一致")
        return self


_OPTION = re.compile(r"「([^」]+)」")


def trigger_options(layer: SemanticLayer) -> tuple[list[str], list[str]]:
    """按内容（而非位置）找出追问规则：含"最好"的是排序指标规则，含"最近"的是时间范围规则。

    返回 (排序指标选项, 时间范围选项)，选项取规则文本中「」括起的内容；缺失或少于 2 个选项即报错。
    """
    triggers = layer.interaction_rules.disambiguation_triggers

    def pick(keyword: str) -> list[str]:
        for text in triggers:
            if keyword in text:
                opts = _OPTION.findall(text)
                if len(opts) >= 2:
                    return opts
        raise ValueError(f"interaction_rules.disambiguation_triggers 中缺少含「{keyword}」且带 ≥2 个「」选项的追问规则")

    return pick("最好"), pick("最近")


def load_semantic_layer(path: Path | str | None = None) -> SemanticLayer:
    p = Path(path) if path is not None else DEFAULT_PATH
    data = yaml.safe_load(p.read_text(encoding="utf-8"))
    return SemanticLayer.model_validate(data)


@lru_cache(maxsize=1)
def get_semantic_layer() -> SemanticLayer:
    return load_semantic_layer()
