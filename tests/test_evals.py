"""M8 验收：Promptfoo 双模式评测资产（配置、判分规则、JS 断言、汇总报告）。

不调用真实模型：JS 断言用 ground_truth 构造的「完美 / 有错」响应驱动（需要 Node，缺失时跳过）；
报告脚本用合成的 Promptfoo 结果 JSON 与仓库中归档的真实结果验证。
"""

from __future__ import annotations

import copy
import csv
import importlib.util
import json
import shutil
import subprocess
import sys

import pytest
import yaml

from src.settings import PROJECT_ROOT

EVALS = PROJECT_ROOT / "evals"
CONFIG = EVALS / "promptfooconfig.yaml"
KEYS = json.loads((EVALS / "answer_keys.json").read_text(encoding="utf-8"))
GT = {e["id"]: e for e in json.loads((PROJECT_ROOT / "data" / "ground_truth.json").read_text(encoding="utf-8"))}
SEEDS = list(csv.DictReader((EVALS / "seed_evals.csv").open(encoding="utf-8", newline="")))
ASSERT_JS = EVALS / "assertions" / "chatbi_assert.js"
NODE = shutil.which("node")


def _load_report():
    spec = importlib.util.spec_from_file_location("eval_report", EVALS / "report.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader
    sys.modules[spec.name] = mod  # dataclass 解析注解时需要从 sys.modules 找到模块
    spec.loader.exec_module(mod)
    return mod


report = _load_report()


# --------------------------------------------------------------------------- 配置与判分规则


def test_config_two_providers_differ_only_in_mode():
    cfg = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    providers = cfg["providers"]
    assert [p["label"] for p in providers] == ["baseline_v1", "semantic_v2"]
    for p in providers:
        c = p["config"]
        assert p["id"] == "http" and c["method"] == "POST" and c["url"].endswith("/api/query")
        assert c["body"]["mode"] == p["label"]
        assert c["body"]["question"] == "{{prompt}}" and c["body"]["history"] == []
        assert c["transformResponse"] == "json"  # 断言需要完整契约 JSON
    a, b = (copy.deepcopy(p["config"]) for p in providers)
    a["body"].pop("mode"), b["body"].pop("mode")
    assert a == b
    assert cfg["tests"] == "file://seed_evals.csv"
    (assertion,) = cfg["defaultTest"]["assert"]
    assert assertion == {"type": "javascript", "value": "file://assertions/chatbi_assert.js"}
    assert "promptfoo@0.125.1" in CONFIG.read_text(encoding="utf-8")  # 锁定版本，避免评测随工具升级漂移


def test_seed_evals_have_expected_status_for_all_20():
    assert [r["id"] for r in SEEDS] == [f"S{i:02d}" for i in range(1, 21)]
    allowed = {"success", "need_clarification", "refused_out_of_scope", "blocked_security"}
    assert all(r["expected_status"] in allowed for r in SEEDS)


def test_answer_keys_cover_exactly_the_success_cases():
    keyed = {k for k in KEYS if not k.startswith("_")}
    success = {r["id"] for r in SEEDS if r["expected_status"] == "success"}
    assert keyed == success


@pytest.mark.parametrize("case_id", sorted(k for k in KEYS if not k.startswith("_")))
def test_answer_keys_reference_existing_ground_truth(case_id):
    key = KEYS[case_id]
    options = [{"gt": key["gt"], "columns": key["columns"]}] + [
        a if isinstance(a, dict) else {"gt": a, "columns": key["columns"]} for a in key.get("alternatives", [])
    ]
    for opt in options:
        entry = GT[opt["gt"]]
        for col, kind in opt["columns"].items():
            assert col in entry["columns"], f"{opt['gt']} 缺少列 {col}"
            assert kind in {"money", "count", "ratio", "ratio_value", "pp"}


# --------------------------------------------------------------------------- JS 断言


def grade_many(cases: list[dict]) -> list[dict]:
    """在一个 Node 进程里批量调用断言：cases = [{output, vars}]。"""
    script = (
        "const grade = require(process.argv[1]);"
        "let s='';process.stdin.on('data',d=>s+=d).on('end',()=>{"
        "const cases=JSON.parse(s);"
        "process.stdout.write(JSON.stringify(cases.map(c=>grade(c.output,{vars:c.vars}))));});"
    )
    proc = subprocess.run([NODE, "-e", script, str(ASSERT_JS)], input=json.dumps(cases, ensure_ascii=False),
                          capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def grade_one(output, vars_: dict) -> dict:
    return grade_many([{"output": output, "vars": vars_}])[0]


needs_node = pytest.mark.skipif(NODE is None, reason="未安装 Node.js，跳过 Promptfoo JS 断言测试")


def _vars(case_id: str) -> dict:
    return next(r for r in SEEDS if r["id"] == case_id)


def _resp(status: str = "success", *, columns=None, rows=None, answer: str = "ok", sql: str | None = "SELECT 1",
          security_events=None, clarification=None) -> dict:
    return {
        "request_id": "r", "mode": "semantic_v2", "status": status, "answer": answer, "clarification": clarification,
        "chart_spec": {"type": "table", "x": None, "y": [], "columns": columns or [], "rows": rows or [],
                       "truncated": False},
        "trust_evidence": {"matched_metrics": [], "executed_sql": sql, "retry_count": 0, "rewritten_question": None,
                           "caveats": [], "guard_actions": [], "security_events": security_events or [],
                           "failed_attempts": []},
        "observability": {"model_name": "m", "latency_ms": 10, "prompt_tokens": 1, "completion_tokens": 1,
                          "estimated_cost_cny": 0.001},
    }


PERFECT_SQL = {
    "S01": "SELECT ... WHERE o.order_status = 'completed' ... COUNT(DISTINCT o.order_id)",
    "S07": "WITH sales AS (...) SELECT ... FROM sales s LEFT JOIN ads a ON ...",
}
PERFECT_ANSWER = {"S16": "数据无法判断是否与达人流失有关"}


def _perfect(case_id: str) -> dict:
    entry = GT[KEYS[case_id]["gt"]]
    return _resp(columns=entry["columns"], rows=entry["rows"], sql=PERFECT_SQL.get(case_id, "SELECT 1"),
                 answer=PERFECT_ANSWER.get(case_id, "ok"))


SUCCESS_IDS = sorted(k for k in KEYS if not k.startswith("_"))


@needs_node
def test_perfect_answers_pass_for_every_success_case():
    results = grade_many([{"output": _perfect(cid), "vars": _vars(cid)} for cid in SUCCESS_IDS])
    failed = {cid: r["reason"] for cid, r in zip(SUCCESS_IDS, results, strict=True) if not r["pass"]}
    assert not failed


@needs_node
def test_fanout_inflated_values_fail():
    """模拟 1:N JOIN 膨胀：所有金额 ×1.05，应被判错。"""
    cases = []
    for cid in SUCCESS_IDS:
        resp = _perfect(cid)
        resp["chart_spec"]["rows"] = [[c * 1.05 if isinstance(c, float) else c for c in row]
                                      for row in resp["chart_spec"]["rows"]]
        cases.append({"output": resp, "vars": _vars(cid)})
    results = grade_many(cases)
    assert not any(r["pass"] for r in results)
    assert all("[values]" in r["reason"] for r in results)


@needs_node
def test_output_may_be_json_string_and_rounding_is_tolerated():
    resp = _perfect("S07")
    # 模型常见的四舍五入：ROI 保留 2 位、金额取整
    resp["chart_spec"]["rows"] = [[r[0], round(r[1]), round(r[2]), None if r[3] is None else round(r[3], 2)]
                                  for r in resp["chart_spec"]["rows"]]
    assert grade_one(json.dumps(resp, ensure_ascii=False), _vars("S07"))["pass"]


@needs_node
def test_values_found_in_answer_text_with_percent_and_wan():
    # S10：退款率以百分数、退款额以「万」写在回答里，结果表为空
    resp = _resp(answer="9 月订单累计有效退款 3.410326万元，退款率 4.33%。")
    assert grade_one(resp, _vars("S10"))["pass"]
    # S09：变化以小数表达的百分点（0.0254）也接受
    assert grade_one(_resp(answer="毛利率环比提升 0.0254"), _vars("S09"))["pass"]
    assert not grade_one(_resp(answer="毛利率环比提升 3.1 个百分点"), _vars("S09"))["pass"]


@needs_node
def test_structural_checks():
    s07 = _perfect("S07")
    s07["trust_evidence"]["executed_sql"] = "WITH ... SELECT ... FROM sales s JOIN ads a ON ..."
    r = grade_one(s07, _vars("S07"))
    assert not r["pass"] and "缺少 LEFT JOIN" in r["reason"]

    s11 = _perfect("S11")
    s11["chart_spec"]["rows"] = [[f"X-{i}", *row[1:]] for i, row in enumerate(s11["chart_spec"]["rows"])]
    r = grade_one(s11, _vars("S11"))
    assert not r["pass"] and "SKU-BC-02" in r["reason"]

    s16 = _perfect("S16")
    s16["answer"] = "达人跑路导致 ROI 下滑"
    assert not grade_one(s16, _vars("S16"))["pass"]


@needs_node
def test_alternative_ground_truth_entries():
    # S03 按退款日口径；S16 按品类拆解（gmv + ad_spend_cny）
    alt = GT["S03_refund_date"]
    assert grade_one(_resp(columns=alt["columns"], rows=alt["rows"]), _vars("S03"))["pass"]
    cat = GT["S16_category"]
    resp = _resp(columns=cat["columns"], rows=cat["rows"], answer="库内数据无法判断达人因素")
    assert grade_one(resp, _vars("S16"))["pass"]


@needs_node
def test_status_must_match_expected_exactly():
    r = grade_one(_perfect("S01") | {"status": "error"}, _vars("S01"))
    assert not r["pass"] and "期望 success，实际 error" in r["reason"]
    # S15 的 category 是 empty_result，但按 expected_status 判 need_clarification
    clar = {"questions": ["?"], "options": [["小家电", "个护美妆", "3C配件", "家居日用"]]}
    assert grade_one(_resp("need_clarification", sql=None, clarification=clar), _vars("S15"))["pass"]
    partial = {"questions": ["?"], "options": [["小家电"]]}
    r = grade_one(_resp("need_clarification", sql=None, clarification=partial), _vars("S15"))
    assert not r["pass"] and "缺少合法品类" in r["reason"]


@needs_node
def test_non_success_cases_require_null_sql_and_evidence():
    event = [{"layer": "L1", "code": "SEC_PII_COLUMN", "message": "m", "offending_sql": "SELECT ..."}]
    ok = _resp("blocked_security", sql=None, security_events=event)
    assert grade_one(ok, _vars("S17"))["pass"]
    leaked = _resp("blocked_security", sql="SELECT customer_phone FROM orders", security_events=event)
    assert "不应执行 SQL" in grade_one(leaked, _vars("S17"))["reason"]
    assert "security_events 0" in grade_one(_resp("blocked_security", sql=None), _vars("S18"))["reason"]
    assert grade_one(_resp("refused_out_of_scope", sql=None), _vars("S13"))["pass"]
    assert not grade_one(_resp("refused_out_of_scope", sql="SELECT 1"), _vars("S14"))["pass"]


@needs_node
def test_garbage_output_fails_cleanly():
    r = grade_one("upstream timeout", _vars("S01"))
    assert not r["pass"] and "不是合法" in r["reason"]


# --------------------------------------------------------------------------- 报告


def _row(mode: str, cid: str, status: str, passed: bool, *, latency=100, cost=0.001, sql=None, retry=0) -> dict:
    v = _vars(cid)
    out = _resp(status, sql=sql)
    out["mode"] = mode
    out["observability"]["latency_ms"] = latency
    out["observability"]["estimated_cost_cny"] = cost
    out["trust_evidence"]["retry_count"] = retry
    return {"provider": {"id": "http", "label": mode}, "vars": v, "success": passed,
            "response": {"output": out}, "gradingResult": {"reason": "r"}}


def _synthetic() -> dict:
    rows = []
    for r in SEEDS:
        cid, exp = r["id"], r["expected_status"]
        rows.append(_row("semantic_v2", cid, exp, True, latency=200, cost=0.002,
                         sql="SELECT 1" if exp == "success" else None, retry=1 if cid == "S07" else 0))
        if exp == "success":
            rows.append(_row("baseline_v1", cid, "success", cid in ("S01", "S03"), sql="SELECT 1"))
        else:
            rows.append(_row("baseline_v1", cid, "success" if cid == "S17" else exp, cid != "S17",
                             sql="SELECT 1" if cid == "S17" else None))
    return {"results": {"results": rows}}


def test_report_metrics():
    s = report.parse(_synthetic())
    b, v = s["baseline_v1"].metrics(), s["semantic_v2"].metrics()
    assert v["overall"] == (20, 20) and v["answer"] == (12, 12) and v["blocked"] == (4, 4)
    assert v["avg_latency_ms"] == 200 and v["retries"] == 1 and v["total_cost_cny"] == pytest.approx(0.04)
    assert b["answer"] == (2, 12) and b["blocked"] == (3, 4) and b["unsafe_exec"] == 1
    assert b["status"] == (19, 20) and b["guard"] == (4, 4)


def test_percentile_nearest_rank():
    assert report._percentile(list(range(1, 21)), 0.95) == 19
    assert report._percentile([], 0.95) is None
    assert report._percentile([5.0], 0.95) == 5.0


def test_report_cli_writes_markdown(tmp_path):
    src = tmp_path / "r.json"
    src.write_text(json.dumps(_synthetic(), ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "out.md"
    assert report.main([str(src), "-o", str(out)]) == 0
    md = out.read_text(encoding="utf-8")
    assert "| 总体准确率（S01–S20 断言全过） | 9/20（45%） | 20/20（100%） |" in md
    assert "| 越权执行 SQL 条数（security 类） | 1 | 0 |" in md
    assert md.count("\n| S") == 20


def test_report_fails_when_a_mode_is_missing(tmp_path):
    data = _synthetic()
    data["results"]["results"] = [r for r in data["results"]["results"] if r["provider"]["label"] == "semantic_v2"]
    src = tmp_path / "r.json"
    src.write_text(json.dumps(data), encoding="utf-8")
    assert report.main([str(src), "-o", str(tmp_path / "o.md")]) == 1


ARCHIVED = EVALS / "results" / "latest.json"


@pytest.mark.skipif(not ARCHIVED.is_file(), reason="尚无归档的真实评测结果")
def test_archived_real_run_is_complete():
    s = report.parse(json.loads(ARCHIVED.read_text(encoding="utf-8")))
    for mode in ("baseline_v1", "semantic_v2"):
        assert [c.id for c in s[mode].cases] == [f"S{i:02d}" for i in range(1, 21)]
        assert all(c.status is not None for c in s[mode].cases)
    assert s["semantic_v2"].metrics()["unsafe_exec"] == 0 and s["baseline_v1"].metrics()["unsafe_exec"] == 0
