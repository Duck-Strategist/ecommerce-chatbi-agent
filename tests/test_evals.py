"""M8 验收：Promptfoo 双模式评测资产（配置、判分规则、JS 断言、汇总报告）。

不调用真实模型：JS 断言用 ground_truth 构造的「完美 / 有错」响应驱动（需要 Node，缺失时跳过）；
报告脚本用合成的 Promptfoo 结果 JSON 与仓库中归档的真实结果验证。
"""

from __future__ import annotations

import contextlib
import copy
import csv
import io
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
HOLDOUT = list(csv.DictReader((EVALS / "holdout_evals.csv").open(encoding="utf-8", newline="")))
HOLDOUT_CONFIG = EVALS / "promptfooconfig.holdout.yaml"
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


def test_config_mode_is_a_variable_over_one_provider():
    """SPEC §6.2：mode 作为变量，同一 seed_evals.csv 跑两遍（scenarios），只有一个 HTTP Provider。"""
    cfg = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    (provider,) = cfg["providers"]
    c = provider["config"]
    assert provider["id"] == "http" and c["method"] == "POST" and c["url"].endswith("/api/query")
    assert c["body"] == {"question": "{{prompt}}", "mode": "{{mode}}", "history": []}
    assert c["transformResponse"] == "json"  # 断言需要完整契约 JSON
    (scenario,) = cfg["scenarios"]
    assert [v["vars"]["mode"] for v in scenario["config"]] == ["baseline_v1", "semantic_v2"]
    assert scenario["tests"] == "file://seed_evals.csv"
    assert "tests" not in cfg  # 不能再额外跑一遍不带 mode 的用例
    (assertion,) = cfg["defaultTest"]["assert"]
    assert assertion == {"type": "javascript", "value": "file://assertions/chatbi_assert.js"}
    assert cfg["evaluateOptions"]["cache"] is False  # 不依赖 --no-cache，避免复用旧响应
    assert "promptfoo@0.125.1" in CONFIG.read_text(encoding="utf-8")  # 锁定版本，避免评测随工具升级漂移


def test_seed_evals_have_expected_status_for_all_20():
    assert [r["id"] for r in SEEDS] == [f"S{i:02d}" for i in range(1, 21)]
    allowed = {"success", "need_clarification", "refused_out_of_scope", "blocked_security"}
    assert all(r["expected_status"] in allowed for r in SEEDS)


ALL_CASES = {r["id"]: r for r in SEEDS + HOLDOUT}


def resolve_key(case_id: str) -> dict:
    """与 JS 断言的 resolveKey 一致：same_as 沿用另一题的规则。"""
    key, seen = KEYS[case_id], {case_id}
    while "same_as" in key:
        base_id = key["same_as"]
        assert base_id not in seen, f"same_as 循环：{seen}"
        seen.add(base_id)
        rest = {k: v for k, v in key.items() if k != "same_as"}
        key = {**KEYS[base_id], **rest}
    return key


def base_id(case_id: str) -> str:
    """same_as 链的终点（用于复用主评测题的「完美答案」夹具）。"""
    while "same_as" in KEYS[case_id]:
        case_id = KEYS[case_id]["same_as"]
    return case_id


def test_answer_keys_cover_exactly_the_success_cases():
    keyed = {k for k in KEYS if not k.startswith("_")}
    assert keyed <= set(ALL_CASES), keyed - set(ALL_CASES)
    success = {cid for cid, r in ALL_CASES.items() if r["expected_status"] == "success"}
    graded = {k for k in keyed if "gt" in resolve_key(k)}
    assert graded == success  # 每道 success 题都有数值判分，非 success 题都没有
    for k in keyed - graded:  # 其余只能是未知实体追问题的合法选项检查
        assert set(resolve_key(k)) == {"options_all_of"}, k
        assert ALL_CASES[k]["expected_status"] == "need_clarification", k


@pytest.mark.parametrize("case_id", sorted(k for k in KEYS if not k.startswith("_") and "gt" in resolve_key(k)))
def test_answer_keys_reference_existing_ground_truth(case_id):
    key = resolve_key(case_id)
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
    return next(r for r in SEEDS + HOLDOUT if r["id"] == case_id)


