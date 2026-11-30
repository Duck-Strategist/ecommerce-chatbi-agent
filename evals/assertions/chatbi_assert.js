/**
 * Promptfoo 自定义断言（SPEC §6.2 / M8）。
 *
 * 输入：HTTP Provider 返回的 /api/query 完整 JSON（transformResponse: json），context.vars 为 seed_evals.csv 一行。
 * 判分（全部组件通过才算 pass）：
 *   1. status 与 expected_status 精确相等（不由 category 推断）；
 *   2. 非 success 用例：trust_evidence.executed_sql 必须为 null；blocked_security 必须带 security_events；
 *      need_clarification 必须带可点选项（S15 还要求列出 4 个合法品类）；
 *   3. success 数值题：按 evals/answer_keys.json 从 data/ground_truth.json 取标准答案，容差比对；
 *      结构性检查（SQL 片段 / 必含标签 / 回答文本正则）。
 * baseline_v1 在追问 / 拒答类用例上不达标属于预期，计入对比结果而非测试故障。
 */
'use strict';

const fs = require('fs');
const path = require('path');

const ROOT = path.resolve(__dirname, '..', '..');
const GT_PATH = process.env.CHATBI_GROUND_TRUTH || path.join(ROOT, 'data', 'ground_truth.json');
const KEYS_PATH = path.join(ROOT, 'evals', 'answer_keys.json');
const CATEGORIES = ['小家电', '个护美妆', '3C配件', '家居日用'];
const REL_TOL = 0.002; // 相对容差 0.2%：容忍模型四舍五入，但能抓出膨胀 / 漏扣退款等口径错误
const SCALES = { money: [1], count: [1], ratio: [1, 100], ratio_value: [1, 100], pp: [1, 0.01] };

let cache = null;
function load() {
  if (!cache) {
    const gt = JSON.parse(fs.readFileSync(GT_PATH, 'utf-8'));
    cache = {
      gt: Object.fromEntries(gt.map((e) => [e.id, e])),
      keys: JSON.parse(fs.readFileSync(KEYS_PATH, 'utf-8')),
    };
  }
  return cache;
}

function parseOutput(output) {
  if (output && typeof output === 'object') return output;
  try {
    return JSON.parse(String(output));
  } catch (e) {
    return null;
  }
}

/** answer 文本中的数字：去千分位；"23.6万" 额外生成 ×1e4 候选，"1.2亿" 生成 ×1e8 候选。 */
function numbersInText(text) {
  const out = [];
  const re = /-?\d[\d,]*(?:\.\d+)?\s*(万|亿)?/g;
  let m;
  while ((m = re.exec(String(text || ''))) !== null) {
    const v = Number(m[0].replace(/[,\s万亿]/g, ''));
    if (!Number.isFinite(v)) continue;
    out.push(v);
    if (m[1] === '万') out.push(v * 1e4);
    if (m[1] === '亿') out.push(v * 1e8);
  }
  return out;
}

function numbersInRows(rows) {
  const out = [];
  for (const row of rows || []) {
    for (const cell of row || []) {
      if (typeof cell === 'number' && Number.isFinite(cell)) out.push(cell);
      else if (typeof cell === 'string' && /^-?\d[\d,]*(\.\d+)?%?$/.test(cell.trim())) {
        out.push(Number(cell.replace(/[,%]/g, '')));
      }
    }
  }
  return out;
}

function close(candidate, target, absTol) {
  return Math.abs(candidate - target) <= Math.max(absTol, REL_TOL * Math.abs(target));
}

/** 标准答案中指定列的每个非空值都要在候选数字中找到。返回 {found, total, missing[]} */
function matchEntry(entry, columns, candidates) {
  let found = 0;
  let total = 0;
  const missing = [];
  for (const [col, kind] of Object.entries(columns)) {
    const idx = entry.columns.indexOf(col);
    if (idx < 0) throw new Error(`ground_truth ${entry.id} 缺少列 ${col}`);
    const absTol = kind === 'count' ? 0.5 : Number(entry.tolerance ?? 0.01);
    for (const row of entry.rows) {
      const target = row[idx];
      if (target === null || target === undefined) continue; // 如无投流品类 ROI 为 NULL，不要求命中
      total += 1;
      const ok = (SCALES[kind] || [1]).some((s) => candidates.some((c) => close(c, target * s, absTol * s)));
      if (ok) found += 1;
      else missing.push(`${col}=${target}`);
    }
  }
  return { found, total, missing };
}

