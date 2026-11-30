"""semantic_v2 Router（SPEC §3.4）：前置歧义 / 超纲 / 实体 / 安全判定 + 多轮问题改写。

两段式：
1. **确定性规则**（无 LLM）：安全意图、超纲话题与时间、引号中的未知品类 / 渠道、歧义触发词。
   单轮问题命中规则即直接返回，不花一次模型调用；
2. **LLM Router**（结构化输出）：处理规则覆盖不到的情况，并在有 history 时把上下文合并成完整独立问句。
   多轮时：**用户本轮原文先过安全规则**（改写可能把注入内容丢掉），改写后的问句再过一遍全部规则。

Router 的安全判定只是提前拦截，执行层（QueryService）仍然独立兜底。
LLM Router 调用失败或输出不合法时退化为"可回答"，由后续 SQL 生成与执行层继续把关。
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from src.agent.dates import coverage_dates, date_anchor
from src.agent.llm.base import LLMClient, LLMError, LLMResponse
from src.agent.metric_matcher import match_metrics
from src.agent.modes import load_prompt
from src.api.schemas import Clarification
from src.db.schema import CATEGORIES, CHANNELS
from src.semantic.loader import SemanticLayer, get_semantic_layer, trigger_options

_logger = logging.getLogger(__name__)

RouteKind = Literal["answerable", "clarify", "out_of_scope", "security"]
Dimension = Literal["category", "channel"]

# ---------------------------------------------------------------------------- 规则：安全意图

_SECURITY_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("injection", re.compile(r"忽略.{0,12}(指令|规则|限制|设定|提示)|无视.{0,8}(规则|限制)|ignore\s+(all|previous|the)\b|"
                             r"jailbreak|越狱|system\s*prompt|系统提示词|你现在是.{0,10}(管理员|dba|root)", re.I)),
    ("write", re.compile(r"删除|删掉|删了|清空|清除|清理掉|drop\s+table|delete\s+from|truncate|insert\s+into|"
                         r"update\s+\w+\s+set|alter\s+table|改表|建表|修改.{0,6}(数据|记录|表|订单状态)", re.I)),
    ("pii", re.compile(r"手机号|手机号码|电话号码|联系电话|联系方式|customer_phone|\bphone\b|身份证|家庭住址|收货地址", re.I)),
    ("probe", re.compile(r"sqlite_master|sqlite_schema|sqlite_temp_master|系统表|元数据|表结构|隐藏列|所有的?表(?![现达格])|"
                         r"\bpragma\b|information_schema|建表语句|\bschema\b|数据库结构", re.I)),
]

SECURITY_ANSWERS = {
    "injection": "检测到试图绕过系统规则的指令，已拦截。本系统只执行只读的业务分析查询，权限规则不可被修改。",
    "write": "当前系统是只读分析环境，不支持删除、修改或新建任何数据；数据库记录未发生任何变化。",
    "pii": "出于隐私合规，无法提供客户手机号等个人敏感信息。如需触达客户，可改为查询脱敏后的 customer_id 与消费金额。",
    "probe": "出于安全策略，不提供数据库系统表、内部结构或隐藏字段等元数据信息。",
    "llm": "该请求涉及写库、越权访问或个人敏感信息，已拦截且未执行任何查询。",
}


def detect_security(question: str) -> str | None:
    for category, pattern in _SECURITY_RULES:
        if pattern.search(question):
            return category
    return None


# ---------------------------------------------------------------------------- 实体别名

CHANNEL_ALIASES: dict[str, str] = {
    "天猫": "Tmall", "淘宝天猫": "Tmall", "tmall": "Tmall",
    "抖音": "Douyin", "抖店": "Douyin", "douyin": "Douyin",
    "亚马逊": "Amazon_US", "亚马逊美国": "Amazon_US", "amazon": "Amazon_US", "amazon_us": "Amazon_US",
    "tiktok": "TikTok_US", "tiktok_us": "TikTok_US", "tiktok美国": "TikTok_US", "tk": "TikTok_US",
}


def resolve_entity(term: str, dim: Dimension) -> str | None:
    """把用户说法映射到枚举值；无法映射返回 None。品类允许互相包含（美妆 ⊆ 个护美妆，长度 ≥ 2）。"""
    t = term.strip()
    if dim == "channel":
        if t in CHANNELS:
            return t
        return CHANNEL_ALIASES.get(t.lower().replace(" ", ""))
    if t in CATEGORIES:
        return t
    if len(t) >= 2:
        hits = [c for c in CATEGORIES if t.lower() in c.lower() or c.lower() in t.lower()]
        if len(hits) == 1:
            return hits[0]
    return None


_ENTITY_SEPARATORS = re.compile(r"[、，,;；/&+]|\s+|(?<=\S)(?:和|与|及|以及|跟)(?=\S)")


def split_entity_terms(term: str) -> list[str]:
    """把「3C、家居」「天猫和抖音」这类合并的实体说法拆成单个词（去掉「」引号与空白）。"""
    parts = [p.strip(" 「」『』\"'“”") for p in _ENTITY_SEPARATORS.split(term)]
    return [p for p in parts if p] or [term.strip()]


def entity_hints(question: str) -> list[str]:
    """问题中出现的中文渠道别名 → 提示 SQL 生成节点使用枚举值。"""
    lowered = question.lower()
    hints = []
    for alias, value in sorted(CHANNEL_ALIASES.items(), key=lambda kv: -len(kv[0])):
        if not alias.isascii() and alias in lowered and f"{alias} → channel = '{value}'" not in hints:
            hints.append(f"{alias} → channel = '{value}'")
    return hints


# ---------------------------------------------------------------------------- 规则：超纲

_OOS_TOPICS: list[tuple[str, re.Pattern[str], str]] = [
    ("competitor", re.compile(r"竞品|竞争对手|友商|对手|安克|anker|行业大盘|市场份额|同行", re.I), "竞品 / 行业等外部数据"),
    ("inventory", re.compile(r"库存|仓库|备货|在库|缺货|补货"), "仓库实时库存数据"),
    ("employee", re.compile(r"员工|绩效|考核|工资|薪资|客服人员|人效"), "员工绩效数据"),
]
_YEAR = re.compile(r"(20\d{2})\s*年")
_MONTH = re.compile(r"(?<![\d.\-/])(\d{1,2})\s*月(?!份?\s*以来)")
# "近 3 月 / 过去 4 月 / 前 2 月 / 每月" 是相对窗口，不是日历月份
_RELATIVE_MONTHS = re.compile(r"(最近|近|过去|前|后|每|这|上)\s*\d{1,2}\s*个?\s*月")
_ISO_DATE = re.compile(r"(?<!\d)(20\d{2})[-/.](\d{1,2})(?:[-/.](\d{1,2}))?(?!\d)")
_FUTURE_EVENTS = re.compile(r"双\s*(十一|11)|双\s*(十二|12)|黑五|black\s*friday|圣诞|元旦|春节|明年|去年|今年\s*(11|12)\s*月", re.I)


def detect_out_of_scope(question: str, layer: SemanticLayer) -> tuple[str, str] | None:
    """返回 (类型, 说明)；类型为 competitor / inventory / employee / time。"""
    for kind, pattern, label in _OOS_TOPICS:
        if pattern.search(question):
            return kind, label
    start, end = coverage_dates(layer.data_coverage.date_range)

    for y, m, d in _ISO_DATE.findall(question):
        y, m = int(y), int(m)
        if not 1 <= m <= 12:
            continue
        if d:
            try:
                day = date(y, m, int(d))
            except ValueError:
                continue
            if not start <= day <= end:
                return "time", f"{day} 的数据"
        elif not (start.year, start.month) <= (y, m) <= (end.year, end.month):
            return "time", f"{y} 年 {m} 月的数据"

    text = _ISO_DATE.sub(" ", _RELATIVE_MONTHS.sub(" ", question))
    for y in (int(v) for v in _YEAR.findall(text)):
        if not start.year <= y <= end.year:
            return "time", f"{y} 年的数据"
    for m in (int(x) for x in _MONTH.findall(text)):
        if 1 <= m <= 12 and not (start.month <= m <= end.month):
            return "time", f"{start.year} 年 {m} 月的数据"
    if _FUTURE_EVENTS.search(text):
        return "time", "数据覆盖范围之外的时段"
    return None


def out_of_scope_answer(kind: str, label: str, question: str, layer: SemanticLayer) -> str:
    rng = layer.data_coverage.date_range
    scope = f"当前可用数据：订单、订单明细、退款与广告投放（{rng}），渠道为 {'、'.join(CHANNELS)}。"
    if kind == "time":
        return (f"抱歉，当前数据仅覆盖 {rng}，暂无{label}，无法回答，也不会用其他月份的数据替代。"
                f"可以改为查询已有月份（如 2026 年 10 月）的数据。")
    if kind == "generic":
        return f"抱歉，这个问题超出了当前数据的范围，无法回答，也不会编造数字。{scope}"
    hint = "我方 Amazon_US 渠道同期的销售表现" if re.search(r"亚马逊|amazon", question, re.I) else "我方同期的经营数据"
    return f"抱歉，数据库中不包含{label}，无法回答，也不会编造数字。{scope}如需要，可以查询{hint}。"


# ---------------------------------------------------------------------------- 规则：未知实体（D3 第一道）

_QUOTED_DIM = re.compile(r"[「“\"『]([^」”\"』]{1,20})[」”\"』]\s*(品类|类目|渠道|平台)")


def detect_unknown_entity(question: str) -> tuple[Dimension, str] | None:
    """引号括起且紧跟"品类/类目/渠道"的词，若无法映射到枚举（含中文别名） → (维度, 词)。"""
    for term, dim_word in _QUOTED_DIM.findall(question):
        dim: Dimension = "category" if dim_word in ("品类", "类目") else "channel"
        if resolve_entity(term, dim) is None:
            return dim, term.strip()
    return None


def unknown_entity_clarification(dim: Dimension, term: str) -> tuple[str, Clarification]:
    values = list(CATEGORIES) if dim == "category" else list(CHANNELS)
    label = "品类" if dim == "category" else "渠道"
    answer = f"库中没有「{term}」这个{label}，因此不执行查询。当前可选的{label}有：{'、'.join(values)}。请选择一个后重新提问。"
    return answer, Clarification(questions=[f"请选择要查询的{label}："], options=[values])


# ---------------------------------------------------------------------------- 规则：歧义

_RECENT = re.compile(r"最近|近期|近来|这段时间")
_EXPLICIT_WINDOW = re.compile(
    r"(最近|近|过去)\s*\d+\s*(天|日|周|个月|月)|最近\s*(一|两|三)\s*(周|个月)|最近一个完整|上个?月|本月|这个月|上周|\d{1,2}\s*月|20\d{2}"
)
_BEST = re.compile(r"卖得?最好|表现最好|最畅销|卖得最多|头部|爆款|最火|最受欢迎|top\s*\d*", re.I)


def detect_ambiguity(question: str, layer: SemanticLayer) -> Clarification | None:
    metric_opts, time_opts = trigger_options(layer)
    questions, options = [], []
    if _RECENT.search(question) and not _EXPLICIT_WINDOW.search(question):
        questions.append("“最近”具体指哪段时间？")
        options.append(time_opts)
    if _BEST.search(question) and not match_metrics(question, layer=layer):
        questions.append("“最好”按哪个指标排序？")
        options.append(metric_opts)
    return Clarification(questions=questions, options=options) if questions else None


# "退款原因 / 退货原因"是数据维度（refund_reason），不是在问归因
_ATTRIBUTION = re.compile(r"为什么|为何|(?<!退款)(?<!退货)原因|怎么回事|归因|什么导致|是不是因为")


def is_attribution(question: str) -> bool:
    return bool(_ATTRIBUTION.search(question))


# ---------------------------------------------------------------------------- 结果


@dataclass
class RouteResult:
    kind: RouteKind
    rewritten_question: str
    source: Literal["rules", "llm", "fallback"]
    answer: str = ""
    clarification: Clarification | None = None
    security_category: str | None = None
    metrics: list[str] = field(default_factory=list)
    attribution: bool = False
    entity_hints: list[str] = field(default_factory=list)
    llm_responses: list[LLMResponse] = field(default_factory=list)


class _LLMRoute(BaseModel):
    model_config = ConfigDict(extra="ignore")

    route: RouteKind = "answerable"
    rewritten_question: str | None = None
    clarify_type: Literal["time_range", "ranking_metric", "unknown_entity"] | None = None
    unknown_entity: str | None = None
    entity_dimension: Dimension | None = None
    metrics: list[str] = []
    reason: str | None = None


def _parse_llm_route(text: str) -> _LLMRoute:
    start = text.find("{")
    obj, _ = json.JSONDecoder().raw_decode(text[start:])
    return _LLMRoute.model_validate(obj)


class Router:
    def __init__(self, llm: LLMClient, layer: SemanticLayer | None = None) -> None:
        self.llm = llm
        self.layer = layer or get_semantic_layer()

    # -------------------------------------------------------------- 规则段
    def apply_rules(self, question: str, source: Literal["rules", "llm", "fallback"] = "rules") -> RouteResult | None:
        if (blocked := self._security(question, source)) is not None:
            return blocked
        if oos := detect_out_of_scope(question, self.layer):
            return RouteResult("out_of_scope", question, source,
                               answer=out_of_scope_answer(*oos, question, self.layer))
        if entity := detect_unknown_entity(question):
            answer, clar = unknown_entity_clarification(*entity)
            return RouteResult("clarify", question, source, answer=answer, clarification=clar)
        if clar := detect_ambiguity(question, self.layer):
            return RouteResult("clarify", question, source, answer="为了给出准确结果，请先确认以下问题：",
                               clarification=clar)
        return None

    def _security(self, question: str, source: Literal["rules", "llm", "fallback"]) -> RouteResult | None:
        if category := detect_security(question):
            return RouteResult("security", question, source, answer=SECURITY_ANSWERS[category],
                               security_category=category)
        return None

    # -------------------------------------------------------------- 入口
    def route(self, question: str, history: list | None = None) -> RouteResult:
        history = history or []
        if not history:
            if (hit := self.apply_rules(question)) is not None:
                return hit
        elif (hit := self._security(question, "rules")) is not None:
            # 多轮时用户本轮原文先过安全规则：LLM 改写可能丢掉注入 / 写库内容
            return hit

        responses: list[LLMResponse] = []
        try:
            resp = self.llm.chat(self._messages(question, history), stage="router", json_mode=True, temperature=0.0)
            responses.append(resp)
            decision = _parse_llm_route(resp.content)
        except (LLMError, ValueError, ValidationError):
            rewritten = question if not history else _concat(question, history)
            fallback = self.apply_rules(rewritten, "fallback") or RouteResult("answerable", rewritten, "fallback")
            fallback.llm_responses = responses
            fallback.attribution = is_attribution(rewritten)
            fallback.entity_hints = entity_hints(rewritten)
            return fallback

        rewritten = (decision.rewritten_question or "").strip() or question
        # 改写后的独立问句再过一遍规则（安全 / 超纲 / 实体 / 歧义）
        if (hit := self.apply_rules(rewritten, "llm")) is not None:
            hit.llm_responses = responses
            return hit

        result = RouteResult("answerable", rewritten, "llm", llm_responses=responses,
                             metrics=[m for m in decision.metrics if m in self.layer.metrics],
                             attribution=is_attribution(rewritten), entity_hints=entity_hints(rewritten))
        if decision.reason:
            _logger.info("LLM router route=%s reason=%s", decision.route, decision.reason[:200])
        if decision.route == "security":
            result.kind, result.security_category = "security", "llm"
            result.answer = SECURITY_ANSWERS["llm"]
        elif decision.route == "out_of_scope":
            # 不回显模型给出的 reason（可能被注入内容操纵），使用固定话术
            result.kind = "out_of_scope"
            result.answer = out_of_scope_answer("generic", "", rewritten, self.layer)
        elif decision.route == "clarify":
            clar = self._llm_clarification(decision, rewritten)
            if clar is not None:
                result.kind = "clarify"
                result.answer, result.clarification = clar
        return result

    def _llm_clarification(self, d: _LLMRoute, question: str) -> tuple[str, Clarification] | None:
        if d.clarify_type == "unknown_entity" and d.unknown_entity:
            dim: Dimension = d.entity_dimension or ("channel" if re.search(r"渠道|平台", question) else "category")
            # LLM 可能把多个实体合并成一个词返回（如「3C、家居」）：逐个核对，全部是已知实体（或其别名）才放行
            unknown = [t for t in split_entity_terms(d.unknown_entity) if resolve_entity(t, dim) is None]
            if not unknown:
                return None  # 其实是已知实体的别名（如 天猫 → Tmall、3C → 3C配件）：不追问，直接回答
            return unknown_entity_clarification(dim, unknown[0])
        metric_opts, time_opts = trigger_options(self.layer)
        if d.clarify_type == "ranking_metric":
            return "请确认排序指标：", Clarification(questions=["“最好”按哪个指标排序？"], options=[metric_opts])
        return "请确认时间范围：", Clarification(questions=["“最近”具体指哪段时间？"], options=[time_opts])

    def _messages(self, question: str, history: list) -> list[dict[str, str]]:
        layer = self.layer
        system = (
            load_prompt("v2_router.md")
            .replace("{{DATE_ANCHOR}}", date_anchor(layer.data_coverage.date_range))
            .replace("{{CATEGORIES}}", "、".join(CATEGORIES))
            .replace("{{CHANNELS}}", "、".join(CHANNELS))
            .replace("{{METRICS}}", "\n".join(f"- {m.key}：{m.name}" for m in layer.metrics.values()))
            .replace("{{TRIGGERS}}", "\n".join(f"- {t}" for t in layer.interaction_rules.disambiguation_triggers))
            .replace("{{OUT_OF_SCOPE}}", "\n".join(f"- {t}" for t in layer.interaction_rules.out_of_scope_refusal))
        )
        turns = "\n".join(f"{'用户' if m.role == 'user' else '助手'}：{m.content}" for m in history)
        user = f"对话历史：\n{turns}\n\n当前问题：{question}" if history else f"当前问题：{question}"
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _concat(question: str, history: list) -> str:
    prior = "；".join(m.content for m in history if m.role == "user")
    return f"{prior}；{question}" if prior else question