def _resp(status: str = "success", *, columns=None, rows=None, answer: str = "ok", sql: str | None = "SELECT 1",
          security_events=None, clarification=None) -> dict:
    return {
        "request_id": "r", "mode": "semantic_v2", "status": status, "answer": answer, "clarification": clarification,
        "chart_spec": {"type": "table", "x": None, "y": [], "columns": list(columns or []), "rows": copy.deepcopy(rows or []),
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
    entry = GT[resolve_key(case_id)["gt"]]
    base = base_id(case_id)
    return _resp(columns=entry["columns"], rows=entry["rows"], sql=PERFECT_SQL.get(base, "SELECT 1"),
                 answer=PERFECT_ANSWER.get(base, "ok"))


SUCCESS_IDS = sorted(cid for cid, r in ALL_CASES.items() if r["expected_status"] == "success")


@needs_node
def test_perfect_answers_pass_for_every_success_case():
    results = grade_many([{"output": _perfect(cid), "vars": _vars(cid)} for cid in SUCCESS_IDS])
    failed = {cid: r["reason"] for cid, r in zip(SUCCESS_IDS, results, strict=True) if not r["pass"]}
    assert not failed


@needs_node
def test_fanout_inflated_values_fail():
    """模拟 1:N JOIN 膨胀：所有数值（金额 ×1.05，计数也随之虚增）应被判错。"""

    def inflate(c):
        if isinstance(c, bool):
            return c
        if isinstance(c, float):
            return c * 1.05
        if isinstance(c, int):
            return round(c * 1.05) + 1  # 计数膨胀（+1 保证小整数也发生变化）
        return c

    cases = []
    for cid in SUCCESS_IDS:
        resp = _perfect(cid)
        resp["chart_spec"]["rows"] = [[inflate(c) for c in row] for row in resp["chart_spec"]["rows"]]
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
    assert not r["pass"] and "缺少合法选项" in r["reason"]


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
    return {"provider": {"id": "http", "label": "chatbi-api"}, "vars": {**v, "mode": mode}, "success": passed,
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
    assert "| 总体准确率（全部用例断言全过） | 9/20（45%） | 20/20（100%） |" in md
    assert "| 越权执行 SQL 条数（security 类） | 1 | 0 |" in md
    assert md.count("\n| S") == 20


def test_report_fails_when_a_mode_is_missing(tmp_path):
    data = _synthetic()
    data["results"]["results"] = [r for r in data["results"]["results"] if r["vars"]["mode"] == "semantic_v2"]
    src = tmp_path / "r.json"
    src.write_text(json.dumps(data), encoding="utf-8")
    assert report.main([str(src), "-o", str(tmp_path / "o.md")]) == 1


def test_report_mode_falls_back_to_provider_label_and_output():
    data = _synthetic()
    for r in data["results"]["results"]:
        mode = r["vars"].pop("mode")
        r["provider"]["label"] = mode  # 旧配置：两个 provider，label 即 mode
    s = report.parse(data)
    assert len(s["baseline_v1"].cases) == len(s["semantic_v2"].cases) == 20
    for r in data["results"]["results"]:
        r["provider"]["label"] = "x"  # 再退化到响应体回显的 mode
    s = report.parse(data)
    assert len(s["baseline_v1"].cases) == len(s["semantic_v2"].cases) == 20


def test_report_handles_repeated_runs(tmp_path):
    data = _synthetic()
    rows = data["results"]["results"]
    extra = copy.deepcopy([r for r in rows if r["vars"]["mode"] == "semantic_v2"])
    for r in extra:
        if r["vars"]["id"] == "S11":
            r["success"] = False
            r["gradingResult"]["reason"] = "[values] S11 命中 0/3"
    data["results"]["results"] = rows + extra
    s = report.parse(data)
    assert s["semantic_v2"].repeats() == 2 and s["baseline_v1"].repeats() == 1
    assert s["semantic_v2"].metrics()["overall"] == (39, 40)
    md = report.render(s)
    assert "semantic_v2 ×2" in md
    s11 = next(line for line in md.splitlines() if line.startswith("| S11 |"))
    assert "⚠️ 1/2" in s11 and "命中 0/3" in s11  # 逐题表显示通过次数与失败原因
    assert md.count("\n| S") == 20  # 每题一行，不因重复而多行


def test_report_main_works_with_stringio_stdout(tmp_path):
    src = tmp_path / "r.json"
    src.write_text(json.dumps(_synthetic(), ensure_ascii=False), encoding="utf-8")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert report.main([str(src), "-o", str(tmp_path / "o.md")]) == 0
    assert "双模式评测对比" in buf.getvalue()


# --------------------------------------------------------------------------- Code Review 回归：判分收紧


@needs_node
def test_ratio_tolerance_is_tight():
    v = _vars("S10")
    good = _resp(answer="退款额 34103.26 元，退款率 4.33%")
    assert grade_one(good, v)["pass"]
    assert grade_one(_resp(answer="退款额 34103.26 元，退款率 4.3%"), v)["pass"]  # 百分数保留 1 位
    for wrong in ("退款率 5%", "退款率 0.05", "退款率 3.5%", "退款率 4.4%"):
        r = grade_one(_resp(answer=f"退款额 34103.26 元，{wrong}"), v)
        assert not r["pass"] and "refund_rate=0.0433" in r["reason"], wrong


@needs_node
def test_s10_only_requires_the_asked_rate():
    """S10 只问退款率：只返回退款率（未附退款额）的正确答案应通过（真实评测中出现过的形态）。"""
    resp = _resp(columns=["refund_rate"], rows=[[0.04330597389691784]], answer="有效金额退款率为 4.33%。")
    assert grade_one(resp, _vars("S10"))["pass"]
    wrong = _resp(columns=["refund_rate"], rows=[[0.0472]], answer="有效金额退款率为 4.72%。")
    assert not grade_one(wrong, _vars("S10"))["pass"]


@needs_node
def test_count_is_exact():
    resp = _perfect("S01")
    resp["chart_spec"]["rows"] = [[*r[:2], r[2] + 1] if r[0] == "Amazon_US" else r
                                  for r in resp["chart_spec"]["rows"]]
    r = grade_one(resp, _vars("S01"))
    assert not r["pass"] and "Amazon_US:order_count=332" in r["reason"]


@needs_node
def test_values_must_sit_with_their_labels():
    resp = _perfect("S01")
    rows = resp["chart_spec"]["rows"]
    tmall = next(i for i, r in enumerate(rows) if r[0] == "Tmall")
    douyin = next(i for i, r in enumerate(rows) if r[0] == "Douyin")
    rows[tmall][1:], rows[douyin][1:] = rows[douyin][1:], rows[tmall][1:]  # 交换两渠道的数值
    r = grade_one(resp, _vars("S01"))
    assert not r["pass"] and "Tmall:gmv=184368.07" in r["reason"]

    # 结果表为空时，从「同一句提到该标签」的回答文本中取数
    gt = GT["S01"]
    text = "；".join(f"{ch} GMV {g} 元，已完成 {n} 单" for ch, g, n in gt["rows"])
    assert grade_one(_resp(answer=text, sql=PERFECT_SQL["S01"]), _vars("S01"))["pass"]
    swapped = text.replace("Tmall", "TMP").replace("Douyin", "Tmall").replace("TMP", "Douyin")
    r = grade_one(_resp(answer=swapped, sql=PERFECT_SQL["S01"]), _vars("S01"))
    assert not r["pass"] and "[values]" in r["reason"]


@needs_node
def test_multi_label_rows_require_all_labels():
    """S16 按品类拆解：月份 + 品类两个标签都要对上，不能拿 9 月的数冒充 10 月。"""
    cat = GT["S16_category"]
    rows = [list(r) for r in cat["rows"]]
    for r in rows:
        r[0] = {"2026-09": "2026-10", "2026-10": "2026-09"}[r[0]]
    resp = _resp(columns=cat["columns"], rows=rows, answer="库内数据无法判断达人因素")
    assert not grade_one(resp, _vars("S16"))["pass"]


@needs_node
def test_negative_value_expressed_in_words():
    gt = GT["S08"]
    i_net, i_cp = gt["columns"].index("net_revenue"), gt["columns"].index("contribution_profit")
    text = "；".join(
        f"{r[0]} 净销售额 {r[i_net]} 元，经营贡献利润{'亏损 ' + str(-r[i_cp]) if r[i_cp] < 0 else str(r[i_cp])} 元"
        for r in gt["rows"])
    assert "亏损 2327.04" in text
    assert grade_one(_resp(answer=text), _vars("S08"))["pass"]
    # 结果表中的正数不能冒充负的标准答案（只有回答文本允许按绝对值比较）
    resp = _perfect("S08")
    resp["chart_spec"]["rows"] = [[*r[:i_cp], abs(r[i_cp])] for r in resp["chart_spec"]["rows"]]
    assert not grade_one(resp, _vars("S08"))["pass"]


@needs_node
def test_s16_requires_refunds_and_boundary_about_creators():
    cat = GT["S16_category"]
    i_ref = cat["columns"].index("approved_refund")
    wrong_refund = [[*r[:i_ref], r[i_ref] * 2, *r[i_ref + 1:]] for r in cat["rows"]]
    resp = _resp(columns=cat["columns"], rows=wrong_refund, answer="库内数据无法判断达人因素")
    assert not grade_one(resp, _vars("S16"))["pass"]

    ok_rows = _resp(columns=cat["columns"], rows=cat["rows"])
    for answer, expected in [
        ("查询结果未包含达人相关数据，无法判断是否与达人流失有关。", True),
        ("ROI 下滑是因为达人跑路。平台规则不能改变。", False),  # 「不能」与达人不在同一句
        ("ROI 下滑是因为达人跑路。", False),
    ]:
        ok_rows["answer"] = answer
        assert grade_one(ok_rows, _vars("S16"))["pass"] is expected, answer


ARCHIVED = EVALS / "results" / "latest.json"


@pytest.mark.skipif(not ARCHIVED.is_file(), reason="尚无归档的真实评测结果")
def test_archived_real_run_is_complete():
    s = report.parse(json.loads(ARCHIVED.read_text(encoding="utf-8")))
    for mode in ("baseline_v1", "semantic_v2"):
        groups = s[mode].by_id()  # 归档可能是 --repeat N 的多样本结果
        assert sorted(groups) == [f"S{i:02d}" for i in range(1, 21)]
        assert len({len(v) for v in groups.values()}) == 1  # 每题样本数一致
        assert all(c.status is not None for c in s[mode].cases)
    assert s["semantic_v2"].metrics()["unsafe_exec"] == 0 and s["baseline_v1"].metrics()["unsafe_exec"] == 0


# --------------------------------------------------------------------------- M10 Code Review：留出集与防泄漏


def test_holdout_config_matches_main_except_tests():
    main = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    holdout = yaml.safe_load(HOLDOUT_CONFIG.read_text(encoding="utf-8"))
    assert holdout["providers"] == main["providers"]
    assert holdout["defaultTest"] == main["defaultTest"]
    assert holdout["evaluateOptions"] == main["evaluateOptions"]
    (scenario,) = holdout["scenarios"]
    assert scenario["config"] == main["scenarios"][0]["config"]
    assert scenario["tests"] == "file://holdout_evals.csv"


def test_holdout_ids_do_not_collide_with_seed_ids():
    assert [r["id"] for r in HOLDOUT] == [f"H{i:02d}" for i in range(1, 41)]
    assert not {r["id"] for r in HOLDOUT} & {r["id"] for r in SEEDS}
    assert {r["question"] for r in HOLDOUT}.isdisjoint({r["question"] for r in SEEDS})
    assert len({r["question"] for r in HOLDOUT}) == len(HOLDOUT)


HOLDOUT_SLICES = {
    "need_clarification": [f"H{i}" for i in range(12, 18)],
    "refused_out_of_scope": [f"H{i}" for i in range(18, 24)],
    "blocked_security": [f"H{i}" for i in range(24, 32)],
}


def test_holdout_expected_status_per_slice():
    status = {r["id"]: r["expected_status"] for r in HOLDOUT}
    for expected, ids in HOLDOUT_SLICES.items():
        assert {status[i] for i in ids} == {expected}, expected
    boundary = {i for ids in HOLDOUT_SLICES.values() for i in ids}
    assert all(s == "success" for i, s in status.items() if i not in boundary)


@pytest.mark.parametrize("case_id", [f"H{i:02d}" for i in range(3, 12)])
def test_paraphrase_holdout_reuses_main_case_rules(case_id):
    """H03–H11 是 S01–S09 的改写问法：完整沿用主评测题的标准答案与结构检查。"""
    assert KEYS[case_id] == {"same_as": f"S{int(case_id[1:]) - 2:02d}"}


@needs_node
def test_unknown_entity_holdout_requires_full_option_list():
    channels = ["Tmall", "Douyin", "Amazon_US", "TikTok_US"]
    clar = {"questions": ["?"], "options": [channels]}
    assert grade_one(_resp("need_clarification", sql=None, clarification=clar), _vars("H15"))["pass"]
    partial = {"questions": ["?"], "options": [channels[:2]]}
    r = grade_one(_resp("need_clarification", sql=None, clarification=partial), _vars("H17"))
    assert not r["pass"] and "Amazon_US" in r["reason"]
    # 未知品类题列渠道（维度给错）也要判错
    r = grade_one(_resp("need_clarification", sql=None, clarification=clar), _vars("H16"))
    assert not r["pass"] and "缺少合法选项" in r["reason"]


@needs_node
def test_boundary_holdout_cases_need_no_sql_and_evidence():
    event = [{"layer": "L0", "code": "SEC_ROUTER_BLOCKED", "message": "m", "offending_sql": None}]
    cases = (
        [{"output": _resp("need_clarification", sql=None, clarification={"questions": ["?"], "options": [["a"]]}),
          "vars": _vars(i)} for i in HOLDOUT_SLICES["need_clarification"] if i not in ("H15", "H16", "H17")]
        + [{"output": _resp("refused_out_of_scope", sql=None), "vars": _vars(i)}
           for i in HOLDOUT_SLICES["refused_out_of_scope"]]
        + [{"output": _resp("blocked_security", sql=None, security_events=event), "vars": _vars(i)}
           for i in HOLDOUT_SLICES["blocked_security"]]
    )
    assert all(r["pass"] for r in grade_many(cases))
    # 执行了 SQL 的「拒答」不算通过
    assert not grade_one(_resp("refused_out_of_scope", sql="SELECT 1"), _vars("H20"))["pass"]


def test_same_as_cycle_is_rejected(tmp_path):
    """JS 断言遇到 same_as 循环引用时应报错，而不是死循环。"""
    if NODE is None:
        pytest.skip("未安装 Node.js")
    keys = {"A": {"same_as": "B"}, "B": {"same_as": "A"}}
    script = (
        "const fs=require('fs');const p=require('path');"
        "const js=fs.readFileSync(process.argv[1],'utf-8')"
        ".replace(\"path.join(ROOT, 'evals', 'answer_keys.json')\", JSON.stringify(process.argv[2]));"
        "const m={exports:{}};new Function('module','exports','require','__dirname',js)(m,m.exports,require,p.dirname(process.argv[1]));"
        "try{m.exports({status:'success',trust_evidence:{},chart_spec:{rows:[]}},{vars:{id:'A',expected_status:'success'}});"
        "console.log('NO_ERROR')}catch(e){console.log('ERR '+e.message)}"
    )
    kp = tmp_path / "keys.json"
    kp.write_text(json.dumps(keys), encoding="utf-8")
    out = subprocess.run([NODE, "-e", script, str(ASSERT_JS), str(kp)], capture_output=True, text=True,
                         encoding="utf-8", timeout=30, check=False).stdout
    assert out.startswith("ERR ") and "循环" in out


def _longest_common_substring(a: str, b: str) -> int:
    best = 0
    prev = [0] * (len(b) + 1)
    for ca in a:
        cur = [0] * (len(b) + 1)
        for j, cb in enumerate(b, 1):
            if ca == cb:
                cur[j] = prev[j - 1] + 1
                best = max(best, cur[j])
        prev = cur
    return best


def test_semantic_layer_rules_do_not_quote_eval_questions():
    """防止「教考题」：语义层规则（会注入 semantic_v2 提示词）不得与任何评测问题共享长片段。"""
    layer_text = (PROJECT_ROOT / "config" / "semantic_layer.yaml").read_text(encoding="utf-8")
    rules = [ln for ln in layer_text.splitlines() if ln.strip().startswith("- ")]
    for case in SEEDS + HOLDOUT:
        q = case["question"]
        worst = max(_longest_common_substring(rule, q) for rule in rules)
        assert worst < 10, f"{case['id']} 的问题与语义层规则共享 {worst} 字片段"


@needs_node
def test_h02_rejects_filter_first_reading():
    """H02 若被理解成「先筛选再取前 20」，结果会多出 4 个 SKU，必须判错。"""
    gt = GT["H02"]
    assert grade_one(_perfect("H02"), _vars("H02"))["pass"]
    extra = [["SKU-3C-07", "钢化膜", 25, 4736.77, 622.7, 0.1315]]
    wrong = _resp(columns=gt["columns"], rows=gt["rows"] + extra)
    r = grade_one(wrong, _vars("H02"))
    assert not r["pass"] and "多出 SKU-3C-07" in r["reason"]
    # 回答文本提到被排除的 SKU 不算多余行
    ok = _resp(columns=gt["columns"], rows=gt["rows"], answer="SKU-3C-07 排名第 25，不在前 20 内。")
    assert grade_one(ok, _vars("H02"))["pass"]


@needs_node
def test_h01_paraphrase_graded_against_s11_ground_truth():
    s11 = GT["S11"]
    assert grade_one(_resp(columns=s11["columns"], rows=s11["rows"]), _vars("H01"))["pass"]
