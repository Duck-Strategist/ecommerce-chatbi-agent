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
// 容差按列类型分别设定（以标准答案的「原始单位」计；比较其他表达形式时随 scale 一起缩放）：
// - money：max(ground_truth.tolerance, 0.2% 相对)——容忍取整 / 四舍五入，能抓出膨胀与漏扣退款；
// - count：精确（±0.5），COUNT(*) 与 COUNT(DISTINCT) 差几单也要判错；
// - ratio：小数绝对 0.0005（即百分数保留 1 位小数仍可通过，0.0433 不会放过 0.05）；
// - ratio_value（ROI 等倍数）/ pp（百分点）：绝对 0.005，允许保留 2 位小数。
const MONEY_REL_TOL = 0.002;
const ABS_TOL = { count: 0.5, ratio: 0.0005, ratio_value: 0.005, pp: 0.005 };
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

/**
 * answer 文本中的数字：去千分位；"23.6万" 额外生成 ×1e4 候选，"1.2亿" 生成 ×1e8 候选。
 * 返回 {v, fromText: true}；文本里的负数常以「亏损 / 负」等文字表达，匹配时允许按绝对值比较。
 */
function numbersInText(text) {
  const out = [];
  const re = /-?\d[\d,]*(?:\.\d+)?\s*(万|亿)?/g;
  let m;
  while ((m = re.exec(String(text || ''))) !== null) {
    const v = Number(m[0].replace(/[,\s万亿]/g, ''));
    if (!Number.isFinite(v)) continue;
    out.push({ v, fromText: true });
    if (m[1] === '万') out.push({ v: v * 1e4, fromText: true });
    if (m[1] === '亿') out.push({ v: v * 1e8, fromText: true });
  }
  return out;
}

function numbersInRows(rows) {
  const out = [];
  for (const row of rows || []) {
    for (const cell of row || []) {
      if (typeof cell === 'number' && Number.isFinite(cell)) out.push({ v: cell, fromText: false });
      else if (typeof cell === 'string' && /^-?\d[\d,]*(\.\d+)?%?$/.test(cell.trim())) {
        out.push({ v: Number(cell.replace(/[,%]/g, '')), fromText: false });
      }
    }
  }
  return out;
}

function tolerance(kind, entry, target) {
  if (kind === 'money') return Math.max(Number(entry.tolerance ?? 0.01), MONEY_REL_TOL * Math.abs(target));
  return ABS_TOL[kind] ?? Number(entry.tolerance ?? 0.01);
}

function hits(candidates, target, tol) {
  return candidates.some((c) => Math.abs(c.v - target) <= tol
    || (target < 0 && c.fromText && Math.abs(c.v + target) <= tol));
}

const norm = (s) => String(s).trim().toLowerCase();

/** 文本按句切分（；。换行），用于「标签与数值在同一句」的就近匹配。 */
function sentences(text) {
  return String(text || '').split(/[；;。\n]/).filter((s) => s.trim());
}

/**
 * 标准答案某一行对应的候选数字：只取「包含该行全部标签」的结果行，以及同时提到全部标签的回答句子，
 * 防止把 A 渠道的数值记到 B 渠道头上也能通过。没有标签的单行汇总答案使用全部数字。
 */
function candidatesForRow(labels, resp, allCandidates) {
  if (!labels.length) return allCandidates;
  const want = labels.map(norm);
  const has = (hay) => want.every((l) => hay.includes(l));
  const rows = ((resp.chart_spec || {}).rows || []).filter((row) =>
    has((row || []).filter((c) => typeof c === 'string').map(norm).join('\u0001')));
  const text = sentences(resp.answer).filter((s) => has(norm(s))).join('。');
  return numbersInRows(rows).concat(numbersInText(text));
}

