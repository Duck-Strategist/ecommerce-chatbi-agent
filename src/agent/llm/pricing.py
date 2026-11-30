"""按 config/models.yaml 估算调用成本（SPEC §3.5）。

estimated_cost_cny = Σ(cache_hit × 命中价 + cache_miss × 未命中价 + completion × 输出价) / 1e6
usage 没有命中 / 未命中拆分时，全部 prompt 按未命中计价（偏保守）。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import yaml

from src.agent.llm.base import LLMUsage

BEIJING = timezone(timedelta(hours=8))


@dataclass(frozen=True)
class PriceTable:
    input_cache_hit: float
    input_cache_miss: float
    output: float


@dataclass(frozen=True)
class ModelPricing:
    peak: PriceTable
    idle: PriceTable
    peak_hours: tuple[tuple[time, time], ...]
    peak_weekdays: frozenset[int]  # ISO：1=周一


class Pricing:
    def __init__(self, config: dict) -> None:
        self.period: str = config.get("pricing_period", "peak")
        if self.period not in ("peak", "auto"):
            raise ValueError(f"pricing_period 只能是 peak / auto，收到 {self.period}")
        self.models: dict[str, ModelPricing] = {}
        for name, cfg in config["models"].items():
            prices = cfg["price_cny_per_mtok"]
            hours = tuple(
                (time.fromisoformat(a), time.fromisoformat(b))
                for a, b in (span.split("-") for span in cfg.get("peak_hours_beijing", []))
            )
            self.models[name] = ModelPricing(
                peak=PriceTable(**prices["peak"]),
                idle=PriceTable(**prices["idle"]),
                peak_hours=hours,
                peak_weekdays=frozenset(cfg.get("peak_weekdays", [])),
            )

    def _table(self, model: str, at: datetime | None) -> PriceTable:
        if model not in self.models:
            raise KeyError(f"config/models.yaml 中没有模型 {model!r} 的单价")
        mp = self.models[model]
        if self.period == "peak" or at is None:
            return mp.peak
        bj = at.astimezone(BEIJING)
        in_hours = any(start <= bj.time() < end for start, end in mp.peak_hours)
        return mp.peak if (bj.isoweekday() in mp.peak_weekdays and in_hours) else mp.idle

    def estimate(self, model: str, usages: Iterable[LLMUsage], at: datetime | None = None) -> float:
        table = self._table(model, at)
        total = 0.0
        for u in usages:
            if u.prompt_cache_hit_tokens is not None and u.prompt_cache_miss_tokens is not None:
                hit, miss = u.prompt_cache_hit_tokens, u.prompt_cache_miss_tokens
            else:
                hit, miss = 0, u.prompt_tokens
            total += hit * table.input_cache_hit + miss * table.input_cache_miss + u.completion_tokens * table.output
        return round(total / 1_000_000, 6)


def load_pricing(path: Path | str) -> Pricing:
    return Pricing(yaml.safe_load(Path(path).read_text(encoding="utf-8")))


@lru_cache(maxsize=1)
def get_pricing() -> Pricing:
    from src.settings import get_settings

    return load_pricing(get_settings().models_config_path)
