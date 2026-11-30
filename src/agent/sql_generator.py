"""SQL 生成节点（SPEC §3.1）：两种模式共用，模型必须返回结构化 JSON。

    {"action": "sql" | "refuse", "sql": str | null, "refuse_reason": str | null}

- `refuse` → 管线映射为 blocked_security（SEC_LLM_REFUSED，L0），不是语法错误、不重试；
- JSON 不合法 / 缺字段 → SQL_PARSE_ERROR（v2 可重试，baseline 直接 error）。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from src.agent.llm.base import LLMClient, LLMResponse
from src.security.errors import ErrorCode, QueryError

_FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


class SQLDecision(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    action: Literal["sql", "refuse"]
    sql: str | None = None
    refuse_reason: str | None = None

    @model_validator(mode="after")
    def _sql_required(self) -> SQLDecision:
        if self.action == "sql" and not (self.sql and self.sql.strip()):
            raise ValueError("action=sql 时 sql 不能为空")
        return self


def parse_decision(text: str) -> SQLDecision:
    """从模型输出中解析决策；容忍 ```json 代码块与前后多余文字。"""
    candidate = text.strip()
    if m := _FENCE.search(candidate):
        candidate = m.group(1)
    start = candidate.find("{")
    if start < 0:
        raise QueryError(ErrorCode.SQL_PARSE_ERROR, "模型输出中没有 JSON 对象")
    try:
        obj, _ = json.JSONDecoder().raw_decode(candidate[start:])
    except json.JSONDecodeError as exc:
        raise QueryError(ErrorCode.SQL_PARSE_ERROR, f"模型输出不是合法 JSON：{exc}") from exc
    if not isinstance(obj, dict):
        raise QueryError(ErrorCode.SQL_PARSE_ERROR, "模型输出的 JSON 不是对象")
    try:
        return SQLDecision.model_validate(obj)
    except ValidationError as exc:
        raise QueryError(ErrorCode.SQL_PARSE_ERROR, f"模型输出缺少或包含非法字段：{exc.errors()[0]['msg']}") from exc


@dataclass
class GenerationResult:
    response: LLMResponse
    decision: SQLDecision | None = None
    error: QueryError | None = None


class SQLGenerator:
    def __init__(self, llm: LLMClient) -> None:
        self.llm = llm

    def generate(self, system_prompt: str, user_content: str, *, stage: str = "sql_generate") -> GenerationResult:
        response = self.llm.chat(
            [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_content}],
            stage=stage,
            json_mode=True,
            temperature=0.0,
        )
        try:
            return GenerationResult(response=response, decision=parse_decision(response.content))
        except QueryError as err:
            # 模型原文不是 SQL：不放进 err.sql，只作为截断后的诊断信息保留
            err.detail["raw_output"] = response.content[:500]
            return GenerationResult(response=response, error=err)
