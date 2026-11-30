"""OpenAI 兼容 Chat Completions 客户端（默认对接 DeepSeek `deepseek-flash`）。

DeepSeek 文档要点（2026-11-29 核对 https://api-docs.deepseek.com/zh-cn/guides/thinking_mode）：
- 思考模式默认开启；关闭需在请求体顶层传 `thinking: {"type": "disabled"}`，OpenAI SDK 须经 `extra_body`；
- 思考模式下 temperature 不生效（不报错）；
- JSON 模式 `response_format={"type": "json_object"}` 要求 prompt 含 "json" 字样与示例，
  且可能返回空白 content —— 这里统一视为失败交给上层处理；
- usage 额外提供 `prompt_cache_hit_tokens` / `prompt_cache_miss_tokens`。
"""

from __future__ import annotations

import time
from typing import Any

import httpx
import openai

from src.agent.llm.base import LLMError, LLMResponse, LLMUsage


def _usage_from(raw: Any) -> LLMUsage:
    if raw is None:
        return LLMUsage()
    extra = getattr(raw, "model_extra", None) or {}

    def pick(name: str) -> int | None:
        value = getattr(raw, name, None)
        if value is None:
            value = extra.get(name)
        return int(value) if value is not None else None

    return LLMUsage(
        prompt_tokens=int(getattr(raw, "prompt_tokens", 0) or 0),
        completion_tokens=int(getattr(raw, "completion_tokens", 0) or 0),
        prompt_cache_hit_tokens=pick("prompt_cache_hit_tokens"),
        prompt_cache_miss_tokens=pick("prompt_cache_miss_tokens"),
    )


class OpenAICompatibleClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_s: float = 60.0,
        max_tokens: int = 2_048,
        thinking: bool = False,
        http_client: httpx.Client | None = None,
    ) -> None:
        if not api_key:
            raise LLMError("未配置 LLM API Key（环境变量 CHATBI_LLM_API_KEY）")
        self.model_name = model
        self._max_tokens = max_tokens
        self._thinking = thinking
        self._client = openai.OpenAI(
            base_url=base_url, api_key=api_key, timeout=timeout_s, max_retries=1, http_client=http_client
        )

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        stage: str,
        json_mode: bool = False,
        temperature: float = 0.0,
    ) -> LLMResponse:
        kwargs: dict[str, Any] = {
            "model": self.model_name,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": self._max_tokens,
            "extra_body": {"thinking": {"type": "enabled" if self._thinking else "disabled"}},
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}

        start = time.monotonic()
        try:
            resp = self._client.chat.completions.create(**kwargs)
        except openai.APIError as exc:
            raise LLMError(f"LLM 调用失败（{stage}）：{type(exc).__name__}: {exc}") from exc
        latency_ms = (time.monotonic() - start) * 1000

        if not resp.choices:
            raise LLMError(f"LLM 返回为空（{stage}）")
        choice = resp.choices[0]
        content = (choice.message.content or "").strip()
        if not content:
            raise LLMError(f"LLM 返回空内容（{stage}，finish_reason={choice.finish_reason}）")
        return LLMResponse(
            content=content,
            usage=_usage_from(resp.usage),
            model=resp.model or self.model_name,
            latency_ms=latency_ms,
            finish_reason=choice.finish_reason,
        )


def build_default_client() -> OpenAICompatibleClient:
    """按配置构建真实客户端；未配置 Key 时抛 LLMError（由 API 层转成结构化错误）。"""
    from src.settings import get_settings

    s = get_settings()
    return OpenAICompatibleClient(
        base_url=s.llm_base_url,
        api_key=s.llm_api_key.get_secret_value() if s.llm_api_key else "",
        model=s.llm_model,
        timeout_s=s.llm_timeout_s,
        max_tokens=s.llm_max_tokens,
        thinking=s.llm_thinking,
    )