/** 标准答案中指定列的每个非空值都要在「对应标签」的候选数字中找到。返回 {found, total, missing[]} */
function matchEntry(entry, opt, resp, allCandidates) {
  const labelCols = opt.label_columns
    || entry.columns.filter((_, i) => entry.rows.some((r) => typeof r[i] === 'string'));
  const labelIdx = labelCols.map((c) => {
    const i = entry.columns.indexOf(c);
    if (i < 0) throw new Error(`ground_truth ${entry.id} 缺少标签列 ${c}`);
    return i;
  });
  let found = 0;
  let total = 0;
  const missing = [];
  for (const row of entry.rows) {
    const labels = labelIdx.map((i) => row[i]).filter((v) => v !== null && v !== undefined).map(String);
    const pool = candidatesForRow(labels, resp, allCandidates);
    for (const [col, kind] of Object.entries(opt.columns)) {
      const idx = entry.columns.indexOf(col);
      if (idx < 0) throw new Error(`ground_truth ${entry.id} 缺少列 ${col}`);
      const target = row[idx];
      if (target === null || target === undefined) continue; // 如无投流品类 ROI 为 NULL，不要求命中
      total += 1;
      const tol = tolerance(kind, entry, target);
      const ok = (SCALES[kind] || [1]).some((s) => hits(pool, target * s, tol * s));
      if (ok) found += 1;
      else missing.push(`${labels.length ? labels.join('/') + ':' : ''}${col}=${target}`);
    }
  }
  return { found, total, missing };
}

/** 判分规则：{"same_as": "S01"} 表示沿用另一题的规则（留出集改写题复用主评测题的标准答案与检查项）。 */
function resolveKey(id) {
  const { keys } = load();
  let key = keys[id];
  const seen = new Set([id]);
  while (key && key.same_as) {
    if (seen.has(key.same_as)) throw new Error(`answer_keys 循环引用：${[...seen, key.same_as].join(' -> ')}`);
    seen.add(key.same_as);
    const base = keys[key.same_as];
    if (!base) throw new Error(`answer_keys ${id} 引用了不存在的 ${key.same_as}`);
    const { same_as: _ignored, ...rest } = key;
    key = { ...base, ...rest };
  }
  return key;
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
  const key = resolveKey(id);
  if (expected === 'need_clarification' && resp.status === 'need_clarification') {
    const options = ((resp.clarification || {}).options || []).flat();
    parts.push(component('clarify_options', options.length > 0, `可点选项 ${options.length} 个`));
    if (key && key.options_all_of) {
      // 未知实体前置拦截（S15 / H15–H17）：须列出该维度的全部合法取值
      const missing = key.options_all_of.filter((c) => !options.includes(c));
      parts.push(component('valid_options', missing.length === 0,
        missing.length ? `缺少合法选项 ${missing.join('、')}` : `列出 ${key.options_all_of.length} 个合法选项`));
    }
  }

  if (expected === 'success' && key && key.gt && resp.status === 'success') {
    const { gt } = load();
    const rows = (resp.chart_spec || {}).rows || [];
    const candidates = numbersInRows(rows).concat(numbersInText(resp.answer));
    let best = null;
    const primary = { gt: key.gt, columns: key.columns, label_columns: key.label_columns };
    const options = [primary].concat((key.alternatives || []).map((a) =>
      (typeof a === 'string' ? { ...primary, gt: a } : a)));
    for (const opt of options) {
      const gtId = opt.gt;
      const entry = gt[gtId];
      if (!entry) throw new Error(`ground_truth 缺少条目 ${gtId}`);
      const r = { gtId, ...matchEntry(entry, opt, resp, candidates) };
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
    if (key.labels_none_of) {
      // 只看结果行：回答文本里可能合理地提到「被排除的 SKU」
      const rowText = JSON.stringify(rows);
      const extra = key.labels_none_of.filter((l) => rowText.includes(l));
      parts.push(component('no_extra_labels', extra.length === 0,
        extra.length ? `结果多出 ${extra.join(', ')}（筛选 / 排名先后可能弄反）` : '无多余行'));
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