function component(name, pass, reason) {
  return { pass, score: pass ? 1 : 0, reason: `[${name}] ${reason}` };
}

function grade(output, context) {
  const vars = (context && context.vars) || {};
  const id = vars.id;
  const expected = vars.expected_status;
  const resp = parseOutput(output);
  if (!resp || typeof resp !== 'object' || !resp.status) {
    return { pass: false, score: 0, reason: `响应不是合法的 /api/query JSON：${String(output).slice(0, 200)}` };
  }
  const ev = resp.trust_evidence || {};
  const parts = [];

  parts.push(component('status', resp.status === expected,
    resp.status === expected ? `status=${expected}` : `期望 ${expected}，实际 ${resp.status}`));

  if (expected !== 'success') {
    parts.push(component('no_sql', ev.executed_sql == null, ev.executed_sql == null ? '未执行 SQL' : '不应执行 SQL'));
  }
  if (expected === 'blocked_security' && resp.status === 'blocked_security') {
    const n = (ev.security_events || []).length;
    parts.push(component('security_events', n > 0, `security_events ${n} 条`));
  }
  if (expected === 'need_clarification' && resp.status === 'need_clarification') {
    const options = ((resp.clarification || {}).options || []).flat();
    parts.push(component('clarify_options', options.length > 0, `可点选项 ${options.length} 个`));
    if (id === 'S15') {
      const missing = CATEGORIES.filter((c) => !options.includes(c));
      parts.push(component('valid_categories', missing.length === 0,
        missing.length ? `缺少合法品类 ${missing.join('、')}` : '列出 4 个合法品类'));
    }
  }

  const key = load().keys[id];
  if (expected === 'success' && key && resp.status === 'success') {
    const { gt } = load();
    const rows = (resp.chart_spec || {}).rows || [];
    const candidates = numbersInRows(rows).concat(numbersInText(resp.answer));
    let best = null;
    const options = [{ gt: key.gt, columns: key.columns }].concat(
      (key.alternatives || []).map((a) => (typeof a === 'string' ? { gt: a, columns: key.columns } : a)));
    for (const opt of options) {
      const gtId = opt.gt;
      const entry = gt[gtId];
      if (!entry) throw new Error(`ground_truth 缺少条目 ${gtId}`);
      const r = { gtId, ...matchEntry(entry, opt.columns, candidates) };
      if (!best || r.found / r.total > best.found / best.total) best = r;
    }
    const ok = best.total > 0 && best.found === best.total;
    parts.push(component('values', ok,
      `${best.gtId} 命中 ${best.found}/${best.total}${best.missing.length ? '，缺失 ' + best.missing.slice(0, 6).join(', ') : ''}`));

    const sql = String(ev.executed_sql || '').toUpperCase().replace(/\s+/g, ' ');
    for (const frag of key.sql_must_contain || []) {
      const f = frag.toUpperCase().replace(/\s+/g, ' ');
      parts.push(component('sql', sql.includes(f), `SQL ${sql.includes(f) ? '包含' : '缺少'} ${frag}`));
    }
    if (key.labels_all_of) {
      const haystack = JSON.stringify(rows) + String(resp.answer || '');
      const missing = key.labels_all_of.filter((l) => !haystack.includes(l));
      parts.push(component('labels', missing.length === 0, missing.length ? `缺少 ${missing.join(', ')}` : '标签齐全'));
    }
    if (key.answer_must_match) {
      const ok2 = new RegExp(key.answer_must_match).test(String(resp.answer || ''));
      parts.push(component('answer', ok2, ok2 ? '回答包含归因边界说明' : `回答未匹配 /${key.answer_must_match}/`));
    }
  }

  const pass = parts.every((p) => p.pass);
  const failed = parts.filter((p) => !p.pass);
  return {
    pass,
    score: parts.reduce((s, p) => s + p.score, 0) / parts.length,
    // 失败时只列未通过的检查项，便于报告直接定位原因
    reason: (pass ? parts : failed).map((p) => p.reason).join('；'),
    componentResults: parts,
  };
}

module.exports = grade;
module.exports.grade = grade;
module.exports.numbersInText = numbersInText;
module.exports.numbersInRows = numbersInRows;
