"""双模式配置（SPEC §3.1）：两种 mode 共用同一套代码，差别只由 ModeProfile 决定。

安全不在 ModeProfile 中：QueryService 对两种模式同等执行 L1–L5，任何配置都关不掉。
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from src.settings import Mode

PROMPT_DIR = Path(__file__).resolve().parent / "prompts"


@dataclass(frozen=True)
class ModeProfile:
    name: Mode
    inject_semantic_layer: bool   # 注入命中指标口径 + sql_guardrails
    enable_router: bool           # 歧义追问 / 超纲拒答 / 实体校验 / 问题改写
    max_sql_retries: int          # ReAct 修正次数上限
    sql_prompt: str               # prompts/ 下的 SQL 生成模板
    summarize_with_caveats: bool  # 回答中披露口径


PROFILES: dict[str, ModeProfile] = {
    "baseline_v1": ModeProfile("baseline_v1", False, False, 0, "baseline_sql.md", False),
    "semantic_v2": ModeProfile("semantic_v2", True, True, 2, "v2_sql.md", True),
}


def get_profile(mode: str) -> ModeProfile:
    try:
        return PROFILES[mode]
    except KeyError:
        raise ValueError(f"未知 mode：{mode}（可选 {', '.join(PROFILES)}）") from None


@lru_cache(maxsize=None)
def load_prompt(name: str) -> str:
    return (PROMPT_DIR / name).read_text(encoding="utf-8")
