"""确定性 Mock LLM：pytest / CI 使用，不访问网络（SPEC §3.5）。

用法：传入一个 `responder(stage, messages) -> str`，或按阶段给出固定回复字典。
每次调用都记录在 `calls` 中，便于断言调用次数与阶段。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from src.agent.llm.base import LLMError, LLMResponse, LLMUsage

Responder = Callable[[str, list[dict[str, str]]], str]


@dataclass
class MockCall:
    stage: str
    messages: list[dict[str, str]]
    json_mode: bool


@dataclass
class MockLLMClient:
    responder: Responder | dict[str, str | Exception]
    model_name: str = "mock"
    calls: list[MockCall] = field(default_factory=list)

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        stage: str,
        json_mode: bool = False,
        temperature: float = 0.0,
    ) -> LLMResponse:
        self.calls.append(MockCall(stage, messages, json_mode))
        if callable(self.responder):
            content = self.responder(stage, messages)
        else:
            if stage not in self.responder:
                raise LLMError(f"MockLLMClient 未配置阶段 {stage!r} 的回复")
            content = self.responder[stage]
        if isinstance(content, Exception):
            raise content
        prompt_chars = sum(len(m["content"]) for m in messages)
        return LLMResponse(
            content=content,
            usage=LLMUsage(prompt_tokens=max(1, prompt_chars // 4), completion_tokens=max(1, len(content) // 4)),
            model=self.model_name,
            latency_ms=1.0,
            finish_reason="stop",
        )

    def stages(self) -> list[str]:
        return [c.stage for c in self.calls]
