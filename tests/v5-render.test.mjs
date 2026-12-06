// tests/v5-render.test.mjs — v5 前端渲染回归（纯 Node，零依赖）。运行：node tests/v5-render.test.mjs
// 夹具：
//   preview/demo-20261008/       —— 20261008 已公开发布快照（bd241cdc），Top-20 + 逐股 AI 全量；
//   tests/fixtures/v5-maintenance —— 20261009 维护模式快照（个股名单撤下）。
import { readFileSync, existsSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import assert from 'node:assert/strict';

import { SOURCES, ROUTE_DEPS, ROUTES, top20Model, reviewSeries, maintenanceOf, createLoader, normalizeStock, ageDays, challengerModel, arenaModel, doublePassModel, lifecycleModel, cohortModel, ew6Model, core7pModel, tradeDate } from '../assets/scripts/v5/data.js';
import { VIEWS } from '../assets/scripts/v5/views.js';
import { verdictStrip, maintenanceBanner, validationBanner, topbar } from '../assets/scripts/v5/shell.js';
import { drawer, showroom } from '../assets/scripts/v5/top20.js';
import { esc } from '../assets/scripts/v5/ui.js';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const load = (dir) => {
  const d = {};
  for (const [k, s] of Object.entries(SOURCES)) {
    const p = join(ROOT, dir, s.path.split('/').pop());
    if (existsSync(p)) d[k] = JSON.parse(readFileSync(p, 'utf-8'));
  }
  return d;
};
const demo = load('preview/demo-20261008');
const maint = load('tests/fixtures/v5-maintenance');
const live = load('tests/fixtures/v5-challenger'); // 20261009 实盘发布 + v4.4 挑战者合同

let passed = 0;
const test = (name, fn) => {
  const fail = (e) => { console.error(`not ok - ${name}\n${e.stack}`); process.exitCode = 1; };
  const ok = () => { passed += 1; console.log(`ok - ${name}`); };
  try { const r = fn(); if (r?.then) r.then(ok, fail); else ok(); } catch (e) { fail(e); }
};
const clean = (html, label) => {
  for (const bad of ['undefined', 'NaN', '[object Object]', 'null%']) assert.ok(!html.includes(bad), `${label} 含 "${bad}"`);
};
const ctx = (route, extra = {}) => ({ route, demo: false, demoAvailable: true, mode: route === 'candidates' ? 'matrix' : 'grid', ...extra });
const count = (html, needle) => html.split(needle).length - 1;

test('数据清单只引用公开白名单文件', () => {
  const allow = new Set(readFileSync(join(ROOT, 'config/public-result-allowlist.txt'), 'utf-8').split('\n').map((l) => l.trim()).filter((l) => l && !l.startsWith('#')));
  for (const [k, s] of Object.entries(SOURCES)) assert.ok(allow.has(s.path), `${k} → ${s.path} 不在白名单`);
  const src = Object.values(SOURCES).map((s) => s.path).join(' ');
  for (const local of ['prebreakout_factory_watch', 'review_state_unified', 'factor_attribution_state']) assert.ok(!src.includes(local), local);
  for (const r of ROUTES) for (const k of ROUTE_DEPS[r]) assert.ok(SOURCES[k], `${r} 依赖未登记 ${k}`);
});

test('演示快照：Top-20 展厅 20 张卡片 + 每只都有 AI 结论', () => {
  const m = top20Model(demo);
  assert.equal(m.stocks.length, 20);
  assert.equal(m.maintenance, null);
  assert.equal(m.source, 'recommendation_state.final_recommendations');
  assert.ok(m.stocks.every((s) => /^\d{6}$/.test(s.code)), '6 位代码');
  assert.ok(m.stocks.every((s) => s.ai.conclusion && s.ai.points.length), 'AI 结论与分项');
  assert.ok(m.stocks.every((s) => s.keyFactors.length === 4), '四个核心因子');
  assert.deepEqual(m.stocks.map((s) => s.rank), [...m.stocks.map((s) => s.rank)].sort((a, b) => a - b));
  const html = VIEWS.today(demo, ctx('today'));
  assert.equal(count(html, 'class="card"'), 20);
  assert.ok(html.includes('格力电器') && html.includes('000651'));
  assert.ok(!html.includes('ghost-wrap'));
  clean(html, 'today/demo');
});

test('演示快照：AI 抽屉渲染论点、分项诊断、风险、因子与执行参考', () => {
  const m = top20Model(demo);
  const s = m.stocks.find((x) => x.code === '000651');
  const html = drawer(s, { index: 0, total: 20 });
  assert.ok(html.includes('role="dialog"'));
  assert.ok(html.includes(esc(s.ai.conclusion)));
  assert.ok(html.includes('技术形态/启动条件'), '分项标题被解析');
  assert.ok(html.includes('风险提示') && html.includes(esc(s.ai.risks[0])));
  assert.ok(html.includes('波动收敛') && html.includes('执行参考'));
  clean(html, 'drawer');
  for (const x of m.stocks) clean(drawer(x, { index: 0, total: 20 }), `drawer/${x.code}`);
});

test('挑战者竞技场：v4.4 头部、三栏差异条、20 张挑战者卡片', () => {
  const m = challengerModel(live);
  assert.equal(m.status, 'ok');
  assert.equal(m.stocks.length, 20);
  const c = live.v44Challenger.delta.counts;
  assert.equal(c.consensus + c.challenger_only, 20);
  assert.equal(c.consensus + c.vetoed + c.ranked_out, live.recommendationState.final_recommendations.length);
  assert.ok(m.stocks.every((s) => s.challenger && s.keyFactors.length === 3), '三个挑战者分量');
  const html = VIEWS.candidates(live, ctx('candidates', { mode: 'grid' }));
  assert.ok(html.includes('v4.4 影子基准') && html.includes('探索性影子基准') && html.includes('未验证') && html.includes('统计不显著') && html.includes('混杂实验'));
  assert.ok(html.includes('共同入选') && html.includes('仅影子入选') && html.includes('仅生产入选') && !html.includes('Challenger Alpha'));
  assert.equal(count(html, 'class="card"'), 20);
  assert.equal(count(html, 'class="dchip"'), c.consensus + c.challenger_only + c.vetoed + c.ranked_out);
  assert.ok(html.includes('已剔除：流动性') && !html.includes('<span>流动性</span>'), 'v4.4 已剔除的因子只列为剔除，不展示为权重');
  clean(html, 'candidates/live');
  const mx = VIEWS.candidates(live, ctx('candidates', { mode: 'matrix' }));
  assert.equal(count(mx, '<tr data-stock='), 20);
  assert.ok(mx.includes('挑战者·纯化核心'));
  clean(mx, 'candidates/live/matrix');
});

test('挑战者抽屉：共同入选带 AI，独享股只展示量化画像', () => {
  const m = challengerModel(live);
  const shared = m.stocks.find((s) => s.challenger.delta === 'consensus' && s.ai.conclusion);
  const only = m.stocks.find((s) => s.challenger.delta === 'challenger_only' && !s.ai.conclusion);
  assert.ok(shared && only);
  const a = drawer(shared, { index: 0, total: 20 });
  assert.ok(a.includes('v4.4 影子画像') && a.includes('共同入选') && a.includes('风险提示'));
  const b = drawer(only, { index: 1, total: 20 });
  assert.ok(b.includes('仅影子入选') && b.includes('未触发 AI 分析') && !b.includes('风险提示'));
  for (const s of m.stocks) clean(drawer(s, { index: 0, total: 20 }), `chal-drawer/${s.code}`);
});

test('冠军页不受挑战者影响；挑战者缺失时竞技场降级', () => {
  const today = VIEWS.today(live, ctx('today'));
  assert.equal(count(today, 'class="card"'), 20);
  assert.ok(!today.includes('影子画像') && !today.includes('仅影子入选'));
  assert.ok(today.includes('退役存档 · 非生产观察名单'), '今日页诚实声明退役存档、非生产名单');
  const noChal = VIEWS.candidates(demo, ctx('candidates'));
  assert.ok(noChal.includes('影子基准数据暂不可用'));
  clean(noChal, 'candidates/demo');
  const unavailable = { ...live, v44Challenger: { status: 'unavailable', reason: '尚未生成', top20: [], delta: null } };
  assert.ok(VIEWS.candidates(unavailable, ctx('candidates')).includes('v4.4 影子名单尚未生成'));
  const m = VIEWS.candidates(maint, ctx('candidates'));
  assert.equal(count(m, 'card ghost'), 20);
});

test('维护模式：横幅 + 展厅保留 20 个占位与覆盖层，布局不被替换', () => {
  assert.ok(maintenanceOf(maint));
  const banner = maintenanceBanner(maint);
  assert.ok(banner.includes('系统校准升级中'));
  const html = VIEWS.today(maint, ctx('today'));
  assert.ok(html.includes('每日 Top-20 展厅'));
  assert.equal(count(html, 'card ghost'), 20);
  assert.ok(html.includes('class="overlay"') && html.includes('?demo=live'));
  assert.ok(html.includes('市场脉搏') && html.includes('决策闸门'), '侧栏照常');
  clean(html, 'today/maint');
  assert.ok(!VIEWS.today(maint, ctx('today', { demoAvailable: false })).includes('?demo=live'), '线上无演示快照时不给链接');
});

test('全部视图在两份快照与降级模式下干净渲染', () => {
  const degraded = { runManifest: maint.runManifest, systemVerdict: maint.systemVerdict };
  for (const [label, d] of [['demo', demo], ['maint', maint], ['live', live], ['degraded', degraded]]) {
    for (const r of ROUTES) {
      const html = topbar(d, ctx(r)) + verdictStrip(d) + VIEWS[r](d, ctx(r));
      assert.ok(html.length > 500, `${label}/${r} 过短`);
      clean(html, `${label}/${r}`);
    }
  }
  assert.ok(VIEWS.evidence(degraded, ctx('evidence')).includes('暂不可用'));
});

test('战绩序列按日期升序并复利', () => {
  const r = reviewSeries(demo);
  assert.ok(r.days > 100);
  assert.ok(r.series.every((s, i) => !i || s.date > r.series[i - 1].date));
  const eq = r.series.reduce((a, s) => a * (1 + s.ret / 100), 1);
  assert.ok(Math.abs((eq - 1) * 100 - r.cum) < 1e-9);
});

test('裁决条标注风险分口径（收盘实测 vs 盘前）', () => {
  const html = verdictStrip(maint);
  assert.ok(html.includes('收盘实测') && html.includes('盘前 50'));
  assert.ok(html.includes('仅观察'));
});

test('所有插值经过转义', () => {
  const evil = normalizeStock({ code: '000001', name: '<img src=x onerror=alert(1)>', industry: '"><u>', ai_conclusion: '<script>x</script>', ai_points: ['<i>a</i>：b'], factor_scores: { '<x>': 90 } });
  const html = drawer(evil, { index: 0, total: 1 }) + showroom({ stocks: [evil], counts: { main: 0, conditional_long: 0, watch: 1, avoid: 0 }, maintenance: null, signalDate: '20261008' });
  assert.ok(!/<img|<script|<i>a|"><u>|<x>/.test(html));
});

test('陈旧度计算', () => {
  assert.equal(ageDays('20260810', '20261009'), 60);
  assert.equal(ageDays('2026-10-09 07:00', '20261009'), 0);
  assert.equal(ageDays('', '20261009'), null);
});

test('取数器：演示模式改写路径、带 run_id 缓存参数、可选源缺失不抛错', async () => {
  const seen = [];
  const fetchImpl = async (url) => {
    seen.push(url);
    if (url.includes('run_manifest')) return { ok: true, json: async () => ({ run_id: 'r1' }) };
    return { ok: false, status: 404 };
  };
  const out = await createLoader({ fetchImpl, demo: true }).load(['runManifest', 'marketState']);
  assert.equal(out.data.runManifest.run_id, 'r1');
  assert.ok(out.missing.marketState.includes('404'));
  assert.ok(seen[0].startsWith('preview/demo-20261008/run_manifest.json'));
  assert.ok(seen.some((u) => u === 'preview/demo-20261008/market_state.json?v=r1'));
});

test('页面壳：index 资源版本一致，旧入口全部委托到哈希路由', () => {
  const index = readFileSync(join(ROOT, 'index.html'), 'utf-8');
  const css = index.match(/v5\.css\?v=([^"']+)/)?.[1];
  assert.ok(css, 'index.html 缺少 v5 CSS 版本号');
  assert.equal(index.match(/v5\/app\.js\?v=([^"']+)/)?.[1], css, 'CSS/JS 版本号不一致');
  const map = { 'decision-candidates.html': 'candidates', 'industry-compare.html': 'market', 'industry-heatmap.html': 'market', 'market-industry-heatmap.html': 'market', 'market-overview.html': 'market', 'prebreakout-shadow.html': 'lab', 'recommendation-review.html': 'evidence', 'research-lab.html': 'lab', 's3-watch.html': 'lab', 'sentiment.html': 'lab', 'strategy-vs-market.html': 'evidence' };
  for (const [file, route] of Object.entries(map)) {
    assert.ok(ROUTES.includes(route));
    const html = readFileSync(join(ROOT, file), 'utf-8');
    assert.ok(html.includes(`location.replace('./index.html' + location.search + '#/${route}')`), `${file} → #/${route}`);
    assert.ok(html.includes(`url=./index.html#/${route}`), `${file} 缺少无脚本回退`);
  }
});

test('历史竞技场：双线净值、记分卡、显著性与否决门归因', () => {
  const m = arenaModel(live);
  assert.equal(m.status, 'ok');
  assert.equal(m.curve.length, live.arenaLedger.window.curve_days);
  const html = VIEWS.evidence(live, ctx('evidence'));
  assert.ok(html.includes('双轨对照 · 历史回放') && html.includes('历史回放 · 回测'));
  assert.ok(html.includes('净值差主要来自换手摩擦的降低，而非已验证的预测能力') && html.includes('扣费前累计收益'), '摩擦归因声明');
  const dec = m.decomposition;
  assert.ok(dec && Math.abs(dec.netSpread - (live.arenaLedger.summary.base.v44.cum_net - live.arenaLedger.summary.base.v43.cum_net)) < 1e-9);
  assert.equal(count(html, 'class="ln-a"'), 2, '基准 + 压力两张图');
  assert.equal(count(html, 'class="ln-b"'), 2);
  assert.equal(count(html, 'class="hot"'), 2 * m.curve.length, '每日一个悬停热区');
  assert.ok(html.includes('绩效记分卡') && html.includes('年化摩擦拖累') && html.includes('最大回撤'));
  const t = live.arenaLedger.significance.daily_diff_t;
  assert.ok(html.includes(Math.abs(t) >= 2 ? '>显著<' : '>不显著<'), '显著性徽章与 t 一致');
  assert.ok(html.includes('否决门') && html.includes('规避价差'));
  assert.ok(!html.includes('-0.00'), '持平不显示负零');
  const perSig = html.slice(html.indexOf('逐信号日明细'), html.indexOf('回放方法与局限'));
  assert.equal(count(perSig, '<tr><td>'), live.arenaLedger.per_signal.length, '逐信号日行数');
  assert.ok(html.includes('前瞻验证（真实发布记录）'), '前瞻证据保留在竞技场下方');
  assert.ok(!/\b\d{6}\.(SH|SZ)\b/.test(JSON.stringify(live.arenaLedger)), '公开账本不含逐股代码');
  clean(html, 'evidence/live');
});

test('历史竞技场缺失或未生成时降级', () => {
  assert.ok(VIEWS.evidence(maint, ctx('evidence')).includes(SOURCES.arenaLedger.label));
  const stub = { ...live, arenaLedger: { status: 'unavailable', reason: '尚未运行历史回放' } };
  const html = VIEWS.evidence(stub, ctx('evidence'));
  assert.ok(html.includes('回放账本尚未生成') && html.includes('前瞻验证'));
  clean(html, 'evidence/stub');
});

test('双料王牌监控：收集中、已结算、缺失三种状态', () => {
  const g = (m) => ({ label: m, days: 2, trades: 5, mean_net: 0.01, mean_excess: 0.004, hit_trade: 0.6, hit_day_excess: 0.5, nw_t_excess: 1.1 });
  const stats = { DOUBLE: g('双料王牌 (DOUBLE-PASS)'), KEEP: g('保留'), DANGER: g('警示'), V43_ALL: g('全体'), BENCH: g('基准') };
  const spr = { DOUBLE_vs_NON_DOUBLE: { a: 'DOUBLE', b: 'NON_DOUBLE', days: 2, mean: 0.003, hit_day: 0.5, nw_t: 0.8 } };
  const ok = { ...live, doublePass: { status: 'ok', as_of: '20261020', official_days: 3, matured: { h1: 2, h5: 2 }, cost: { round_trip: 0.003 },
    stats: { h1: stats, h5: stats }, spreads: { h1: spr, h5: spr }, verdict: { status: 'insufficient_sample', required: 60, message: '样本不足' },
    curve: [{ date: '20261014', DOUBLE: 0.01, BENCH: 0.002 }, { date: '20261015', DOUBLE: 0.015, BENCH: 0.004 }],
    days: [{ date: '20261014', counts: { DOUBLE: 3, KEEP: 6, DANGER: 11 }, t1: { DOUBLE: 0.01 }, t5: { DOUBLE: 0.02, NON_DOUBLE: 0.01, BENCH: 0.005 }, double_members: [{ name: '贵阳银行', ret5: 0.02 }] }] } };
  assert.equal(doublePassModel(ok).status, 'ok');
  const html = VIEWS.evidence(ok, ctx('evidence'));
  assert.ok(html.includes('双料王牌 · 前瞻周期监控') && html.includes('样本不足') && html.includes('贵阳银行') && html.includes('2/60'));
  clean(html, 'evidence/doublePass');
  const col = { ...live, doublePass: { status: 'collecting', matured: { h1: 0, h5: 0 }, official_days: 1, days: [] } };
  assert.ok(VIEWS.evidence(col, ctx('evidence')).includes('尚无已结算信号日'));
  const miss = { ...live };
  delete miss.doublePass;
  assert.ok(VIEWS.evidence(miss, ctx('evidence')).includes(SOURCES.doublePass.label));
});

test('每日滚动分组：样本不足不下结论、中期快照、判定、收集中、缺失', () => {
  const b = (n, ex, t) => ({ cohorts: n, mean_net: 0.012, mean_excess: ex, hit_excess: 0.55, nw_t_excess: t, nw_lag: 4 });
  const st = (n) => ({ cohort_top20: b(n, 0.006, 1.4), cohort_top100: b(n, 0.004, 1.2), cohort_avoid70: b(n, 0.001, 0.9), bench_ew: { cohorts: n, mean_net: 0.008, mean_excess: null, hit_excess: null, nw_t_excess: null } });
  const win = (dd, e1, e5) => ({ signal_date: dd, entry: e1, exit: e5, window: `${dd} → ${e1}～${e5}`, cohort_top20: 0.02, cohort_top100: 0.015, cohort_avoid70: 0.01, bench_ew: 0.009 });
  const mk = (n, verdict) => ({ ...live, cohortMonitor: { contract_version: 'cohort_monitor_v1', status: 'ok', as_of: '20261028', official_cohorts: n + 2, matured: { h1: n + 1, h5: n },
    thresholds: { verdict_cohorts: 120, interim_cohorts: 60, nw_t: 2 }, stats: { h1: st(n + 1), h5: st(n) }, verdict,
    regime_h5: { up: { cohorts: 1, mean_excess: 0.003 }, down: { cohorts: 1, mean_excess: 0.008 } },
    rolling20_h5: [], sleeve_curve: [{ date: '20261027', sleeve_nav: 1.003, bench_nav: 1.002, excess: 0.001 }, { date: '20261028', sleeve_nav: 1.006, bench_nav: 1.003, excess: 0.003 }],
    blocked: { entry_limit_up: 1, exit_suspended: 0, exit_limit_down: 0 }, impact_stress: { mean_net_after_impact: { 1000000: 0.011, 5000000: 0.009 } },
    windows: [win('20261020', '20261021', '20261027'), win('20261021', '20261022', '20261028')], pending: [{ signal_date: '20261027', window_start: '20261028' }],
    spec: { caveat: '相邻组收益高度相关' } } });
  const early = mk(2, { status: 'insufficient_sample', cohorts: 2, required: 120, message: '未达预注册样本量，不下结论' });
  assert.equal(cohortModel(early).stage, 'insufficient_sample');
  const html = VIEWS.evidence(early, ctx('evidence'));
  assert.ok(html.includes('每日滚动分组 · 前瞻监控') && html.includes('2/120') && html.includes('不下结论') && html.includes('样本不足 · 不下结论'));
  assert.ok(html.includes('2026-10-21 → 2026-10-22～2026-10-28') && html.includes('2026-10-27 → 2026-10-28 起'), 'D → E1～E5 窗口与持有中');
  assert.ok(html.includes('5 份资金滚动净值') && html.includes('涨停开盘未买入 1') && html.includes('相邻组收益高度相关'));
  assert.ok(html.indexOf('2026-10-21 → 2026-10-22') < html.indexOf('2026-10-20 → 2026-10-21'), '最近窗口倒序');
  clean(html, 'evidence/cohort');
  const mid = mk(60, { status: 'interim_snapshot', cohorts: 60, required: 120, message: '中期快照' });
  assert.equal(cohortModel(mid).stage, 'interim_snapshot');
  assert.ok(VIEWS.evidence(mid, ctx('evidence')).includes('中期快照 · 只报告不判定'));
  // 合同若在 120 组前误给出 pass，前端仍按样本不足展示
  assert.equal(cohortModel(mk(10, { status: 'pass', cohorts: 10, required: 120 })).stage, 'insufficient_sample');
  const done = mk(120, { status: 'pass', cohorts: 120, required: 120, message: '按预注册口径：达标' });
  assert.ok(VIEWS.evidence(done, ctx('evidence')).includes('预注册判定：达标'));
  const col = { ...live, cohortMonitor: { contract_version: 'cohort_monitor_v1', status: 'collecting', message: '台账尚无官方分组', official_cohorts: 0, matured: { h1: 0, h5: 0 }, windows: [], pending: [] } };
  const h2 = VIEWS.evidence(col, ctx('evidence'));
  assert.ok(h2.includes('0/120') && h2.includes('不下结论') && h2.includes('尚无已结算 T+5 窗口') && h2.includes('尚无到期分组'));
  clean(h2, 'evidence/cohort-collecting');
  const un = { ...live, cohortMonitor: { status: 'unavailable', reason: 'cohort_monitor.json 缺失或版本不符' } };
  assert.ok(VIEWS.evidence(un, ctx('evidence')).includes('监控合同尚未生成'));
  const miss = { ...live };
  delete miss.cohortMonitor;
  assert.ok(VIEWS.evidence(miss, ctx('evidence')).includes(SOURCES.cohortMonitor.label));
  assert.ok(ROUTE_DEPS.evidence.includes('cohortMonitor'));
});

test('因子生命周期看板：分环境基线（上涨 / 下跌）', () => {
  const regime = { up: { n: 30, roll_n: 14, mean: 0.021, roll_mean: 0.024, baseline: 0.0191, baseline_days: 682 },
    down: { n: 10, roll_n: 6, mean: 0.15, roll_mean: 0.162, baseline: 0.1593, baseline_days: 613 } };
  const h5 = { n: 40, mean: 0.06, roll_mean: 0.065, gap_z: -0.4, baseline_mode: 'regime', baseline_expected: 0.0612, baseline: { validation: 0.081 }, regime, flags: [] };
  const pooled = { n: 40, mean: 0.03, roll_mean: 0.03, gap_z: -1.1, baseline_mode: 'pooled', baseline: { research: 0.05 },
    regime: { up: { n: 30, roll_n: 14, mean: 0.02, roll_mean: 0.02, baseline: null }, down: { n: 10, roll_n: 6, mean: 0.05, roll_mean: 0.06, baseline: null } }, flags: [] };
  const lc = { status: 'ok', as_of: '20261201', signal_days: 45, horizons: [5], matured: { h5: 40 }, roll_window: 20,
    regime_days: { h5: { up: 30, down: 10 } }, regime_baseline: { used: true, horizons: [5], window: '20210225–20260630' },
    signals: { comp_rank_ew6: '综合分 comp_rank_ew6', ivol_60: '特质波动率 ivol_60↓' },
    results: { comp_rank_ew6: { by_h: { h5 } }, ivol_60: { by_h: { h5: pooled } } }, alerts: [], progress: {} };
  const html = VIEWS.evidence({ ...live, factorLifecycle: lc }, ctx('evidence'));
  assert.ok(html.includes('上涨环境 IC') && html.includes('下跌环境 IC'), '两环境列');
  assert.ok(html.includes('+0.024') && html.includes('14 日') && html.includes('+0.162') && html.includes('6 日'), '滚动环境 IC 与日数');
  assert.ok(html.includes('涨 <span class="n up">+0.019</span> / 跌 <span class="n up">+0.159</span>'), '分环境基线');
  assert.ok(html.includes('匹配环境后的基线均值 0.061') && html.includes('上涨 30 日 / 下跌 10 日'), '匹配基线与环境日数');
  assert.ok(html.includes('h5 基线按每日环境分别取上涨 / 下跌回测基线'));
  assert.ok(html.includes('<span class="n up">+0.050</span>'), '无分环境基线的分项退回混合基线');
  clean(html, 'evidence/lifecycle-regime');
  const off = { ...lc, regime_baseline: { used: false, reason: '文件缺失' }, results: { comp_rank_ew6: { by_h: { h5: { ...h5, baseline_mode: 'pooled' } } } } };
  const h2 = VIEWS.evidence({ ...live, factorLifecycle: off }, ctx('evidence'));
  assert.ok(h2.includes('分环境基线暂不可用') && h2.includes('+0.081'));
  clean(h2, 'evidence/lifecycle-regime-off');
});

test('因子生命周期看板：有数据、收集中、缺失', () => {
  const by = (mean, extra = {}) => ({ n: 25, mean, hit: 0.6, nw_t: 2.1, roll_mean: mean, gap_z: -2.4, baseline: { validation: 0.081 }, flags: [], ...extra });
  const lc = { status: 'ok', as_of: '20261120', signal_days: 25, horizons: [1, 5, 10, 20], matured: { h1: 25, h5: 20, h10: 15, h20: 5 }, roll_window: 20,
    signals: { comp_rank_ew6: '综合分 comp_rank_ew6', ivol_60: '特质波动率 ivol_60↓' },
    results: { comp_rank_ew6: { by_h: { h1: by(0.01), h5: by(0.02, { flags: ['ic_below_backtest'] }), h10: by(0.03), h20: by(0.04) } }, ivol_60: { by_h: {} } },
    alerts: [{ signal: 'comp_rank_ew6', h: 5, flag: 'ic_below_backtest' }], progress: { books_matured_periods: 3, books_required_periods: 50, tier_h5_days: 12, tier_required_days: 60 } };
  lc.style = { status: 'ok', styles: { size: '市值', value: '价值' }, note: '恒等分解', baseline_corr_note: 'Phase3 发现期：ivol_60 与 turn_20 秩相关 +0.69',
    redundancy: { days: 5, n_eff: 3.7, n_factors: 6, high_pairs: [{ a: 'ivol_60', b: 'turn_20', rho: 0.83 }] },
    results: { h5: { DOUBLE: { label: '双料王牌', days: 10, excess: 0.012, alpha: 0.004, industry: 0.001, style: { size: 0.005, value: 0.002 }, exposure: { size: 1.1, value: 0.4 }, top_industry: '银行', top_industry_share: 0.6 } } } };
  const ok = { ...live, factorLifecycle: lc };
  assert.equal(lifecycleModel(ok).status, 'ok');
  const html = VIEWS.evidence(ok, ctx('evidence'));
  assert.ok(html.includes('因子生命周期看板') && html.includes('低于回测基线') && html.includes('1 条预警') && html.includes('3/50') && html.includes('12/60'));
  assert.ok(html.includes('3.7 / 6') && html.includes('选股 alpha') && html.includes('银行'), '风格归因与冗余');
  clean(html, 'evidence/lifecycle');
  const col = { ...live, factorLifecycle: { status: 'collecting', signal_days: 1, horizons: [1, 5], matured: { h1: 0, h5: 0 }, signals: { comp_rank_ew6: '综合分' }, results: {}, alerts: [] } };
  assert.ok(VIEWS.evidence(col, ctx('evidence')).includes('无预警'));
  const miss = { ...live };
  delete miss.factorLifecycle;
  assert.ok(!VIEWS.evidence(col, ctx('evidence')).includes('涨 <span'), '收集中无分环境基线');

  assert.ok(VIEWS.evidence(miss, ctx('evidence')).includes(SOURCES.factorLifecycle.label));
});

test('发布前验证未全部通过：顶部如实标注，通过时无横幅', () => {
  const partial = { systemVerdict: { publish_validation: { status: 'partial', issues: ['ai_incomplete', 'not_publish_ready'] } } };
  const html = validationBanner(partial);
  assert.ok(html.includes('验证未全部通过') && html.includes('AI 个股分析未全部生成'));
  assert.ok(!html.includes('ai_incomplete'), '不直出内部字段名');
  assert.equal(validationBanner({ systemVerdict: { publish_validation: { status: 'passed', issues: [] } } }), '');
  assert.equal(validationBanner({ systemVerdict: {} }), '');
});

test('v4.3 退役：#/today 展示 EW6 前向影子持仓并标注口径', () => {
  const ew = JSON.parse(readFileSync(join(ROOT, 'tests/fixtures/v5-ew6/ew6_today_state.json'), 'utf-8'));
  const d = { ...demo, ew6Today: ew };
  const m = ew6Model(d);
  assert.equal(m.status, 'ok');
  assert.equal(m.holdings.length, 60);
  const html = VIEWS.today(d, ctx('today'));
  clean(html, 'ew6 today');
  assert.equal(count(html, '<tr><td class="num">'), 60);
  for (const s of ['前向验证 · 纸面记录', '非投资建议', '尚未证明超额', 'v4.3 已退役', 'forward_shadow_v1']) assert.ok(html.includes(s), s);
  assert.ok(verdictStrip(d).includes('前向验证'));
  assert.equal(tradeDate(d), ew.trade_date);
  // 合同缺失或不可用时回退到原 Top-20 展厅
  assert.equal(ew6Model({ ...demo, ew6Today: { status: 'unavailable' } }).status, 'unavailable');
  assert.ok(!VIEWS.today(demo, ctx('today')).includes('EW6 等权六因子'));
});

// ---- Core7P 盈利门控精选池（研究 / 前向未证）：今日页主研究卡
const c7pDoc = (over = {}) => ({
  schema: 'core7p_today_v1', status: 'ok', signal_date: '20261125',
  product: { name: 'Core7P 盈利门控精选池', book: 'core7p_profitable_top25', rule: '扣非为正 + 七因子', spec_hash: 'abcdef1234567890', official: false, source_status: 'ok',
    label: '研究 / 前向未证：未经前向验证的读后参数描述性展示，非投资建议；扣非为正是产品约束而非 Alpha 证据' },
  coverage: { qarp_real_dedt_cov: 0.97, acc_real_cov: 0.93, ocf_nonfin_cov: 0.9, degraded_pillars: [] },
  rollback: { rule: '60个交易日相对全池累计超额跌破-9%则退回宽基Core7P前30展示', sessions: 3, rel_excess_60d: null, triggered: false },
  friction: { lot: 100, min_commission_rmb: 5, stamp_duty_sell_bps: 5, accounts: { 100000: { names_buyable: 23, cash_drag_pct: 1.2 }, 1000000: { names_buyable: 25, cash_drag_pct: 0.1 } } },
  holdings: Array.from({ length: 25 }, (_, i) => ({
    rank: i + 1, ts_code: `60${String(100 + i).padStart(4, '0')}.SH`, code: `60${String(100 + i).padStart(4, '0')}`, name: `样本${i}`, industry: i % 5 === 0 ? '银行' : '电子',
    score_pct: 0.9, dedt_ttm: 1.5e9 + i, dedt_yoy: 0.35, rev_yoy: 0.22, roe_dedt: 0.12, ocf_ttm: i % 5 === 0 ? null : 2e9, ocf_applicable: i % 5 !== 0,
    pe_ttm: 18.2, pb: 2.1, dedt_source: i === 3 ? 'fallback_parent_netprofit' : i === 4 ? 'em_deduct_eps_derived' : 'seed_profit_dedt',
    latest_report_date: '20260930', latest_ann_date: '20261030', action: i < 20 ? 'HOLD' : 'BUY', plan_status: 'planned_T+1_open'
  })),
  ...over
});

test('Core7P：主研究卡 + 徽章 + 回退线 + EW6 防御底仓保留', () => {
  const ew = JSON.parse(readFileSync(join(ROOT, 'tests/fixtures/v5-ew6/ew6_today_state.json'), 'utf-8'));
  const d = { ...demo, ew6Today: ew, core7pToday: c7pDoc() };
  const m = core7pModel(d);
  assert.equal(m.status, 'ok');
  assert.equal(m.holdings.length, 25);
  assert.equal(m.degraded, false);
  assert.ok(ROUTE_DEPS.today.includes('core7pToday') && SOURCES.core7pToday.path === 'data/latest/core7p_today_state.json');
  const html = VIEWS.today(d, ctx('today'));
  clean(html, 'core7p today');
  assert.equal(count(html, '<tr class="c7p-row'), 25);
  for (const s of ['研究', '前向未证', '非投资建议', '扣非为正=产品约束', '回退线（-9% · 60 日相对）', '观察期 · 已记 3 个交易日', '金融股不适用', '真扣非', '推算', '回退', '整手 100 股', '滑点 10bp']) assert.ok(html.includes(s), s);
  assert.ok(html.indexOf('Core7P 盈利门控精选池') < html.indexOf('防御底仓 · EW6'), 'Core7P 为主卡，EW6 在其下');
  assert.equal(count(html, '<tr><td class="num">'), 60, 'EW6 100 只底仓表仍在（夹具 60 行）');
  assert.ok(!html.includes('数据降级'), '覆盖率正常不出降级横幅');
  assert.equal(count(html, 'c7p-fallback'), 1, '仅回退口径行被高亮');
  assert.ok(html.includes('10 万：可买 23 只'), '账户摩擦');
});

test('Core7P：覆盖率不足 / 降级支柱 → 降级横幅；回退触发横幅', () => {
  const low = { ...demo, core7pToday: c7pDoc({ coverage: { qarp_real_dedt_cov: 0.85, acc_real_cov: 0.93, ocf_nonfin_cov: 0.9, degraded_pillars: [] } }) };
  assert.equal(core7pModel(low).degraded, true);
  const h1 = VIEWS.today(low, ctx('today'));
  assert.ok(h1.includes('role="alert"') && h1.includes('数据降级') && h1.includes('85.0%'));
  const pil = { ...demo, core7pToday: c7pDoc({ coverage: { qarp_real_dedt_cov: 0.97, acc_real_cov: 0.93, degraded_pillars: ['acc'] } }) };
  assert.equal(core7pModel(pil).degraded, true);
  assert.ok(VIEWS.today(pil, ctx('today')).includes('降级支柱：acc'));
  assert.equal(core7pModel({ ...demo, core7pToday: c7pDoc({ coverage: {} }) }).degraded, true, '覆盖率缺失按降级处理');
  const trig = { ...demo, core7pToday: c7pDoc({ rollback: { rule: 'r', sessions: 70, rel_excess_60d: -0.1, triggered: true } }) };
  const h2 = VIEWS.today(trig, ctx('today'));
  clean(h2, 'core7p triggered');
  assert.ok(h2.includes('已触发回退') && h2.includes('c7p-banner block'));
  const okRel = VIEWS.today({ ...demo, core7pToday: c7pDoc({ rollback: { sessions: 70, rel_excess_60d: 0.021, triggered: false } }) }, ctx('today'));
  assert.ok(okRel.includes('未触发 · 60日相对超额 2.10%'));
});

test('Core7P 不可用 → 保持原行为（仅 EW6 / 诚实回退）', () => {
  const ew = JSON.parse(readFileSync(join(ROOT, 'tests/fixtures/v5-ew6/ew6_today_state.json'), 'utf-8'));
  for (const c of [undefined, { status: 'unavailable', reason: '尚未生成' }]) {
    const d = { ...demo, ew6Today: ew, core7pToday: c };
    assert.equal(core7pModel(d).status, c ? 'unavailable' : 'missing');
    const html = VIEWS.today(d, ctx('today'));
    assert.ok(!html.includes('c7p-row') && !html.includes('回退线'));
    assert.equal(count(html, '<tr><td class="num">'), 60);
    assert.ok(html.includes('前向验证 · 纸面记录') && !html.includes('防御底仓 · EW6'));
  }
  const none = VIEWS.today({ ...demo, core7pToday: { status: 'unavailable' } }, ctx('today'));
  assert.ok(none.includes('退役存档 · 非生产观察名单') && !none.includes('c7p-row'));
  // Core7P 可用而 EW6 缺失：仍渲染主卡并诚实提示 EW6 缺失
  const only = VIEWS.today({ ...demo, core7pToday: c7pDoc() }, ctx('today'));
  clean(only, 'core7p only');
  assert.equal(count(only, '<tr class="c7p-row'), 25);
  assert.ok(only.includes('暂不可用'));
});

test('候选页措辞：v4.3 已退役，不再称其为唯一生产口径', () => {
  const html = VIEWS.candidates(live, ctx('candidates'));
  assert.ok(!html.includes('唯一口径') && !html.includes('生产观察名单仅为'));
  assert.ok(html.includes('退役存档'));
});

test('Core7P：em_deduct_parent_netprofit、ocf < 0.85 降级、official/stale 徽章与回退折叠在 EW6 之下', () => {
  const ew = JSON.parse(readFileSync(join(ROOT, 'tests/fixtures/v5-ew6/ew6_today_state.json'), 'utf-8'));

  // em_deduct_parent_netprofit 展示为真扣非，official=false 与 stale=true 显式提示
  const emDoc = c7pDoc({ stale: true });
  emDoc.holdings[1].dedt_source = 'em_deduct_parent_netprofit';
  const hEm = VIEWS.today({ ...demo, ew6Today: ew, core7pToday: emDoc }, ctx('today'));
  clean(hEm, 'core7p em_deduct_parent_netprofit');
  assert.ok(hEm.includes('来自东财利润表“扣除非经常性损益后净利润”'), '应识别 em_deduct_parent_netprofit');
  assert.ok(hEm.includes('非正式 · 未入正式账') && hEm.includes('上期记录（滞后）'));

  // official=true, stale=false 时不显示上述警告徽章
  const offDoc = c7pDoc({ stale: false });
  offDoc.product.official = true;
  const hOff = VIEWS.today({ ...demo, ew6Today: ew, core7pToday: offDoc }, ctx('today'));
  assert.ok(!hOff.includes('非正式 · 未入正式账') && !hOff.includes('上期记录（滞后）'));

  // ocf_nonfin_cov < 0.85 触发降级，且横幅展示非金融现金流覆盖
  const lowOcf = { ...demo, ew6Today: ew, core7pToday: c7pDoc({ coverage: { qarp_real_dedt_cov: 0.97, acc_real_cov: 0.93, ocf_nonfin_cov: 0.80, degraded_pillars: [] } }) };
  assert.equal(core7pModel(lowOcf).degraded, true);
  const hOcf = VIEWS.today(lowOcf, ctx('today'));
  assert.ok(hOcf.includes('数据降级') && hOcf.includes('非金融现金流覆盖 80.0%') && hOcf.includes('85%'));

  // rollback.triggered === true 且 EW6 可用时，EW6 升为主表，Core7P 折叠于其下
  const trigEw = { ...demo, ew6Today: ew, core7pToday: c7pDoc({ rollback: { rule: 'r', sessions: 70, rel_excess_60d: -0.1, triggered: true } }) };
  const hTrig = VIEWS.today(trigEw, ctx('today'));
  clean(hTrig, 'core7p triggered with ew6');
  assert.ok(hTrig.includes('c7p-banner block') && hTrig.includes('已触发回退'));
  assert.ok(hTrig.includes('<details class="c7p-collapsed"><summary>回退线已触发：点击展开原 25 只名单（已降级，不再作为主研究卡展示）</summary>'));
  assert.ok(hTrig.indexOf('当前持仓') < hTrig.indexOf('class="c7p-collapsed"'), '回退触发时 EW6 主表应排在折叠 Core7P 之前');
});

test('Core7P：holdings:[null]/错 schema 安全降级并展示原因；Core7P 与 marketPulse XSS 全部转义', () => {
  const ew = JSON.parse(readFileSync(join(ROOT, 'tests/fixtures/v5-ew6/ew6_today_state.json'), 'utf-8'));

  // holdings: [null] 与错 schema 不抛错且不丢失原因
  for (const badDoc of [
    c7pDoc({ holdings: [null] }),
    c7pDoc({ holdings: [] }),
    c7pDoc({ schema: 'wrong_schema_v0' }),
    { status: 'unavailable', reason: '暂无最新 Core7P 产品文件<script>x</script>' }
  ]) {
    const m = core7pModel({ ...demo, core7pToday: badDoc });
    assert.equal(m.status, 'unavailable');
    const html = VIEWS.today({ ...demo, ew6Today: ew, core7pToday: badDoc }, ctx('today'));
    assert.ok(!html.includes('<script>'));
    assert.ok(html.includes('<p class="note muted">') && html.includes(esc(m.reason)));
    assert.equal(count(html, '<tr><td class="num">'), 60);
  }

  // XSS: Core7P 持仓/规则/回退/摩擦 + marketPulse close_actuals
  const xssDoc = c7pDoc({
    rollback: { rule: '<script>rb()</script>', sessions: 1, rel_excess_60d: null, triggered: false },
    coverage: { qarp_real_dedt_cov: 0.97, acc_real_cov: 0.93, ocf_nonfin_cov: 0.9, degraded_pillars: ['<img src=x onerror=alert(1)>'] },
    friction: { lot: 100, min_commission_rmb: 5, stamp_duty_sell_bps: 5, accounts: { '<svg onload=alert(1)>': { names_buyable: '"><b id=x>', cash_drag_pct: 1.2 } } }
  });
  xssDoc.product.rule = '<script>rule()</script>';
  xssDoc.product.label = '"><img src=x onerror=y>';
  xssDoc.holdings[0].name = '<script>alert("c7p")</script>';
  xssDoc.holdings[0].industry = '"><img src=x>';
  xssDoc.holdings[0].dedt_source = '<b onmouseover=alert(1)>bad</b>';
  xssDoc.holdings[0].action = '<script>act</script>';
  const hC7p = VIEWS.today({ ...demo, ew6Today: ew, core7pToday: xssDoc }, ctx('today'));
  assert.ok(!/<script|<img|<svg|<b|"><b/.test(hC7p), 'Core7P 不应出现未转义 HTML/脚本');
  assert.ok(hC7p.includes('&lt;script&gt;alert(&quot;c7p&quot;)&lt;/script&gt;'));

  const xssPulse = JSON.parse(JSON.stringify(demo));
  xssPulse.marketContext.close_actuals = {
    breadth: 0.5, avg_pct: 0.2,
    n: '<script>n</script>',
    limit_up: '"><img src=x onerror=up()>',
    limit_down: '<svg onload=dn()>'
  };
  const hPulse = VIEWS.today(xssPulse, ctx('today'));
  assert.ok(!/<script|<img|<svg onload|"><img/.test(hPulse), 'marketPulse close_actuals 必须全部转义');
  assert.ok(hPulse.includes('&lt;script&gt;n&lt;/script&gt;'));
  assert.ok(hPulse.includes('&quot;&gt;&lt;img src=x onerror=up()&gt;'));
  assert.ok(hPulse.includes('&lt;svg onload=dn()&gt;'));

  const slipDoc = c7pDoc({ friction: { lot: 100, min_commission_rmb: 5, stamp_duty_sell_bps: 5, slippage_bps: 15, accounts: { 100000: { names_buyable: 23, cash_drag_pct: 1.2 } } } });
  const hSlip = VIEWS.today({ ...demo, ew6Today: ew, core7pToday: slipDoc }, ctx('today'));
  assert.ok(hSlip.includes('滑点 15bp'));

  const xssMarket = JSON.parse(JSON.stringify(demo));
  xssMarket.marketHeatmap = {
    latest_trade_date: '20261008',
    rows: [{ trade_date: '20261008', industry_name: '银行', avg_pct_chg: 1.2, up_ratio: 0.7, market_heat_ema_5: 50, stock_count: '"><script>hm()</script>' }]
  };
  xssMarket.marketState = {
    latest_trade_date: '20261008',
    market_summary: {
      positive_sector_count: '<script>p()</script>',
      sector_count: '<img src=x onerror=s()>',
      strong_signal_sector_count: '<svg onload=ss()>',
      positive_sector_ratio: 0.6,
      average_sector_change_pct: 0.5
    }
  };
  const hMarket = VIEWS.market(xssMarket);
  assert.ok(!/<script|<img|<svg onload|"><script/.test(hMarket), 'market 视图必须全部转义');
  assert.ok(hMarket.includes('&quot;&gt;&lt;script&gt;hm()&lt;/script&gt;'));
  assert.ok(hMarket.includes('&lt;script&gt;p()&lt;/script&gt;'));
  assert.ok(hMarket.includes('&lt;img src=x onerror=s()&gt;'));
  assert.ok(hMarket.includes('&lt;svg onload=ss()&gt;'));
});

test('Core7P：matched_window（ok / warming_up）、overnight_overlay（命中 / 0 命中 / 不可用）、持仓排雷徽章与全字段 XSS 转义', () => {
  const ew = JSON.parse(readFileSync(join(ROOT, 'tests/fixtures/v5-ew6/ew6_today_state.json'), 'utf-8'));

  // 1) matched_window = ok + overnight_overlay flagged > 0 + avoid_q02 / avoid_q05 / unexpected risk string
  const okDoc = c7pDoc({
    matched_window: {
      status: 'ok',
      sessions: 2,
      from_date: '20261203',
      to_date: '20261204',
      top25_net_pct: -3.83,
      native_10_30_net_pct: -3.03,
      ew6_retain_net_pct: -1.86,
      bench_ew_pct: -3.76,
      top25_excess_pct: -0.06,
      unaligned_bench_sessions: 6,
      note: '仅统计 5 个交错子账本全部建仓后的同日期对齐净值（9.6bp 单边成本），剔除建仓预热期错位基准'
    },
    overnight_overlay: {
      available: true,
      signal_date: '20261204',
      flagged_q05_count: 2,
      flagged_q02_count: 1,
      flagged_codes: ['600100.SH', '600101.SH'],
      execution_rule: '尾盘 G1 微观排雷门（14:47 产出）：命中 q05/q02 的新开仓标的建议暂缓追买；T+1 开盘高开超 +3.0% 建议勿盲目追高'
    }
  });
  okDoc.holdings[0].overnight_risk = 'avoid_q02';
  okDoc.holdings[1].overnight_risk = 'avoid_q05';
  okDoc.holdings[2].overnight_risk = 'custom_gate_flag';
  okDoc.holdings[3].overnight_risk = null;

  const hOk = VIEWS.today({ ...demo, ew6Today: ew, core7pToday: okDoc }, ctx('today'));
  clean(hOk, 'core7p matched_window ok + overnight hit');
  assert.ok(hOk.includes('同窗口对齐净值（2 日 20261203–20261204，扣 9.6bp）：精选池'));
  for (const s of ['-3.83%', '宽基10/30', '-3.03%', '同窗口全池基准', '-3.76%', '超额', '-0.06%', '-1.86%', '剔除建仓预热期错位基准']) {
    assert.ok(hOk.includes(s), `matched_window ok 缺少: ${s}`);
  }
  assert.ok(hOk.includes('⚠️ 尾盘微观排雷命中 2 只（其中极高危 q02 1 只）'));
  assert.ok(hOk.includes('600100.SH') && hOk.includes('600101.SH'));
  assert.ok(hOk.includes('尾盘 G1 微观排雷门（14:47 产出）'));
  assert.ok(hOk.includes('尾盘高危 q02') && hOk.includes('尾盘警惕 q05') && hOk.includes('custom_gate_flag'));

  // 2) matched_window = warming_up + overnight_overlay flagged == 0
  const warmDoc = c7pDoc({
    matched_window: {
      status: 'warming_up',
      sessions: 0,
      unaligned_bench_sessions: 4,
      note: '5 个交错子账本建仓预热中（满 5 个交易日后开始同窗口对齐统计）'
    },
    overnight_overlay: {
      available: true,
      signal_date: '20261204',
      flagged_q05_count: 0,
      flagged_q02_count: 0,
      flagged_codes: [],
      execution_rule: '尾盘 G1 微观排雷门（14:47 产出）：命中 q05/q02 的新开仓标的建议暂缓追买；T+1 开盘高开超 +3.0% 建议勿盲目追高'
    }
  });
  const hWarm = VIEWS.today({ ...demo, ew6Today: ew, core7pToday: warmDoc }, ctx('today'));
  clean(hWarm, 'core7p warming_up + 0 hit');
  assert.ok(hWarm.includes('5 个交错子账本建仓预热中（满 5 个交易日后开始同窗口对齐统计）'));
  assert.ok(hWarm.includes('未对齐全池基准已记 4 日'));
  assert.ok(hWarm.includes('尾盘微观排雷 0 命中 ✓'));
  assert.ok(!hWarm.includes('⚠️ 尾盘微观排雷命中'));

  // 3) overnight_overlay available == false
  const unavailOvDoc = c7pDoc({
    overnight_overlay: {
      available: false,
      signal_date: null,
      flagged_q05_count: 0,
      flagged_q02_count: 0,
      flagged_codes: [],
      execution_rule: 'T+1 开盘高开超 +3.0% 建议暂缓追高'
    }
  });
  const hOvOff = VIEWS.today({ ...demo, ew6Today: ew, core7pToday: unavailOvDoc }, ctx('today'));
  clean(hOvOff, 'core7p overnight unavailable');
  assert.ok(hOvOff.includes('尾盘排雷未就绪') && hOvOff.includes('T+1 开盘高开超 +3.0% 建议暂缓追高'));
  assert.ok(!hOvOff.includes('尾盘微观排雷 0 命中 ✓') && !hOvOff.includes('⚠️ 尾盘微观排雷命中'));

  // 4) XSS escaping on ALL new fields (matched_window ok/warming_up, overnight_overlay available/unavailable, overnight_risk)
  const xssOk = c7pDoc({
    matched_window: {
      status: 'ok',
      sessions: '<script>sess()</script>',
      from_date: '"><img src=x onerror=fd()>',
      to_date: '<svg onload=td()>',
      top25_net_pct: '<script>p1()</script>',
      native_10_30_net_pct: -3.03,
      bench_ew_pct: -3.76,
      top25_excess_pct: -0.06,
      note: '<b onmouseover=mwn()>mwn</b>'
    },
    overnight_overlay: {
      available: true,
      flagged_q05_count: '<script>q5()</script>',
      flagged_q02_count: '<img src=x onerror=q2()>',
      flagged_codes: ['"><svg onload=fc()>'],
      execution_rule: '<script>er1()</script>'
    }
  });
  xssOk.holdings[0].overnight_risk = '<script>rk1()</script>';
  xssOk.holdings[1].overnight_risk = '"><img src=x onerror=rk2()>';
  const hXss1 = VIEWS.today({ ...demo, ew6Today: ew, core7pToday: xssOk }, ctx('today'));
  assert.ok(!/<script|<img|<svg|<b |"><b|"><svg|"><img/.test(hXss1), 'matched_window(ok)/overnight_overlay/overnight_risk XSS 必须全部转义');
  for (const escaped of [
    '&lt;script&gt;sess()&lt;/script&gt;',
    '&quot;&gt;&lt;img src=x onerror=fd()&gt;',
    '&lt;svg onload=td()&gt;',
    '&lt;b onmouseover=mwn()&gt;mwn&lt;/b&gt;',
    '&lt;script&gt;q5()&lt;/script&gt;',
    '&lt;img src=x onerror=q2()&gt;',
    '&quot;&gt;&lt;svg onload=fc()&gt;',
    '&lt;script&gt;er1()&lt;/script&gt;',
    '&lt;script&gt;rk1()&lt;/script&gt;',
    '&quot;&gt;&lt;img src=x onerror=rk2()&gt;'
  ]) {
    assert.ok(hXss1.includes(escaped), `缺少转义片段: ${escaped}`);
  }

  const xssWarm = c7pDoc({
    matched_window: {
      status: 'warming_up',
      sessions: 0,
      unaligned_bench_sessions: '<script>ub()</script>',
      note: '"><img src=x onerror=wn()>'
    },
    overnight_overlay: {
      available: false,
      execution_rule: '<svg onload=er2()>'
    }
  });
  const hXss2 = VIEWS.today({ ...demo, ew6Today: ew, core7pToday: xssWarm }, ctx('today'));
  assert.ok(!/<script|<img|<svg|<b |"><b|"><img/.test(hXss2), 'matched_window(warming_up)/overnight_overlay(false) XSS 必须全部转义');
  assert.ok(hXss2.includes('&lt;script&gt;ub()&lt;/script&gt;'));
  assert.ok(hXss2.includes('&quot;&gt;&lt;img src=x onerror=wn()&gt;'));
  assert.ok(hXss2.includes('&lt;svg onload=er2()&gt;'));
});

process.on('exit', () => console.log(`\n${passed} passed${process.exitCode ? ', FAILURES above' : ''}`));
