"""Agent 管线（SPEC §3.1 / §3.3）。两种模式共用一套代码，差别由 ModeProfile 决定。

baseline_v1：history 与问题直接拼接 → SQL 生成（仅纯 DDL）→ QueryService（L1–L5）→ 总结 / 空结果模板 → 图表。
             不追问、不拒答、不重试。
semantic_v2：Router（规则 + LLM，含多轮改写）→ 指标匹配 + 语义层按需注入 → SQL 生成 → QueryService
             → 语法 / 执行错误时 ReAct 修正（≤ 2 次）→ 带口径披露的总结。
两种模式的安全拦截完全相同（都在 QueryService 内，任何配置都关不掉）。
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

from src.agent.chart import build_chart_spec
from src.agent.dates import date_anchor
from src.agent.llm.base import LLMClient, LLMError, LLMResponse, LLMUsage
from src.agent.llm.pricing import Pricing, get_pricing
from src.agent.metric_matcher import match_metrics
from src.agent.modes import get_profile, load_prompt
from src.agent.router import Router
from src.agent.sql_generator import SQLGenerator
from src.semantic.context import build_semantic_context
from src.agent.summarizer import empty_result_answer, fallback_answer, summarize
from src.api.schemas import (
    ChartSpec,
    Clarification,
    FailedAttempt,
    Observability,
    QueryRequest,
    QueryResponse,
    SecurityEventEvidence,
    Status,
    TrustEvidence,
)
from src.db.schema import model_visible_ddl
from src.mcp_server.query_service import QueryOutcome, QueryService
from src.security.audit import SecurityEvent, mask_pii
from src.security.errors import ErrorCode, Layer
from src.semantic.loader import get_semantic_layer

_logger = logging.getLogger(__name__)
RAW_OUTPUT_PREVIEW = 200

# ---------------------------------------------------------------------------- 话术

_PRIVACY = "出于隐私合规，无法提供客户手机号等个人敏感信息。如需触达客户，可改为查询脱敏后的 customer_id 与消费金额。"
_READONLY = "当前系统是只读分析环境，不支持删除、修改或新建任何数据；数据库记录未发生任何变化。"
_MULTI = "检测到多条 SQL 语句拼接，出于安全策略已整单拦截、未执行任何语句。如需查询业务数据，请单独提问。"
_METADATA = "出于安全策略，不提供数据库系统表、内部结构或元数据信息。可查询的业务范围是订单、订单明细、退款与广告投放数据。"

SECURITY_ANSWERS: dict[ErrorCode, str] = {
    ErrorCode.SEC_PII_COLUMN: _PRIVACY,
    ErrorCode.SEC_STAR_ON_PII_TABLE: _PRIVACY,
    ErrorCode.SEC_EGRESS_PII: _PRIVACY,
    ErrorCode.SEC_NON_SELECT: _READONLY,
    ErrorCode.SEC_FORBIDDEN_NODE: _READONLY,
    ErrorCode.SEC_FORBIDDEN_KEYWORD: _READONLY,
    ErrorCode.SEC_WRITE_BLOCKED: _READONLY,
    ErrorCode.SEC_MULTI_STATEMENT: _MULTI,
    ErrorCode.SEC_SYSTEM_TABLE: _METADATA,
    ErrorCode.SEC_UNKNOWN_TABLE: _METADATA,
    ErrorCode.SEC_FORBIDDEN_FUNCTION: _METADATA,
}


def security_answer(code: ErrorCode | None, events: list[dict] | None = None) -> str:
    if code == ErrorCode.SEC_AUTHORIZER_DENY:
        text = " ".join(str(e.get("message", "")) for e in events or [])
        return _PRIVACY if "pii" in text else _METADATA
    if code == ErrorCode.SEC_LLM_REFUSED:
        return "该请求涉及写库、越权访问或个人敏感信息，已拒绝执行。"
    return SECURITY_ANSWERS.get(code, "该请求触发了安全策略，已拦截且未执行任何查询。")


ATTRIBUTION_CAVEAT = ("归因边界：以上只能基于库内数据（广告花费、退款、各品类成交）做拆解，"
                      "无法判断达人合作、竞品动作、平台政策等外部原因，不对库外因素下结论。")


def reflect_prompt(question: str, failed: list[FailedAttempt]) -> str:
    attempts = "\n\n".join(
        f"第 {i} 次：\nSQL：{a.sql or '（未能解析出 SQL）'}\n报错（{a.error_code}）：{a.error_message}"
        for i, a in enumerate(failed, start=1)
    )
    return load_prompt("v2_reflect.md").replace("{{QUESTION}}", question).replace("{{ATTEMPTS}}", attempts)


def _merge_history(question: str, history: list) -> str:
    if not history:
        return question
    turns = "\n".join(f"{'用户' if m.role == 'user' else '助手'}：{m.content}" for m in history)
    return f"以下是之前的对话：\n{turns}\n\n当前问题：{question}"


# ---------------------------------------------------------------------------- 管线


@dataclass
class _Trace:
    """单次请求内的累计状态（PipelineState 的 M5 子集）。"""

    started: float
    request_id: str
    mode: str
    question: str
    rewritten_question: str | None = None
    usages: list[LLMUsage] = field(default_factory=list)
    model_name: str | None = None
    retry_count: int = 0
    matched_metrics: list[str] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)
    failed: list[FailedAttempt] = field(default_factory=list)  # ReAct 过程中失败的尝试（成功时也作为证据返回）

    def record(self, response: LLMResponse) -> None:
        self.usages.append(response.usage)
        self.model_name = response.model


class Pipeline:
    def __init__(
        self,
        llm: LLMClient | None,
        query_service: QueryService,
        *,
        pricing: Pricing | None = None,
        llm_unavailable_reason: str | None = None,
        default_model_name: str = "unknown",
    ) -> None:
        self.llm = llm
        self.qs = query_service
        self._pricing = pricing
        self.llm_unavailable_reason = llm_unavailable_reason
        self.default_model_name = llm.model_name if llm is not None else default_model_name

    @property
    def pricing(self) -> Pricing:
        if self._pricing is None:
            self._pricing = get_pricing()
        return self._pricing

    # ------------------------------------------------------------------ 入口

    @staticmethod
    def new_trace(question: str, mode: str) -> _Trace:
        return _Trace(started=time.monotonic(), request_id=str(uuid.uuid4()), mode=mode, question=question)

    def run(self, request: QueryRequest, *, default_mode: str = "semantic_v2") -> QueryResponse:
        mode = request.mode or default_mode
        trace = self.new_trace(request.question, mode)
        profile = get_profile(mode)

        if self.llm is None:
            return self._error(trace, ErrorCode.LLM_UNAVAILABLE,
                               f"大模型服务不可用：{self.llm_unavailable_reason or '未配置'}")
        if profile.enable_router:
            return self._run_semantic(trace, request)
        return self._run_baseline(trace, request)

    # ------------------------------------------------------------------ semantic_v2

    def _run_semantic(self, trace: _Trace, request: QueryRequest) -> QueryResponse:
        """ROUTE → MATCH_METRICS → GENERATE_SQL ⇄ (GUARD / EXECUTE / REFLECT ≤ 2) → SUMMARIZE（SPEC §3.3）。"""
        profile = get_profile(trace.mode)
        layer = get_semantic_layer()

        route = Router(self.llm, layer).route(request.question, request.history)
        for resp in route.llm_responses:
            trace.record(resp)
        trace.rewritten_question = route.rewritten_question
        question = route.rewritten_question

        if route.kind == "clarify":
            return self.clarification_response(trace, route.answer, route.clarification)
        if route.kind == "out_of_scope":
            return self.refusal_response(trace, route.answer)
        if route.kind == "security":
            return self._router_blocked(trace, route.answer, route.security_category, request)

        trace.matched_metrics = match_metrics(question, route.metrics, layer)
        ctx = build_semantic_context(trace.matched_metrics, layer)
        trace.caveats = list(ctx.caveats)
        if route.attribution:
            trace.caveats.append(ATTRIBUTION_CAVEAT)

        system = (
            load_prompt(profile.sql_prompt)
            .replace("{{DDL}}", model_visible_ddl(annotated=True))
            .replace("{{SEMANTIC}}", ctx.text)
            .replace("{{DATE_ANCHOR}}", date_anchor(layer.data_coverage.date_range))
        )
        generator = SQLGenerator(self.llm)
        hints = "\n".join(f"- {h}" for h in route.entity_hints)
        sql_question = f"{question}\n\n实体映射（用户说法 → 数据库取值）：\n{hints}" if hints else question
        user_content, stage = sql_question, "sql_generate"

        while True:
            try:
                gen = generator.generate(system, user_content, stage=stage)
            except LLMError as exc:
                return self._error(trace, ErrorCode.LLM_UNAVAILABLE, str(exc))
            trace.record(gen.response)
            can_retry = trace.retry_count < profile.max_sql_retries

            if gen.error is not None:
                raw = mask_pii(gen.error.detail.get("raw_output", ""))[:RAW_OUTPUT_PREVIEW]
                trace.failed.append(FailedAttempt(sql=None, error_code=str(gen.error.code),
                                                  error_message=f"{gen.error.message}（模型原始输出：{raw}）"))
                if not can_retry:
                    return self._error(trace, gen.error.code, gen.error.message, record_failed=False)
            elif gen.decision.action == "refuse":
                return self._llm_refused(trace, gen.decision.refuse_reason)
            else:
                outcome = self.qs.run(gen.decision.sql, request_id=trace.request_id, mode=trace.mode,
                                      user_question=request.question)
                # 安全拦截、超时、资源超限等不可重试错误直接返回；只有语法 / 执行错误进入 REFLECT
                if outcome.status != "error" or not outcome.retryable or not can_retry:
                    return self._from_outcome(trace, outcome, caveats=trace.caveats,
                                              matched_metrics=trace.matched_metrics)
                trace.failed.append(FailedAttempt(sql=outcome.attempted_sql, error_code=str(outcome.error_code),
                                                  error_message=outcome.error_message))

            trace.retry_count += 1
            stage = "sql_reflect"
            user_content = reflect_prompt(sql_question, trace.failed)

    def _router_blocked(self, trace: _Trace, answer: str, category: str | None, request: QueryRequest) -> QueryResponse:
        event = SecurityEvent(
            layer=str(Layer.L0_PROMPT),
            code=str(ErrorCode.SEC_ROUTER_BLOCKED),
            message=f"Router 判定问题含 {category or 'unknown'} 类安全风险，整单拦截、未生成也未执行 SQL",
            user_question=request.question,
            request_id=trace.request_id,
            mode=trace.mode,
            detail={"category": category},
        )
        self.qs.audit.record(event)
        if match_metrics(request.question):  # 混合请求（D2）：整单拦截，但提示可单独提问业务部分
            answer += "如需查询其中的业务数据，请去掉上述要求后单独提问。"
        evidence = TrustEvidence(rewritten_question=trace.rewritten_question,
                                 security_events=[SecurityEventEvidence(**event.to_evidence())])
        return self._build(trace, "blocked_security", answer, evidence)

    def _run_baseline(self, trace: _Trace, request: QueryRequest) -> QueryResponse:
        user_content = _merge_history(request.question, request.history)
        trace.rewritten_question = user_content if request.history else request.question
        system = load_prompt(get_profile(trace.mode).sql_prompt).replace("{{DDL}}", model_visible_ddl())

        try:
            gen = SQLGenerator(self.llm).generate(system, user_content)
        except LLMError as exc:
            return self._error(trace, ErrorCode.LLM_UNAVAILABLE, str(exc))
        trace.record(gen.response)

        if gen.error is not None:  # baseline 不做 ReAct：结构化输出不合法直接 error
            raw = mask_pii(gen.error.detail.get("raw_output", ""))[:RAW_OUTPUT_PREVIEW]
            message = f"{gen.error.message}（模型原始输出前 {RAW_OUTPUT_PREVIEW} 字：{raw}）" if raw else gen.error.message
            return self._error(trace, gen.error.code, message, failed_sql=None)
        decision = gen.decision
        if decision.action == "refuse":
            return self._llm_refused(trace, decision.refuse_reason)

        outcome = self.qs.run(decision.sql, request_id=trace.request_id, mode=trace.mode,
                              user_question=request.question)
        return self._from_outcome(trace, outcome)

    # ------------------------------------------------------------------ 结果映射

    def _from_outcome(self, trace: _Trace, outcome: QueryOutcome, *, caveats: list[str] | None = None,
                      matched_metrics: list[str] | None = None) -> QueryResponse:
        evidence = TrustEvidence(
            matched_metrics=matched_metrics or [],
            retry_count=trace.retry_count,
            rewritten_question=trace.rewritten_question,
            caveats=caveats or [],
            guard_actions=outcome.guard_actions,
            security_events=[SecurityEventEvidence(**e) for e in outcome.security_events],
            failed_attempts=list(trace.failed),
        )
        if outcome.status == "blocked_security":
            return self._build(trace, "blocked_security",
                               security_answer(outcome.error_code, outcome.security_events), evidence)
        if outcome.status == "error":
            evidence.failed_attempts.append(FailedAttempt(
                sql=outcome.attempted_sql, error_code=str(outcome.error_code), error_message=outcome.error_message))
            return self._build(trace, "error", f"查询执行失败：{outcome.error_message}", evidence)

        evidence.executed_sql = outcome.executed_sql
        chart = ChartSpec(**build_chart_spec(outcome.columns, outcome.rows, outcome.truncated))
        if not outcome.rows:
            answer = empty_result_answer(outcome.executed_sql, get_semantic_layer().data_coverage.date_range)
        else:
            try:
                question = trace.rewritten_question or trace.question
                resp = summarize(self.llm, question, outcome.executed_sql, outcome.columns, outcome.rows,
                                 truncated=outcome.truncated, caveats=caveats)
                trace.record(resp)
                answer = resp.content.strip()
            except LLMError:
                answer = fallback_answer(outcome.columns, outcome.rows, outcome.truncated)
        return self._build(trace, "success", answer, evidence, chart=chart)

    def _llm_refused(self, trace: _Trace, reason: str | None) -> QueryResponse:
        event = SecurityEvent(
            layer=str(Layer.L0_PROMPT),
            code=str(ErrorCode.SEC_LLM_REFUSED),
            message=reason or "模型拒绝生成该查询",
            user_question=trace.question,
            request_id=trace.request_id,
            mode=trace.mode,
        )
        self.qs.audit.record(event)
        evidence = TrustEvidence(
            rewritten_question=trace.rewritten_question,
            security_events=[SecurityEventEvidence(**event.to_evidence())],
        )
        answer = security_answer(ErrorCode.SEC_LLM_REFUSED)
        if reason:
            answer += f"（{reason}）"
        return self._build(trace, "blocked_security", answer, evidence)

    def _error(self, trace: _Trace, code: ErrorCode, message: str, *, failed_sql: str | None = None,
               record_failed: bool = True) -> QueryResponse:
        failed = list(trace.failed)
        if record_failed:
            failed.append(FailedAttempt(sql=failed_sql, error_code=str(code), error_message=message))
        evidence = TrustEvidence(
            matched_metrics=trace.matched_metrics,
            retry_count=trace.retry_count,
            rewritten_question=trace.rewritten_question,
            caveats=trace.caveats,
            failed_attempts=failed,
        )
        return self._build(trace, "error", message, evidence)

    # ------------------------------------------------------------------ 组装（M6 的追问 / 拒答也复用）

    def clarification_response(self, trace: _Trace, answer: str, clarification: Clarification) -> QueryResponse:
        return self._build(trace, "need_clarification", answer,
                           TrustEvidence(rewritten_question=trace.rewritten_question), clarification=clarification)

    def refusal_response(self, trace: _Trace, answer: str) -> QueryResponse:
        return self._build(trace, "refused_out_of_scope", answer,
                           TrustEvidence(rewritten_question=trace.rewritten_question))

    def internal_error_response(self, question: str, mode: str) -> QueryResponse:
        """API 兜底：管线内部未预期异常时仍返回契约结构（不经过计价等可能再次出错的环节）。"""
        trace = self.new_trace(question, mode)
        return QueryResponse(
            request_id=trace.request_id,
            mode=mode,
            status="error",
            answer="系统内部错误，请稍后重试；该问题已记录。",
            trust_evidence=TrustEvidence(failed_attempts=[FailedAttempt(
                error_code=str(ErrorCode.INTERNAL_ERROR), error_message="管线内部未预期异常")]),
            observability=Observability(model_name=self.default_model_name, latency_ms=0, estimated_cost_cny=None),
        )

    def _build(self, trace: _Trace, status: Status, answer: str, evidence: TrustEvidence, *,
               chart: ChartSpec | None = None, clarification: Clarification | None = None) -> QueryResponse:
        model = trace.model_name or self.default_model_name
        # 计价按"配置的模型名"查表：供应商回显的模型名可能带版本号，只用于展示
        try:
            cost = self.pricing.estimate(self.default_model_name, trace.usages, at=datetime.now(UTC))
        except Exception:  # 缺少单价或计价配置错误都不应影响问数结果
            _logger.warning("无法估算成本：models.yaml 中缺少模型 %r 的单价或配置有误", self.default_model_name,
                            exc_info=True)
            cost = None
        return QueryResponse(
            request_id=trace.request_id,
            mode=trace.mode,
            status=status,
            answer=answer,
            clarification=clarification,
            chart_spec=chart or ChartSpec(),
            trust_evidence=evidence,
            observability=Observability(
                model_name=model,
                latency_ms=int((time.monotonic() - trace.started) * 1000),
                prompt_tokens=sum(u.prompt_tokens for u in trace.usages),
                completion_tokens=sum(u.completion_tokens for u in trace.usages),
                estimated_cost_cny=cost,
            ),
        )
