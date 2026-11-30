"""LLM 客户端抽象：管线只依赖本协议，真实客户端与 Mock 可互换（SPEC §3.5）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class LLMUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    # DeepSeek 扩展字段：prompt_tokens = cache_hit + cache_miss；拿不到拆分时为 None，计价按全部未命中
    prompt_cache_hit_tokens: int | None = None
    prompt_cache_miss_tokens: int | None = None


@dataclass(frozen=True)
class LLMResponse:
    content: str
    usage: LLMUsage
    model: str
    latency_ms: float
    finish_reason: str | None = None


class LLMError(RuntimeError):
    """调用模型失败（网络、鉴权、限流、超时、空响应等）。管线将其映射为 status=error。"""


class LLMClient(Protocol):
    model_name: str

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        stage: str,
        json_mode: bool = False,
        temperature: float = 0.0,
    ) -> LLMResponse: ...
