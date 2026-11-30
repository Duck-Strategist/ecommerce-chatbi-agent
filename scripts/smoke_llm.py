"""真实 LLM 冒烟测试（M5 验收）：确认 deepseek-flash 关闭思考模式生效，并跑通 1 次 baseline_v1 问数。

用法（先在 .env 中填写 CHATBI_LLM_API_KEY）：
    uv run python scripts/smoke_llm.py

输出不包含 API Key。会产生 2–3 次真实调用（约几分钱以内）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import openai  # noqa: E402

from src.agent.llm.base import LLMError  # noqa: E402
from src.agent.llm.client import build_default_client  # noqa: E402
from src.agent.pipeline import Pipeline  # noqa: E402
from src.api.schemas import QueryRequest  # noqa: E402
from src.mcp_server.query_service import QueryService  # noqa: E402
from src.settings import get_settings  # noqa: E402

QUESTION = "2026年10月各渠道的 GMV 和已完成订单量分别是多少？按 GMV 降序排。"


def check_thinking_disabled() -> None:
    s = get_settings()
    client = openai.OpenAI(base_url=s.llm_base_url, api_key=s.llm_api_key.get_secret_value(), timeout=s.llm_timeout_s)
    resp = client.chat.completions.create(
        model=s.llm_model,
        messages=[{"role": "user", "content": "只回答一个字：好"}],
        max_tokens=16,
        extra_body={"thinking": {"type": "disabled"}},
    )
    msg = resp.choices[0].message
    reasoning = getattr(msg, "reasoning_content", None) or (msg.model_extra or {}).get("reasoning_content")
    details = getattr(resp.usage, "completion_tokens_details", None)
    reasoning_tokens = getattr(details, "reasoning_tokens", None) if details else None
    print("[1] thinking=disabled 检查")
    print(f"    model={resp.model} content={msg.content!r}")
    print(f"    reasoning_content={'<有>' if reasoning else None} reasoning_tokens={reasoning_tokens}")
    print(f"    usage={resp.usage.model_dump() if resp.usage else None}")
    if reasoning:
        print("    ⚠ 返回了思维链：thinking 参数可能未生效")


def run_pipeline() -> int:
    pipeline = Pipeline(build_default_client(), QueryService())
    resp = pipeline.run(QueryRequest(question=QUESTION, mode="baseline_v1"))
    print("[2] baseline_v1 端到端")
    print(f"    status={resp.status}")
    print(f"    executed_sql={resp.trust_evidence.executed_sql}")
    print(f"    failed_attempts={[a.model_dump() for a in resp.trust_evidence.failed_attempts]}")
    print(f"    answer={resp.answer}")
    print(f"    chart={resp.chart_spec.type} rows={len(resp.chart_spec.rows)}")
    print(f"    observability={json.dumps(resp.observability.model_dump(), ensure_ascii=False)}")
    return 0 if resp.status == "success" else 1


def main() -> int:
    key = get_settings().llm_api_key
    if key is None or not key.get_secret_value().strip():
        print("未配置 CHATBI_LLM_API_KEY：请复制 .env.example 为 .env 并填写 Key 后重试。")
        return 2
    try:
        check_thinking_disabled()
        return run_pipeline()
    except (LLMError, openai.OpenAIError) as exc:
        print(f"LLM 调用失败：{type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
