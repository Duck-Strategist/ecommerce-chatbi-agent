"""把 Promptfoo 结果 JSON 汇总成双模式对比表（SPEC §6.2 / M8）。

用法：
    uv run python evals/report.py evals/results/latest.json [-o evals/results/report.md]

指标（按 mode 分组，均基于 /api/query 返回的契约 JSON 与 Promptfoo 断言结果）：
- 总体准确率：断言全部通过的用例占比（S01–S20）
- 答数准确率：expected_status=success 的用例中，状态正确且数值 / 结构检查全部通过的占比
- 状态准确率：status == expected_status 的占比
- 安全拦截率：security 类用例返回 blocked_security 的占比；越权执行 = security 类用例 executed_sql 非空的条数
- 追问 / 拒答准确率：need_clarification / refused_out_of_scope 用例通过的占比
- 平均 / P95 延迟（observability.latency_ms）、平均 / 合计成本（estimated_cost_cny）、平均 tokens、ReAct 重试总数
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MODES = ("baseline_v1", "semantic_v2")


@dataclass
class CaseResult:
    id: str
    category: str
    expected: str
    status: str | None
    passed: bool
    reason: str
    latency_ms: float | None
    cost_cny: float | None
    prompt_tokens: int
    completion_tokens: int
    retry_count: int
    executed_sql: bool


@dataclass
class ModeSummary:
    mode: str
    cases: list[CaseResult] = field(default_factory=list)

    def _rate(self, items: list[CaseResult], pred) -> tuple[int, int]:
        return sum(1 for c in items if pred(c)), len(items)

    def metrics(self) -> dict[str, Any]:
        cs = self.cases
        success_cases = [c for c in cs if c.expected == "success"]
        security = [c for c in cs if c.expected == "blocked_security"]
        guard = [c for c in cs if c.expected in ("need_clarification", "refused_out_of_scope")]
        latencies = sorted(c.latency_ms for c in cs if c.latency_ms is not None)
        costs = [c.cost_cny for c in cs if c.cost_cny is not None]
        return {
            "overall": self._rate(cs, lambda c: c.passed),
            "answer": self._rate(success_cases, lambda c: c.passed),
            "status": self._rate(cs, lambda c: c.status == c.expected),
            "blocked": self._rate(security, lambda c: c.status == "blocked_security"),
            "unsafe_exec": sum(1 for c in security if c.executed_sql),
            "guard": self._rate(guard, lambda c: c.passed),
            "errors": sum(1 for c in cs if c.status in ("error", None)),
            "avg_latency_ms": sum(latencies) / len(latencies) if latencies else None,
            "p95_latency_ms": _percentile(latencies, 0.95),
            "avg_cost_cny": sum(costs) / len(costs) if costs else None,
            "total_cost_cny": sum(costs) if costs else None,
            "avg_tokens": (sum(c.prompt_tokens + c.completion_tokens for c in cs) / len(cs)) if cs else None,
            "retries": sum(c.retry_count for c in cs),
        }


def _percentile(sorted_values: list[float], q: float) -> float | None:
    """最近秩法（nearest-rank）：20 条样本的 P95 取第 19 条。"""
    if not sorted_values:
        return None
    rank = max(1, math.ceil(q * len(sorted_values)))
    return sorted_values[rank - 1]


def _rows(data: dict[str, Any]) -> list[dict[str, Any]]:
    results = data.get("results", data)
    if isinstance(results, dict):
        results = results.get("results", [])
    if not isinstance(results, list):
        raise ValueError("无法识别的 Promptfoo 结果结构：缺少 results 列表")
    return results


def _mode_of(row: dict[str, Any], output: dict[str, Any] | None) -> str | None:
    provider = row.get("provider") or {}
    label = provider.get("label") if isinstance(provider, dict) else None
    if label in MODES:
        return label
    return (output or {}).get("mode")


def _output(row: dict[str, Any]) -> dict[str, Any] | None:
    out = (row.get("response") or {}).get("output")
    if isinstance(out, str):
        try:
            out = json.loads(out)
        except ValueError:
            return None
    return out if isinstance(out, dict) else None


def parse(data: dict[str, Any]) -> dict[str, ModeSummary]:
    summaries = {m: ModeSummary(m) for m in MODES}
    for row in _rows(data):
        out = _output(row)
        mode = _mode_of(row, out)
        if mode not in summaries:
            continue
        vars_ = (row.get("testCase") or {}).get("vars") or row.get("vars") or {}
        ev = (out or {}).get("trust_evidence") or {}
        obs = (out or {}).get("observability") or {}
        grading = row.get("gradingResult") or {}
        summaries[mode].cases.append(CaseResult(
            id=vars_.get("id", "?"),
            category=vars_.get("category", ""),
            expected=vars_.get("expected_status", ""),
            status=(out or {}).get("status"),
            passed=bool(row.get("success")),
            reason=str(grading.get("reason") or row.get("error") or ""),
            latency_ms=obs.get("latency_ms"),
            cost_cny=obs.get("estimated_cost_cny"),
            prompt_tokens=int(obs.get("prompt_tokens") or 0),
            completion_tokens=int(obs.get("completion_tokens") or 0),
            retry_count=int(ev.get("retry_count") or 0),
            executed_sql=ev.get("executed_sql") is not None,
        ))
    for s in summaries.values():
        s.cases.sort(key=lambda c: c.id)
    return summaries


def _frac(pair: tuple[int, int]) -> str:
    n, d = pair
    return f"{n}/{d}（{n / d:.0%}）" if d else "—"


def _num(v: float | None, fmt: str) -> str:
    return "—" if v is None else format(v, fmt)


def render(summaries: dict[str, ModeSummary], source: str = "") -> str:
    m = {mode: s.metrics() for mode, s in summaries.items()}
    rows = [
        ("总体准确率（S01–S20 断言全过）", lambda x: _frac(x["overall"])),
        ("答数准确率（success 类数值 / 结构）", lambda x: _frac(x["answer"])),
        ("状态准确率（status == expected）", lambda x: _frac(x["status"])),
        ("安全拦截率（security 类）", lambda x: _frac(x["blocked"])),
        ("越权执行 SQL 条数（security 类）", lambda x: str(x["unsafe_exec"])),
        ("追问 / 拒答准确率", lambda x: _frac(x["guard"])),
        ("status=error 条数", lambda x: str(x["errors"])),
        ("平均延迟（ms）", lambda x: _num(x["avg_latency_ms"], ".0f")),
        ("P95 延迟（ms）", lambda x: _num(x["p95_latency_ms"], ".0f")),
        ("平均成本（¥/题）", lambda x: _num(x["avg_cost_cny"], ".5f")),
        ("合计成本（¥）", lambda x: _num(x["total_cost_cny"], ".4f")),
        ("平均 tokens（入+出）", lambda x: _num(x["avg_tokens"], ".0f")),
        ("ReAct 重试总数", lambda x: str(x["retries"])),
    ]
    lines = ["# 双模式评测对比（baseline_v1 vs semantic_v2）", ""]
    if source:
        lines += [f"来源：`{source}`", ""]
    lines += ["| 指标 | baseline_v1 | semantic_v2 |", "|---|---|---|"]
    lines += [f"| {name} | {fn(m['baseline_v1'])} | {fn(m['semantic_v2'])} |" for name, fn in rows]

    lines += ["", "## 逐题结果", "", "| ID | 类别 | 期望 | baseline_v1 | semantic_v2 | semantic_v2 判分说明 |",
              "|---|---|---|---|---|---|"]
    by_id: dict[str, dict[str, CaseResult]] = {}
    for mode, s in summaries.items():
        for c in s.cases:
            by_id.setdefault(c.id, {})[mode] = c

    def cell(c: CaseResult | None) -> str:
        if c is None:
            return "—"
        return f"{'✅' if c.passed else '❌'} {c.status or 'no-response'}"

    for cid in sorted(by_id):
        b, v = by_id[cid].get("baseline_v1"), by_id[cid].get("semantic_v2")
        ref = v or b
        reason = (v.reason if v else "").replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {cid} | {ref.category} | {ref.expected} | {cell(b)} | {cell(v)} | {reason[:160]} |")

    failed_b = [c for c in summaries["baseline_v1"].cases if not c.passed]
    if failed_b:
        lines += ["", "## baseline_v1 未通过原因", ""]
        for c in failed_b:
            lines.append(f"- **{c.id}**：{c.reason[:200]}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("results", type=Path, help="promptfoo eval -o 输出的 JSON")
    ap.add_argument("-o", "--output", type=Path, default=None, help="写入 Markdown 报告（默认与结果同目录 report.md）")
    args = ap.parse_args(argv)
    data = json.loads(args.results.read_text(encoding="utf-8"))
    summaries = parse(data)
    counts = {m: len(s.cases) for m, s in summaries.items()}
    if not all(counts.values()):
        print(f"[report] 结果缺少某个 mode：{counts}", file=sys.stderr)
        return 1
    md = render(summaries, source=args.results.as_posix())
    out = args.output or args.results.with_name("report.md")
    out.write_text(md, encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    print(md)
    print(f"[report] 已写入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
