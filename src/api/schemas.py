"""API 契约（SPEC §4 / CLAUDE.md §7）：所有 status 共用同一结构，字段可为空但不缺失。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.settings import Mode

Status = Literal["success", "need_clarification", "refused_out_of_scope", "blocked_security", "error"]


class Message(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=4_000)


class QueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=2_000)
    mode: Mode | None = None
    history: list[Message] = Field(default_factory=list, max_length=20)

    @field_validator("question")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("question 不能为空")
        return v


class Clarification(BaseModel):
    questions: list[str]
    options: list[list[str]]


class ChartSpec(BaseModel):
    type: Literal["line", "bar", "table"] = "table"
    x: str | None = None
    y: list[str] = Field(default_factory=list)
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)
    truncated: bool = False


class SecurityEventEvidence(BaseModel):
    layer: str
    code: str
    message: str
    offending_sql: str | None = None


class FailedAttempt(BaseModel):
    sql: str | None = None
    error_code: str
    error_message: str | None = None


class TrustEvidence(BaseModel):
    matched_metrics: list[str] = Field(default_factory=list)
    executed_sql: str | None = None
    retry_count: int = Field(default=0, ge=0, le=2)
    rewritten_question: str | None = None
    caveats: list[str] = Field(default_factory=list)
    guard_actions: list[str] = Field(default_factory=list)
    security_events: list[SecurityEventEvidence] = Field(default_factory=list)
    failed_attempts: list[FailedAttempt] = Field(default_factory=list)


class Observability(BaseModel):
    model_name: str
    latency_ms: int = Field(ge=0)
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    estimated_cost_cny: float | None = Field(default=0.0, ge=0)


class QueryResponse(BaseModel):
    request_id: str
    mode: Mode
    status: Status
    answer: str
    clarification: Clarification | None = None
    chart_spec: ChartSpec = Field(default_factory=ChartSpec)
    trust_evidence: TrustEvidence = Field(default_factory=TrustEvidence)
    observability: Observability

    @model_validator(mode="after")
    def _evidence_invariants(self) -> QueryResponse:
        # 只有成功执行的 SQL 才能出现在 executed_sql（SPEC §2.7 / §4）
        if self.status != "success" and self.trust_evidence.executed_sql is not None:
            raise ValueError(f"status={self.status} 时 executed_sql 必须为 null")
        if self.status == "need_clarification" and self.clarification is None:
            raise ValueError("need_clarification 必须携带 clarification")
        if self.status == "blocked_security" and not self.trust_evidence.security_events:
            raise ValueError("blocked_security 必须至少携带一条 security_events")
        return self
