// v5/views.js — 六个路由视图（model → HTML 字符串）。
import { esc, fmt, pct, ratio, badge, toneOf, panel, missing, kv, meter, stat, bars, line, spark, ageBadge, dateCn, dualLine } from './ui.js';
import { top20Model, ew6Model, core7pModel, reviewSeries, tradeDate, SOURCES, challengerModel, arenaModel, doublePassModel, lifecycleModel, cohortModel } from './data.js';
import { showroom } from './top20.js';

const arr = (v) => (Array.isArray(v) ? v : []);
const need = (d, key, fn) => (d[key] ? fn(d[key]) : missing(SOURCES[key].label));

// ---------------------------------------------------------------- 共用分区

function marketPulse(d) {
  const mc = d.marketContext || {};
  const ca = mc.close_actuals || {};
  const snap = d.marketState?.session_snapshot || d.marketState?.midday?.session_snapshot || {};
  const idx = ['shanghai', 'shenzhen', 'chinext'].map((k) => snap[k]).filter(Boolean)
    .map((s) => `<div class="idx"><span>${esc(s.label)}</span><b class="n">${fmt(s.close, 2)}</b>${pct(s.change_pct)}</div>`).join('');
  return panel({
    title: '市场脉搏',
    sub: mc.market_position || '',
    meta: ageBadge(mc.trade_date, tradeDate(d)),
    body: `${idx ? `<div class="idx-row">${idx}</div>` : ''}
    <div class="stats">${stat('上涨占比', ratio(ca.breadth), `${esc(ca.n ?? '—')} 只`)}${stat('涨停 / 跌停', `<span class="n up">${esc(ca.limit_up ?? '—')}</span> / <span class="n down">${esc(ca.limit_down ?? '—')}</span>`)}${stat('平均涨跌', pct(ca.avg_pct))}${stat('市场周期', esc(mc.market_cycle || '—'))}</div>
    ${mc.external_factors?.summary ? `<p class="note">外盘：${esc(mc.external_factors.summary)}</p>` : ''}
    ${mc.policy ? `<p class="note">策略口径：${esc(mc.policy)}</p>` : ''}`
  });
}

function gatePipeline(d) {
  const g = d.systemVerdict?.gates || {};
  const CN = { freshness_gate: '数据新鲜度', market_gate: '市场环境', strategy_gate: '策略门槛', candidate_gate: '候选质量' };
  const steps = Object.entries(g).map(([k, v]) => `<li class="step g-${toneOf(v.status)}"><i></i><div><b>${esc(CN[k] || k)}</b>${badge(v.status || '—', toneOf(v.status))}<p>${esc(v.summary || '')}</p>${arr(v.blockers).length ? `<p class="blk">${arr(v.blockers).map(esc).join('；')}</p>` : ''}</div></li>`).join('');
  const fa = d.systemVerdict?.final_action || {};
  return panel({
    title: '决策闸门',
    sub: '新鲜度 → 市场 → 策略 → 候选',
    body: steps ? `<ol class="pipe">${steps}</ol>${fa.next_step?.message ? `<p class="note">下一步：${esc(fa.next_step.message)}</p>` : ''}` : missing(SOURCES.systemVerdict.label)
  });
}

function evidenceMini(d) {
  const r = reviewSeries(d);
  const ev = d.strategyEvaluation?.strategies || {};
  const ctl = ev.prebreakout_v43_control || Object.values(ev)[0];
  return panel({
    title: '策略健康',
    sub: '前瞻样本与近 20 日表现',
    body: `${ctl ? `<div class="prog"><span>${esc(ctl.strategy_name)} 前瞻样本</span>${meter(ctl.sample_trade_days, ctl.required_trade_days || 60, { label: `${ctl.sample_trade_days ?? 0}/${ctl.required_trade_days || 60} 交易日` })}${badge(ctl.effectiveness_status === 'not_validated' ? '尚未验证' : ctl.effectiveness_status, ctl.effectiveness_status === 'validated' ? 'pass' : 'warn')}</div>` : ''}
    ${r.days ? `<div class="stats">${stat('近20日次日均值', pct(r.avgRet20))}${stat('近20日命中率', r.avgHit20 !== null ? `${fmt(r.avgHit20, 1)}%` : '—')}</div>${spark(r.series.slice(-40).map((s) => s.cum))}<p class="note">累计曲线为 Top-20 等权次日净收益复利（含 0.3% 双边成本），${r.days} 个信号日。</p>` : missing(SOURCES.reviewTrack.label)}
    <a class="more" href="#/evidence">查看完整验证 →</a>`
  });
}

function freshness(d) {
  const ref = tradeDate(d);
  const src = d.runManifest?.sources || {};
  const CN = { market_generated_at: '晨判', midday_generated_at: '午盘', orchestrator_generated_at: '选股编排', ai_publish_generated_at: 'AI 分析', review_generated_at: '复盘', validation_report_generated_at: '校验', recommendation_db_generated_at: '推荐库', research_generated_at: '研究' };
  const rows = Object.entries(src).sort((a, b) => String(a[1]).localeCompare(String(b[1])))
    .map(([k, v]) => `<li><span>${esc(CN[k] || k)}</span><time>${esc(String(v).slice(5, 16))}</time></li>`).join('');
  const rm = d.runManifest || {};
  const flags = [['校验', rm.validation_ok], ['AI 完整', rm.ai_complete], ['可发布', rm.publish_ready]]
    .map(([k, v]) => badge(k, v === true ? 'pass' : v === false ? 'block' : 'mute')).join('');
  return panel({ title: '数据血缘', sub: `交易日 ${dateCn(ref)}`, body: `<div class="flags">${flags}</div><ol class="tl">${rows}</ol>` });
}

const demoHref = (ctx) => (ctx.demoAvailable && !ctx.demo ? `#/${ctx.route}?demo=live` : '');

// ---------------------------------------------------------------- 视图

function ew6Parts(m, title = '') {
  const doc = m.doc;
  const p = doc.product || {};
  const b = doc.book || {};
  const lg = doc.ledger || {};
  const v43 = doc.v43 || {};
  const rows = m.holdings.map((h) => `<tr><td class="num">${esc(h.rank)}</td><td><b>${esc(h.name || '—')}</b> <code>${esc(h.code)}</code></td><td>${esc(h.industry || '—')}</td><td>${meter(h.score_pct, 1, { label: h.score_pct === null || h.score_pct === undefined ? '—' : `${fmt(h.score_pct * 100, 1)}%` })}</td></tr>`).join('');
  const inds = m.industries.slice(0, 12).map(([k, n]) => `<li><span>${esc(k)}</span>${meter(n, m.industries[0][1])}<b>${n}</b></li>`).join('');
  const head = `<section class="arena-h"><div class="arena-t"><div class="card-tags">${badge('前向验证 · 纸面记录', 'info')}${badge('非投资建议', 'warn')}${badge('尚未证明超额', 'mute')}</div>
    <h1>${esc(title || p.name || 'EW6 前向影子持仓')} <small>信号日 ${dateCn(doc.signal_date)} · ${esc(b.size)} 只等权</small></h1>
    <p>${esc(p.label || '')}</p></div></section>`;
  const table = panel({ title: '当前持仓', sub: `本期调仓信号日 ${dateCn(b.rebalance_signal_date)}，${dateCn(b.entry_date)} 开盘建仓 · 按信号日综合分排名`,
    body: `<table class="tbl compact"><thead><tr><th class="num">#</th><th>股票</th><th>行业</th><th>综合分位</th></tr></thead><tbody>${rows}</tbody></table>` });
  const side = [
    panel({ title: '账本口径', body: kv([['合同', `<code>${esc(p.contract || '')}</code>`], ['规则', esc(p.rule || '')], ['下次调仓信号日', dateCn(b.next_rebalance_signal_date)], ['正式记账', `${esc(lg.official_records)} 个交易日（${dateCn(lg.first_signal_date)} 起）`], ['数据源', esc(lg.data_sources || '')]]) + `<p class="note">${esc(b.note || '')}</p>` }),
    panel({ title: '行业分布', sub: `前 ${Math.min(12, m.industries.length)} 个行业`, body: `<ul class="hbars">${inds}</ul>` }),
    panel({ title: 'v4.3 已退役', body: `<p>${esc(v43.note || '')}</p>${kv([['退役日期', esc(String(v43.retired_at || '').slice(0, 10))], ['最后信号日', dateCn(v43.last_signal_date)]])}<p class="note">历史记录已完整归档；「验证」页仍保留过往统计。</p>` })
  ].join('');
  return { head, table, side };
}

function ew6Today(m, note = '') {
  const { head, table, side } = ew6Parts(m);
  return `<div class="layout-today"><div class="col-main">${note ? `<p class="note muted">${esc(note)}</p>` : ''}${head}${table}</div><div class="col-side">${side}</div></div>`;
}

// ---- Core7P 盈利门控精选池（研究 / 前向未证）。扣非为正是产品约束，不是 Alpha 证据；EW6 作为防御底仓保留在其下。
const C7P_SRC = {
  seed_profit_dedt: ['真扣非', 'pass', '来自利润表“扣除非经常性损益后净利润”'],
  em_deduct_parent_netprofit: ['真扣非', 'pass', '来自东财利润表“扣除非经常性损益后净利润”'],
  em_deduct_eps_derived: ['推算', 'info', '由扣非每股收益与股本推算，非财报直接披露值'],
  fallback_parent_netprofit: ['回退', 'warn', '回退口径：用归母净利润代替扣非，未剔除非经常性损益，需谨慎']
};
const C7P_PLAN = { 'planned_T+1_open': 'T+1 开盘' };
const C7P_ACTION = { HOLD: '持有', BUY: '买入' };
const yi = (v) => (v === null || v === undefined || v === '' || !Number.isFinite(+v) ? '—' : fmt(+v / 1e8, 2));
const yoy = (v) => (v === null || v === undefined || v === '' || !Number.isFinite(+v) ? '<span class="n flat">—</span>' : pct(+v * 100, 1));

function core7pRollback(m) {
  const rb = m.rollback || {};
  const rel = rb.rel_excess_60d;
  const hasRel = rel !== null && rel !== undefined && Number.isFinite(+rel);
  const rule = esc(rb.rule || '60 个交易日相对全池累计超额跌破 -9% 则退回宽基 Core7P 前 30 展示');
  let tone = 'info';
  let state = badge(`观察期 · 已记 ${rb.sessions ?? 0} 个交易日`, 'mute');
  let note = '60 日相对超额样本尚不足，回退线暂不可判定。';
  if (rb.triggered === true) {
    tone = 'block';
    state = badge('已触发回退', 'block');
    note = '已触发：本精选池应退回宽基 Core7P 前 30 展示，不再作为精选口径。';
  } else if (hasRel) {
    tone = +rel <= -0.06 ? 'warn' : 'info';
    state = badge(`未触发 · 60日相对超额 ${(+rel * 100).toFixed(2)}%`, +rel <= -0.06 ? 'warn' : 'pass');
    note = '距 -9% 回退线仍有空间。';
  }
  return `<div class="c7p-banner ${tone}"><strong>回退线（-9% · 60 日相对）</strong>${state}<span>${rule}。${esc(note)}</span></div>`;
}

function core7pDegraded(m) {
  if (!m.degraded) return '';
  const c = m.coverage || {};
  const pc = (v) => (v === null || v === undefined || !Number.isFinite(+v) ? '缺失' : `${(+v * 100).toFixed(1)}%`);
  const ps = arr(c.degraded_pillars);
  return `<div class="c7p-banner warn" role="alert"><strong>数据降级</strong>${badge('覆盖率不足', 'warn')}<span>真扣非覆盖 ${pc(c.qarp_real_dedt_cov)}、应计质量覆盖 ${pc(c.acc_real_cov)}（阈值 90%）、非金融现金流覆盖 ${pc(c.ocf_nonfin_cov)}（阈值 85%）${ps.length ? `；降级支柱：${esc(ps.join('、'))}` : ''}。部分名次依赖回退/推算口径，请降低对排序的信任。</span></div>`;
}

function core7pMatchedWindow(m) {
  const mw = m.doc?.matched_window;
  if (!mw || typeof mw !== 'object') return '';
  const hasSessions = Number.isFinite(+mw.sessions) ? +mw.sessions > 0 : Boolean(mw.sessions);
  if (mw.status === 'ok' && hasSessions) {
    const ew6Part = mw.ew6_retain_net_pct !== null && mw.ew6_retain_net_pct !== undefined ? ` · EW6留存15/30 ${pct(mw.ew6_retain_net_pct)}` : '';
    const notePart = mw.note ? ` ${esc(mw.note)}` : '';
    return `<div class="c7p-banner info"><strong>同窗口对齐净值</strong>${badge(`${mw.sessions} 日对齐`, 'info')}<span>同窗口对齐净值（${esc(mw.sessions)} 日 ${esc(mw.from_date)}–${esc(mw.to_date)}，扣 9.6bp）：精选池 ${pct(mw.top25_net_pct)} · 宽基10/30 ${pct(mw.native_10_30_net_pct)} · 同窗口全池基准 ${pct(mw.bench_ew_pct)}（超额 ${pct(mw.top25_excess_pct)}）${ew6Part}。${notePart}</span></div>`;
  }
  if (mw.status === 'warming_up') {
    const note = esc(mw.note || '5 个交错子账本建仓预热中（满 5 个交易日后开始同窗口对齐统计）');
    const unaligned = mw.unaligned_bench_sessions !== null && mw.unaligned_bench_sessions !== undefined && mw.unaligned_bench_sessions !== 0
      ? `（未对齐全池基准已记 ${esc(mw.unaligned_bench_sessions)} 日）`
      : '';
    return `<div class="c7p-banner info"><strong>同窗口对齐净值</strong>${badge('建仓预热中', 'mute')}<span>${note}${unaligned}</span></div>`;
  }
  return '';
}

function core7pOvernightOverlay(m) {
  const ov = m.doc?.overnight_overlay;
  if (!ov || typeof ov !== 'object') return '';
  const rule = ov.execution_rule ? esc(ov.execution_rule) : '';
  if (ov.available === true) {
    const hasHits = Number.isFinite(+ov.flagged_q05_count) ? +ov.flagged_q05_count > 0 : Boolean(ov.flagged_q05_count);
    if (hasHits) {
      const codes = arr(ov.flagged_codes).map((c) => `<code>${esc(c)}</code>`).join('、');
      return `<div class="c7p-banner warn" role="status"><strong>尾盘风控与执行</strong><span class="b b-warn">⚠️ 尾盘微观排雷命中 ${esc(ov.flagged_q05_count)} 只（其中极高危 q02 ${esc(ov.flagged_q02_count ?? 0)} 只）</span><span>${codes ? `命中标的：${codes}。` : ''}${rule}</span></div>`;
    }
    return `<div class="c7p-banner info"><strong>尾盘风控与执行</strong><span class="b b-pass">尾盘微观排雷 0 命中 ✓</span><span>${rule}</span></div>`;
  }
  return `<div class="c7p-banner"><strong>尾盘风控与执行</strong>${badge('尾盘排雷未就绪', 'mute')}<span>当日尾盘信号暂不可用${rule ? `；${rule}` : ''}</span></div>`;
}

function core7pRiskBadge(risk) {
  if (risk === null || risk === undefined || risk === '') return '';
  if (risk === 'avoid_q02') return badge('尾盘高危 q02', 'block', '尾盘 G1 微观排雷命中极高危 q02 分位，新开仓建议暂缓追买');
  if (risk === 'avoid_q05') return badge('尾盘警惕 q05', 'warn', '尾盘 G1 微观排雷命中 q05 分位，新开仓建议暂缓追买');
  return badge(String(risk), 'warn');
}

function core7pFriction(m) {
  const f = m.friction || {};
  const accts = Object.entries(f.accounts || {}).sort((a, b) => +a[0] - +b[0])
    .map(([k, v]) => `${Number.isFinite(+k) && +k >= 10000 ? `${+k / 10000} 万` : esc(k)}：可买 ${esc(v?.names_buyable ?? '—')} 只、现金拖累 ${v?.cash_drag_pct === null || v?.cash_drag_pct === undefined ? '—' : `${fmt(v.cash_drag_pct, 1)}%`}`).join(' ｜ ');
  return `<div class="friction-note"><strong>交易摩擦（真实账户口径）</strong>整手 ${esc(f.lot ?? 100)} 股；单笔最低佣金 ¥${esc(f.min_commission_rmb ?? 5)}；卖出印花税 ${esc(f.stamp_duty_sell_bps ?? 5)}bp；滑点 ${esc(f.slippage_bps ?? 10)}bp。${accts ? `<br>${accts}` : ''}</div>`;
}

function core7pTable(m) {
  const rows = m.holdings.map((h) => {
    const src = C7P_SRC[h.dedt_source] || [h.dedt_source || '—', 'mute', ''];
    const ocf = h.ocf_applicable === false ? '<span class="muted">金融股不适用</span>' : yi(h.ocf_ttm);
    const plan = [C7P_ACTION[h.action] || h.action, C7P_PLAN[h.plan_status] || h.plan_status].filter(Boolean).map(esc).join(' · ') || '—';
    const risk = core7pRiskBadge(h.overnight_risk);
    return `<tr class="c7p-row${h.dedt_source === 'fallback_parent_netprofit' ? ' c7p-fallback' : ''}"><td class="num">${esc(h.rank)}</td><td><b>${esc(h.name || '—')}</b> <code>${esc(h.code)}</code>${risk ? ` ${risk}` : ''}</td><td>${esc(h.industry || '—')}</td><td class="num">${yi(h.dedt_ttm)}</td><td class="num">${yoy(h.dedt_yoy)}</td><td class="num">${yoy(h.rev_yoy)}</td><td class="num">${ratio(h.roe_dedt)}</td><td class="num">${ocf}</td><td class="num">${fmt(h.pe_ttm, 1)} / ${fmt(h.pb, 2)}</td><td>${badge(src[0], src[1], src[2])}</td><td>${dateCn(h.latest_report_date)}<small class="c7p-sub">公告 ${dateCn(h.latest_ann_date)}</small></td><td>${plan}</td></tr>`;
  }).join('');
  const th = ['#', '股票', '行业', '扣非TTM(亿)', '扣非同比', '营收同比', '扣非ROE', '经营现金流(亿)', 'PE / PB', '扣非来源', '财报期 / 公告日', '计划'];
  const head = th.map((t, i) => `<th${[0, 3, 4, 5, 6, 7, 8].includes(i) ? ' class="num"' : ''}>${esc(t)}</th>`).join('');
  return panel({ title: '精选池 · 扣非为正', sub: `信号日 ${dateCn(m.doc.signal_date)} · ${m.holdings.length} 只 · 主板/创业板`,
    body: `<div style="overflow-x:auto"><table class="tbl compact"><thead><tr>${head}</tr></thead><tbody>${rows}</tbody></table></div>` });
}

function core7pToday(m, e) {
  const doc = m.doc;
  const p = doc.product || {};
  const nFallback = m.holdings.filter((h) => h.dedt_source === 'fallback_parent_netprofit').length;
  const head = `<section class="arena-h"><div class="arena-t"><div class="card-tags">${badge('研究', 'info')}${badge('前向未证', 'mute')}${badge('非投资建议', 'warn')}${badge('扣非为正=产品约束', 'mute', '扣非为正是入选的产品约束，不是 Alpha 证据')}${!m.official ? badge('非正式 · 未入正式账', 'warn') : ''}${m.stale ? badge('上期记录（滞后）', 'warn') : ''}${m.degraded ? badge('数据降级', 'warn') : ''}${nFallback ? badge(`${nFallback} 只回退口径`, 'warn') : ''}</div>
    <h1>${esc(p.name || 'Core7P 盈利门控精选池')} <small>信号日 ${dateCn(doc.signal_date)} · ${m.holdings.length} 只</small></h1>
    <p>${esc(p.label || '')}</p>${p.rule ? `<p>规则：${esc(p.rule)}</p>` : ''}</div></section>`;
  const cov = m.coverage || {};
  const pc = (v) => (v === null || v === undefined || !Number.isFinite(+v) ? '—' : `${(+v * 100).toFixed(1)}%`);
  const covPanel = panel({ title: '数据覆盖率', sub: m.degraded ? '降级' : '正常', body: kv([['真扣非覆盖', pc(cov.qarp_real_dedt_cov)], ['应计质量覆盖', pc(cov.acc_real_cov)], ['非金融现金流覆盖', pc(cov.ocf_nonfin_cov)], ['降级支柱', esc(arr(cov.degraded_pillars).join('、') || '无')], ['产品文件', esc(p.official ? '正式记账' : '研究预览（未正式记账）')], ['规格哈希', `<code>${esc(String(p.spec_hash || '—').slice(0, 12))}</code>`]]) });
  const mwBanner = core7pMatchedWindow(m);
  const ovBanner = core7pOvernightOverlay(m);
  const rbBanner = core7pRollback(m);
  const degBanner = core7pDegraded(m);
  if (m.rollback?.triggered === true) {
    const collapsed = `<details class="c7p-collapsed"><summary>回退线已触发：点击展开原 25 只名单（已降级，不再作为主研究卡展示）</summary>${mwBanner}${ovBanner}${core7pTable(m)}${core7pFriction(m)}</details>`;
    if (e.status === 'ok') {
      const w = ew6Parts(e);
      return `<div class="layout-today"><div class="col-main">${rbBanner}${degBanner}${w.head}${w.table}<div class="c7p-sep">已回退研究卡 · Core7P（已折叠）</div>${head}${collapsed}</div><div class="col-side">${w.side}${covPanel}</div></div>`;
    }
    return `<div class="layout-today"><div class="col-main">${head}${rbBanner}${degBanner}${collapsed}<div class="c7p-sep">防御底仓 · EW6</div>${missing(SOURCES.ew6Today.label)}</div><div class="col-side">${covPanel}</div></div>`;
  }
  if (e.status !== 'ok') {
    return `<div class="layout-today"><div class="col-main">${head}${mwBanner}${ovBanner}${rbBanner}${degBanner}${core7pTable(m)}${core7pFriction(m)}<div class="c7p-sep">防御底仓 · EW6</div>${missing(SOURCES.ew6Today.label)}</div><div class="col-side">${covPanel}</div></div>`;
  }
  const w = ew6Parts(e, '防御底仓 · EW6');
  return `<div class="layout-today"><div class="col-main">${head}${mwBanner}${ovBanner}${rbBanner}${degBanner}${core7pTable(m)}${core7pFriction(m)}<div class="c7p-sep">防御底仓 · EW6（100 只等权，保留作对照与底仓）</div>${w.head}${w.table}</div><div class="col-side">${covPanel}${w.side}</div></div>`;
}

export function today(d, ctx) {
  const c = core7pModel(d);
  const e = ew6Model(d);
  if (c.status === 'ok') return core7pToday(c, e);
  if (e.status === 'ok') return ew6Today(e, c.status === 'unavailable' ? c.reason : '');
  const m = top20Model(d);
  return `<div class="layout-today">
  <div class="col-main"><p class="prod-note">${badge('EW6 前向影子持仓暂不可用', 'warn')}${badge('退役存档 · 非生产观察名单', 'mute')} 零付费前向影子（EW6）当前持仓数据不可用，此处不提供生产观察名单。v4.3 已于 2026-11-20 退役并归档，其历史统计仍保留在「验证」页；下方名单（如有）仅为退役存档，不是生产观察名单，仅供回看、不构成投资建议。</p>${showroom(m, { mode: ctx.mode, demoHref: demoHref(ctx), full: true })}</div>
  <div class="col-side">${marketPulse(d)}${gatePipeline(d)}${evidenceMini(d)}${freshness(d)}</div></div>`;
}

export function candidates(d, ctx) {
  const m = challengerModel(d);
  const doc = m.doc || {};
  const st = doc.strategy || {};
  const vg = doc.veto_gate || {};
  const hb = doc.hold_book || {};
  const dl = m.delta || {};
  const cnt = dl.counts || {};
  const q = ctx.demo ? '&demo=live' : '';
  const chip = (x, href, extra = '') => `<a class="dchip" href="${esc(href)}"><b>${esc(x.name)}</b><code>${esc(x.code)}</code>${extra}</a>`;
  const champ = top20Model(d);
  const header = `<section class="arena-h">
    <div class="arena-t"><div class="card-tags"><span class="b b-warn">探索性影子基准</span>${badge('未验证', 'block')}${badge('样本短', 'mute')}${badge('统计不显著', 'mute')}</div><h1>v4.4 影子基准 <small>探索性对照 · 非生产继任者 · ${esc(st.holding_period_days || 5)} 日持仓</small></h1>
    <p>${esc(doc.honesty_banner || '影子策略 · 仅研究观察 · 非买入建议。')} v4.3 已于 2026-11-20 退役并归档，本页对照的是退役存档基准；本页名单不进入任何生产决策。v4.4 同时改变了因子权重、持仓周期与否决门，属于混杂实验，无法归因到单一改动。</p></div>
    <div class="arena-vs"><a href="#/today${ctx.demo ? '?demo=live' : ''}" class="vs-side champ"><em>退役存档 · v4.3 基准</em><b>${esc(champ.strategyName || 'v4.3')}</b><span>${champ.stocks.length} 只 · 信号日 ${dateCn(champ.signalDate)}</span></a>
    <span class="vs">VS</span>
    <div class="vs-side chal"><em>影子基准 · 探索性</em><b>v4.4 否决门 · 5 日持有</b><span>${m.stocks.length} 只 · 信号日 ${dateCn(doc.trade_date)}${m.aligned ? '' : ' · ' + badge('与生产信号日不一致', 'warn')}</span></div></div></section>`;
  const deltaStrip = m.stocks.length ? `<section class="delta">
    <div class="dcol d-cons"><h3>共同入选 <span>Consensus</span><b>${cnt.consensus ?? 0}</b></h3><p>两套策略同时选中</p><div class="dchips">${arr(dl.consensus).map((x) => chip(x, `#/candidates?s=${x.code}${q}`, `<small>生产#${esc(x.champion_rank ?? '—')} → 影子#${esc(x.challenger_rank ?? '—')}</small>`)).join('') || '<p class="muted">无</p>'}</div></div>
    <div class="dcol d-only"><h3>仅影子入选 <span>Shadow-only</span><b>${cnt.challenger_only ?? 0}</b></h3><p>仅 v4.4 选中，不在生产名单内（不代表已验证的超额）</p><div class="dchips">${arr(dl.challenger_only).map((x) => chip(x, `#/candidates?s=${x.code}${q}`, `<small>分位 ${fmt((x.challenger_pct ?? 0) * 100, 1)}%</small>`)).join('') || '<p class="muted">无</p>'}</div></div>
    <div class="dcol d-out"><h3>仅生产入选 <span>Production-only</span><b>${(cnt.vetoed ?? 0) + (cnt.ranked_out ?? 0)}</b></h3><p>生产入选但 v4.4 未选：否决门剔除 ${cnt.vetoed ?? 0} 只 · 排序未入选 ${cnt.ranked_out ?? 0} 只</p><div class="dchips">${arr(dl.champion_excluded).map((x) => chip(x, `#/today?s=${x.code}${q}`, `<small>${x.reason === 'vetoed' ? `否决 · 分位 ${fmt((x.challenger_pct ?? 0) * 100, 1)}%` : '排序未入选'} · 生产#${esc(x.champion_rank ?? '—')}</small>`)).join('') || '<p class="muted">无</p>'}</div></div>
  </section>` : '';
  const empty = m.status === 'missing'
    ? `<strong>影子基准数据暂不可用</strong><p>数据源「${esc(SOURCES.v44Challenger.label)}」未发布。</p>`
    : `<strong>v4.4 影子名单尚未生成</strong><p>${esc(m.reason || '影子策略将在下一次收盘后运行时产出名单。')}</p>`;
  const room = showroom({ stocks: m.stocks, counts: {}, maintenance: m.maintenance, signalDate: doc.trade_date || '' }, {
    mode: ctx.mode, full: true, title: '影子基准 Top-20', sub: `${st.name || 'v4.4 影子策略'} · 仅研究观察`, id: 'challenger', cls: 'showroom chal-room',
    countsHtml: `<span class="cnt"><b>${cnt.consensus ?? 0}</b>共同</span><span class="cnt"><b>${cnt.challenger_only ?? 0}</b>仅影子</span>`,
    emptyMsg: empty
  });
  const fw = Object.entries(st.factor_weights || {}).sort((a, b) => b[1] - a[1])
    .map(([k, v]) => `<li><span>${esc(k.replace(/[（(].*$/, ''))}</span>${meter(v, 0.3)}<b>${fmt(v * 100, 1)}%</b></li>`).join('');
  const notes = Object.entries(st.factor_notes || {}).map(([k, v]) => [({ core: '纯化核心', vpd_20: '量价背离 VPD', smf_20_rev: '聪明钱反转 SMF', veto: '否决门', booster: '增强排序' })[k] || k, esc(v)]);
  return `<div class="layout-wide arena">${header}${deltaStrip}${room}
  <div class="row3">
  ${panel({ title: '影子模型（挑战者综合分）', sub: `challenger v${esc(st.challenger_version || '—')}`, body: notes.length ? kv(notes) : missing(SOURCES.v44Challenger.label) })}
  ${panel({ title: '否决门与持仓簿', body: doc.veto_gate ? kv([['否决门状态', badge(vg.status || '—', toneOf(vg.status))], ['当日全市场', `<span class="n">${esc(vg.scored ?? '—')}/${esc(vg.universe ?? '—')}</span> 已评分`], ['后 25% 否决', `<span class="n">${esc(vg.vetoed ?? '—')}</span> 只`], ['候选中被否决', `<span class="n">${esc(vg.vetoed_candidates ?? '—')}</span> 只`], ['调仓日', dateCn(hb.rebalance_date)], ['持有进度', `第 ${esc(hb.hold_day ?? '—')}/${esc(hb.hold_days ?? '—')} 日`]]) : missing(SOURCES.v44Challenger.label) })}
  ${panel({ title: 'v4.4 因子权重', sub: arr(st.dropped_factors).length ? `已剔除：${arr(st.dropped_factors).join('、')}` : '', body: fw ? `<ul class="hbars">${fw}</ul>` : missing(SOURCES.v44Challenger.label) })}
  </div></div>`;
}

export function market(d) {
  const ms = d.marketState || {};
  const sum = ms.market_summary || {};
  const snap = ms.session_snapshot || ms.midday?.session_snapshot || {};
  const idx = Object.values(snap).filter((s) => s && s.label)
    .map((s) => `<div class="idx big"><span>${esc(s.label)}</span><b class="n">${fmt(s.close, 2)}</b>${pct(s.change_pct)}<small>${esc(s.source_kind === 'exact_close' ? '收盘' : s.source_kind || '')} · ${dateCn(s.as_of)}</small></div>`).join('');
  const sec = (rows) => `<table class="tbl compact"><thead><tr><th>行业</th><th class="num">涨跌</th><th class="num">上涨占比</th><th class="num">热度</th><th>趋势</th></tr></thead><tbody>${arr(rows).map((r) => `<tr><td>${esc(r.industry || r.industry_name)}</td><td class="num">${pct(r.avg_pct_chg)}</td><td class="num">${ratio(r.up_ratio)}</td><td class="num">${fmt(r.market_heat ?? r.market_heat_ema_5, 2)}</td><td>${esc(r.trend_signal || '')}</td></tr>`).join('')}</tbody></table>`;
  const hm = d.marketHeatmap;
  const hmRows = arr(hm?.rows).filter((r) => r.trade_date === hm.latest_trade_date)
    .sort((a, b) => (b.market_heat_ema_5 ?? 0) - (a.market_heat_ema_5 ?? 0));
  const tiles = hmRows.map((r) => {
    const v = +r.avg_pct_chg || 0;
    return `<div class="tile ${v > 0 ? 'up' : v < 0 ? 'down' : 'flat'}" style="--a:${Math.min(1, Math.abs(v) / 3).toFixed(2)}" title="${esc(r.industry_name)} ${v.toFixed(2)}% · 上涨 ${ratio(r.up_ratio)} · ${esc(r.stock_count ?? '—')} 只"><span>${esc(r.industry_name)}</span><b>${v > 0 ? '+' : ''}${v.toFixed(2)}</b></div>`;
  }).join('');
  const mv = ms.midday?.market_view_midday || {};
  const acts = arr(ms.industry_actions).slice(0, 8).map((a) => `<li>${badge(a.action, a.action === '增配' ? 'up' : a.action === '回避' || a.action === '减配' ? 'down' : 'mute')}<b>${esc(a.industry)}</b><span>${esc(a.action_summary || a.reason || '')}</span></li>`).join('');
  return `<div class="layout-wide">
  ${panel({ title: '指数快照', meta: ageBadge(ms.latest_trade_date, tradeDate(d)), body: idx ? `<div class="idx-grid">${idx}</div>` : missing(SOURCES.marketState.label) })}
  <div class="row2">
  ${panel({ title: '行业热力', sub: hm ? `${hmRows.length} 个行业 · 按 5 日热度排序` : '', meta: hm ? ageBadge(hm.latest_trade_date, tradeDate(d)) : '', body: tiles ? `<div class="heatmap">${tiles}</div>` : missing(SOURCES.marketHeatmap.label) })}
  ${panel({ title: '行业广度', body: `<div class="stats">${stat('上涨行业', `${esc(sum.positive_sector_count ?? '—')}/${esc(sum.sector_count ?? '—')}`, ratio(sum.positive_sector_ratio))}${stat('强信号行业', esc(sum.strong_signal_sector_count ?? '—'))}${stat('行业均涨跌', pct(sum.average_sector_change_pct))}</div>${mv.summary ? `<h4 class="h4">午盘观点</h4><p class="note">${esc(mv.summary)}</p>` : ''}${mv.action_advice ? `<p class="note">${esc(mv.action_advice)}</p>` : ''}` })}
  </div>
  <div class="row2">
  ${panel({ title: '领涨行业', body: ms.top_market_sectors ? sec(ms.top_market_sectors) : missing(SOURCES.marketState.label) })}
  ${panel({ title: '领跌行业', body: ms.bottom_market_sectors ? sec(ms.bottom_market_sectors) : missing(SOURCES.marketState.label) })}
  </div>
  ${acts ? panel({ title: '行业动作', sub: '市场主线 × 策略覆盖', body: `<ul class="acts">${acts}</ul>` }) : ''}
  </div>`;
}

const P = (v, dg = 2) => (v === null || v === undefined || !Number.isFinite(+v) ? '<span class="n flat">—</span>' : pct(+v * 100, dg));
const pp = (v, dg = 1) => (v === null || v === undefined || !Number.isFinite(+v) ? '—' : `${(+v * 100).toFixed(dg)}%`);

function arenaSection(d) {
  const m = arenaModel(d);
  if (m.status !== 'ok') {
    return panel({ title: '双轨竞技场 · 历史回放', body: m.status === 'missing' ? missing(SOURCES.arenaLedger.label) : `<div class="missing">回放账本尚未生成${m.reason ? `<small>${esc(m.reason)}</small>` : ''}</div>` });
  }
  const { doc, v43, v44, sig, attr } = m;
  const w = doc.window || {};
  const veto = attr.veto || {};
  const last = m.curve[m.curve.length - 1] || {};
  const delta = (a, b, kind = 'pct', better = 'high') => {
    if (a === null || a === undefined || b === null || b === undefined) return '<span class="n flat">—</span>';
    const dv = b - a;
    const flat = kind === 'num' ? Math.abs(dv) < 0.005 : Math.abs(dv) < 0.00005; // 显示精度以下视为持平，避免“-0.00”
    const good = better === 'high' ? dv > 0 : dv < 0;
    const txt = flat ? (kind === 'num' ? '0.00' : '0.00pp') : kind === 'num' ? `${dv > 0 ? '+' : ''}${dv.toFixed(2)}` : `${dv > 0 ? '+' : ''}${(dv * 100).toFixed(2)}pp`;
    return `<span class="n ${flat ? 'flat' : good ? 'better' : 'worse'}">${txt}</span>`;
  };
  const rows = [
    ['累计净收益', P(v43.cum_net), P(v44.cum_net), delta(v43.cum_net, v44.cum_net)],
    ['扣费前累计收益（毛）', P(m.decomposition?.gross43), P(m.decomposition?.gross44), delta(m.decomposition?.gross43, m.decomposition?.gross44)],
    ['累计净收益（压力成本 0.5%）', P(v43.stress?.cum_net), P(v44.stress?.cum_net), delta(v43.stress?.cum_net, v44.stress?.cum_net)],
    [`T+1 胜率（逐股，${m.t1Days} 个已结算信号日）`, pp(v43.t1Hit), pp(v44.t1Hit), delta(v43.t1Hit, v44.t1Hit)],
    [`T+5 胜率（逐股，${m.t5Days} 个已结算信号日）`, pp(v43.t5Hit), pp(v44.t5Hit), delta(v43.t5Hit, v44.t5Hit)],
    ['T+1 平均净收益', P(v43.t1Mean, 3), P(v44.t1Mean, 3), delta(v43.t1Mean, v44.t1Mean)],
    ['T+5 平均净收益', P(v43.t5Mean, 3), P(v44.t5Mean, 3), delta(v43.t5Mean, v44.t5Mean)],
    ['实现夏普（年化）', fmt(v43.sharpe, 2), fmt(v44.sharpe, 2), delta(v43.sharpe, v44.sharpe, 'num')],
    ['最大回撤', P(v43.max_drawdown), P(v44.max_drawdown), delta(v43.max_drawdown, v44.max_drawdown)],
    ['年化摩擦拖累（实测换手）', pp(v43.friction_annualized), pp(v44.friction_annualized), delta(v43.friction_annualized, v44.friction_annualized, 'pct', 'low')],
    ['单次调仓平均换手', pp(v43.avg_turnover_per_rebalance, 0), pp(v44.avg_turnover_per_rebalance, 0), ''],
    ['调仓次数 / 盈利日占比', `${esc(v43.rebalances ?? '—')} / ${pp(v43.hit_days, 0)}`, `${esc(v44.rebalances ?? '—')} / ${pp(v44.hit_days, 0)}`, '']
  ].map(([k, a, b, c]) => `<tr><th scope="row">${esc(k)}</th><td class="num">${a}</td><td class="num">${b}</td><td class="num">${c}</td></tr>`).join('');
  const tSig = Number.isFinite(+sig.daily_diff_t) ? Math.abs(+sig.daily_diff_t) >= 2 : false;
  const grp = (label, mean, n, tone) => `<div class="agrp a-${tone}"><span>${esc(label)}</span><b>${P(mean, 2)}</b><small>T+5 均值 · ${esc(n ?? 0)} 个样本</small></div>`;
  const ps = m.perSignal.map((r) => `<tr><td>${dateCn(r.date)}${r.v44_rebalance ? ' <span class="chip">调仓</span>' : ''}</td><td class="num">${esc(r.overlap)}</td><td class="num">${P(r.v43_t1)}</td><td class="num">${P(r.v44_t1)}</td><td class="num">${P(r.v43_t5)}</td><td class="num">${P(r.v44_t5)}</td><td class="num">${esc(r.vetoed_n)}/${esc(r.candidates_n)}</td><td class="num">${esc(r.v43_in_vetoed)}</td></tr>`).join('');
  return `<section class="arena-h hist"><div class="arena-t"><span class="b b-info">历史回放 · 回测</span><h1>双轨对照 · 历史回放 <small>生产 v4.3 vs 影子 v4.4 · ${esc(w.signals)} 个信号日</small></h1><p>${esc(doc.honesty_banner || '')}</p></div>
    <div class="arena-kpi"><div><em>生产 v4.3 · 净</em><b>${P(v43.cum_net)}</b></div><div><em>影子 v4.4 · 净</em><b>${P(v44.cum_net)}</b></div><div><em>净值差（v4.4−v4.3）</em><b>${P(last.spread)}</b><small>配对 t = ${fmt(sig.daily_diff_t, 2)} ${tSig ? badge('显著', 'pass') : badge('不显著', 'warn')}</small></div></div></section>
  ${m.decomposition ? `<section class="friction-note" role="note"><strong>净值差主要来自换手摩擦的降低，而非已验证的预测能力。</strong>
    扣费前累计：v4.3 ${P(m.decomposition.gross43)} · v4.4 ${P(m.decomposition.gross44)}（v4.4 扣费前反而${m.decomposition.grossSpread < 0 ? '落后' : '领先'} ${pp(Math.abs(m.decomposition.grossSpread), 2)}）；扣费后净值差 ${P(m.decomposition.netSpread)}。
    年化摩擦 ${pp(v43.friction_annualized)} → ${pp(v44.friction_annualized)} 由 5 日持仓带来；两条曲线夏普均为负，样本 ${esc(sig.paired_days)} 日、配对 t = ${fmt(sig.daily_diff_t, 2)}，不构成 v4.4 优于 v4.3 的证据。</section>` : ''}
  ${panel({ title: '累计净值对比', sub: `${dateCn(w.signal_from)} 信号起 · 次日开盘入场 · 截至 ${dateCn(w.price_to)}`, cls: 'arena-curve',
    meta: `<span class="legend"><i class="lg-a"></i>生产 v4.3（每日调仓）<i class="lg-b"></i>影子 v4.4（5 日持仓·否决门）</span><div class="seg" role="group" aria-label="成本口径"><button data-act="cost" data-cost="base" class="on">基准成本 0.3%</button><button data-act="cost" data-cost="stress">压力成本 0.5%</button></div>`,
    body: `<div class="readout" aria-live="polite">悬停图表查看逐日数值</div><div class="cv cv-base">${dualLine(m.curve, { id: 'arena-base' })}</div><div class="cv cv-stress">${dualLine(m.curveStress, { id: 'arena-stress' })}</div>
    <figure class="spread-fig"><figcaption>累计净值差（v4.4 − v4.3，扣费后，%；主要由摩擦差异构成）</figcaption>${bars(m.curve.map((r) => r.spread * 100), { h: 70, labels: m.curve.map((r) => dateCn(r.date)) })}</figure>` })}
  <div class="row2">
  ${panel({ title: '绩效记分卡', sub: '净收益已扣除按实际换手计算的交易成本', body: `<div class="tbl-wrap"><table class="tbl score"><thead><tr><th>指标</th><th class="num">生产 v4.3</th><th class="num">影子 v4.4</th><th class="num">差值</th></tr></thead><tbody>${rows}</tbody></table></div>
    <p class="note">${esc(sig.note || '')} 本窗口配对日收益差均值 ${P(sig.daily_diff_mean, 3)}，t = ${fmt(sig.daily_diff_t, 2)}；${esc(sig.paired_days)} 日样本下夏普标准误约 ±${fmt(sig.sharpe_se_approx, 1)}。</p>` })}
  ${panel({ title: '归因与否决门效果', sub: veto.note || '', body: `<div class="agrps">${grp('共同入选', attr.consensus_t5_mean, attr.consensus_n, 'cons')}${grp('仅影子入选', attr.challenger_only_t5_mean, attr.challenger_only_n, 'only')}${grp('仅生产入选', attr.champion_excluded_t5_mean, attr.champion_excluded_n, 'out')}</div>
    <h4 class="h4">否决门：被否决 vs 保留候选（T+5 净收益，按信号日等权）</h4>
    <div class="vbar">${[['被否决', veto.vetoed_t5_mean, 'out'], ['保留', veto.survivor_t5_mean, 'cons']].map(([k, v, c]) => `<div class="a-${c}"><span>${k}</span><b>${P(v, 2)}</b></div>`).join('')}<div><span>规避价差</span><b>${P(veto.avoidance_spread_t5, 2)}</b></div></div>
    ${kv([['被否决组更差的信号日', `<span class="n">${esc(veto.days_vetoed_worse ?? '—')}/${esc(veto.days ?? '—')}</span>`], ['生产入选但会被否决', `<span class="n">${esc(veto.v43_picks_vetoed_n ?? 0)}</span> 只 · T+5 ${P(veto.v43_picks_vetoed_t5_mean)}`], ['生产入选且未被否决', `T+5 ${P(veto.v43_picks_kept_t5_mean)}`]])}` })}
  </div>
  ${panel({ title: '逐信号日明细', sub: '重合 = 两套 Top-20 交集；否决 = 被否决/进入否决门的候选数', body: `<details><summary>展开 ${esc(m.perSignal.length)} 个信号日</summary><div class="tbl-wrap"><table class="tbl compact"><thead><tr><th>信号日</th><th class="num">重合</th><th class="num">v4.3 T+1</th><th class="num">v4.4 T+1</th><th class="num">v4.3 T+5</th><th class="num">v4.4 T+5</th><th class="num">否决/候选</th><th class="num">生产被否决</th></tr></thead><tbody>${ps}</tbody></table></div></details>` })}
  ${panel({ title: '回放方法与局限', body: `${kv(Object.entries(doc.methodology || {}).filter(([k]) => k !== 'not_point_in_time').map(([k, v]) => [({ selection: '选股', entry: '入场与计价', v43_rebalance: '生产调仓', v44_rebalance: '影子调仓', cost: '成本', metrics: '指标口径', isolation: '隔离', production_parity: '生产一致性' })[k] || k, esc(v)]))}${arr(doc.methodology?.not_point_in_time).length ? `<p class="note">非时点数据：${arr(doc.methodology.not_point_in_time).map(esc).join('；')}。</p>` : ''}` })}`;
}


const DP_ROWS = [['DOUBLE', 'both'], ['KEEP', ''], ['DANGER', ''], ['V43_ALL', ''], ['BENCH', '']];
function doublePassSection(d) {
  const m = doublePassModel(d);
  if (m.status === 'missing') return panel({ title: '双料王牌 · 前瞻周期监控', body: missing(SOURCES.doublePass.label) });
  if (m.status === 'unavailable') return panel({ title: '双料王牌 · 前瞻周期监控', body: `<div class="missing">监控合同尚未生成${m.reason ? `<small>${esc(m.reason)}</small>` : ''}</div>` });
  const { doc, stats, spreads, verdict, curve, days } = m;
  const tone = verdict.status === 'pass' ? 'pass' : verdict.status === 'fail' ? 'block' : 'warn';
  const vcn = { pass: '达标', fail: '未达标', insufficient_sample: '样本不足' }[verdict.status] || '收集中';
  const tbl = (h) => `<div class="tbl-wrap"><table class="tbl compact"><thead><tr><th>分档</th><th class="num">样本日</th><th class="num">逐股数</th><th class="num">平均净收益</th><th class="num">相对基准超额</th><th class="num">逐股胜率</th><th class="num">超额为正日占比</th><th class="num">NW t</th></tr></thead><tbody>${DP_ROWS.map(([g]) => {
    const s = stats[h]?.[g] || {};
    return `<tr><th scope="row">${esc(s.label || doc.groups?.[g] || g)}</th><td class="num">${esc(s.days ?? 0)}</td><td class="num">${esc(s.trades ?? 0)}</td><td class="num">${P(s.mean_net, 2)}</td><td class="num">${g === 'BENCH' ? '—' : P(s.mean_excess, 2)}</td><td class="num">${pp(s.hit_trade, 0)}</td><td class="num">${g === 'BENCH' ? '—' : pp(s.hit_day_excess, 0)}</td><td class="num">${fmt(s.nw_t_excess, 2)}</td></tr>`;
  }).join('')}</tbody></table></div>`;
  const sp = (h) => Object.values(spreads[h] || {}).map((s) => `<tr><th scope="row">${esc(({ NON_DOUBLE: '其余 v4.3 入选', V43_ALL: 'v4.3 全体', BENCH: '全体基准' })[s.b] || s.b)}</th><td class="num">${esc(s.days)}</td><td class="num">${P(s.mean, 3)}</td><td class="num">${pp(s.hit_day, 0)}</td><td class="num">${fmt(s.nw_t, 2)}</td></tr>`).join('');
  const sptbl = (h) => `<div class="tbl-wrap"><table class="tbl compact"><thead><tr><th>DOUBLE 减</th><th class="num">配对日</th><th class="num">平均差</th><th class="num">为正日占比</th><th class="num">NW t（滞后 ${h === 'h5' ? 4 : 0}）</th></tr></thead><tbody>${sp(h)}</tbody></table></div>`;
  const rows = days.slice().reverse().map((r) => `<tr><td>${dateCn(r.date)}</td><td class="num">${esc(r.counts?.DOUBLE ?? 0)}/${esc(r.counts?.KEEP ?? 0)}/${esc(r.counts?.DANGER ?? 0)}</td><td class="num">${P(r.t1?.DOUBLE)}</td><td class="num">${P(r.t5?.DOUBLE)}</td><td class="num">${P(r.t5?.NON_DOUBLE)}</td><td class="num">${P(r.t5?.BENCH)}</td><td>${arr(r.double_members).map((x) => `${esc(x.name)}${x.ret5 === null || x.ret5 === undefined ? '' : ` ${pct(x.ret5 * 100, 1)}`}`).join('、') || '—'}</td></tr>`).join('');
  return panel({ title: '双料王牌 · 前瞻周期监控', sub: `v4.3 Top-20 ∩ 绿地 comp_rank_ew6 · 次日开盘入场 · 扣 ${pp(doc.cost?.round_trip, 1)} 往返成本 · 截至 ${dateCn(doc.as_of)}`, meta: badge(vcn, tone), cls: 'dp',
    body: `<p class="note">${esc(doc.honesty_banner || '')}</p>
    <div class="stats s5">${stat('台账信号日', doc.official_days ?? 0)}${stat('T+1 已结算', m.matured.h1)}${stat('T+5 已结算', m.matured.h5)}${stat('预注册样本进度', `${m.progress.have}/${m.progress.need}`)}${stat('DOUBLE 空仓日', doc.double_empty_days ?? 0)}</div>
    <p class="note"><b>判定：</b>${esc(verdict.message || '尚无已结算信号日')}。主指标 = T+5 DOUBLE 减同日其余 v4.3 入选的配对净收益差，Newey-West t ≥ 2.0 且均值 > 0。</p>
    ${curve.length ? `<div class="charts"><figure><figcaption>DOUBLE 累计净收益（T+1 日再平衡，%）</figcaption>${line(curve.map((r) => r.DOUBLE * 100), { h: 140 })}</figure><figure><figcaption>DOUBLE 累计超额（相对基准，%）</figcaption>${line(curve.map((r) => (r.DOUBLE - r.BENCH) * 100), { h: 140 })}</figure></div>` : ''}
    <h4 class="h4">T+5 周期（次日开盘 → 第 5 个交易日收盘）</h4>${tbl('h5')}${sptbl('h5')}
    <h4 class="h4">T+1 周期（次日开盘 → 次日收盘）</h4>${tbl('h1')}${sptbl('h1')}
    <details><summary>逐信号日明细（${days.length} 日）</summary><div class="tbl-wrap"><table class="tbl compact"><thead><tr><th>信号日</th><th class="num">双料/保留/警示</th><th class="num">双料 T+1</th><th class="num">双料 T+5</th><th class="num">其余 T+5</th><th class="num">基准 T+5</th><th>双料成员（T+5）</th></tr></thead><tbody>${rows || '<tr><td colspan="7">尚无已结算信号日</td></tr>'}</tbody></table></div></details>
    ${kv([['分档口径', esc(doc.spec?.definition)], ['执行', esc(doc.spec?.execution)], ['前瞻纪律', esc(doc.spec?.forward_only)]])}` });
}

const CH_BOOKS = [['cohort_top100', '前 100（行业 ≤15）· 主指标'], ['cohort_top20', '前 20（行业 ≤4）'], ['cohort_avoid70', '剔除后 30%'], ['bench_ew', '全体等权基准']];
const CH_STAGE = { insufficient_sample: ['样本不足 · 不下结论', 'warn'], interim_snapshot: ['中期快照 · 只报告不判定', 'info'], pass: ['预注册判定：达标', 'pass'], fail: ['预注册判定：未达标', 'block'] };
const cohortWin = (w) => `${dateCn(w.signal_date)} → ${dateCn(w.entry)}～${dateCn(w.exit)}`;
function cohortSection(d) {
  const m = cohortModel(d);
  const ttl = '每日滚动分组 · 前瞻监控';
  if (m.status === 'missing') return panel({ title: ttl, body: missing(SOURCES.cohortMonitor.label) });
  if (m.status === 'unavailable') return panel({ title: ttl, body: `<div class="missing">监控合同尚未生成${m.reason ? `<small>${esc(m.reason)}</small>` : ''}</div>` });
  const { doc, stats, primary, progress, curve, rolling, regime, windows, pending } = m;
  const [stageCn, tone] = CH_STAGE[m.stage];
  const verdictTxt = m.conclusive
    ? esc(m.verdict.message || '')
    : `已结算 T+5 官方组 ${esc(progress.have)}/${esc(progress.need)}，未达预注册样本量，<b>不下结论</b>${progress.have >= progress.interim ? `（已到 ${esc(progress.interim)} 组中期快照，只报告不判定）` : `；${esc(progress.interim)} 组时出一次只报告不判定的中期快照`}。下方数字仅为观察。`;
  const tbl = (h) => `<div class="tbl-wrap"><table class="tbl compact"><thead><tr><th>组合</th><th class="num">已结算组</th><th class="num">平均净收益</th><th class="num">相对基准超额</th><th class="num">超额为正组占比</th><th class="num">NW t（滞后 ${h === 'h5' ? 4 : 0}）</th></tr></thead><tbody>${CH_BOOKS.map(([b, label]) => {
    const s = stats[h]?.[b] || {};
    const bench = b === 'bench_ew';
    return `<tr><th scope="row">${esc(label)}</th><td class="num">${esc(s.cohorts ?? 0)}</td><td class="num">${P(s.mean_net, 2)}</td><td class="num">${bench ? '—' : P(s.mean_excess, 2)}</td><td class="num">${bench ? '—' : pp(s.hit_excess, 0)}</td><td class="num">${bench ? '—' : fmt(s.nw_t_excess, 2)}</td></tr>`;
  }).join('')}</tbody></table></div>`;
  const ex = (w) => (w.cohort_top100 === null || w.cohort_top100 === undefined || w.bench_ew === null || w.bench_ew === undefined ? null : w.cohort_top100 - w.bench_ew);
  const wrow = (w) => `<tr><td>${cohortWin(w)}</td><td class="num">${P(w.cohort_top100)}</td><td class="num">${P(w.cohort_top20)}</td><td class="num">${P(w.cohort_avoid70)}</td><td class="num">${P(w.bench_ew)}</td><td class="num">${P(ex(w))}</td></tr>`;
  const whead = '<thead><tr><th>窗口（D → E1～E5）</th><th class="num">前 100</th><th class="num">前 20</th><th class="num">剔除后 30%</th><th class="num">基准</th><th class="num">前 100 − 基准</th></tr></thead>';
  const recent = windows.slice(-10).reverse();
  const last = curve[curve.length - 1] || {};
  const bl = doc.blocked || {};
  const imp = doc.impact_stress?.mean_net_after_impact || {};
  const rg = (k, label) => `${label} ${esc(regime[k]?.cohorts ?? 0)} 组 · ${P(regime[k]?.mean_excess, 2)}`;
  return panel({ title: ttl, sub: `绿地 comp_rank_ew6 · 每个信号日开一组 · E1 开盘入场 → E5 收盘出场 · 扣 0.3% 往返成本 · 截至 ${dateCn(doc.as_of)}`, meta: badge(stageCn, tone), cls: 'ch',
    body: `<p class="note">${esc(doc.honesty_banner || '')}</p>
    <div class="stats s5">${stat('台账官方组', doc.official_cohorts ?? 0)}${stat('T+1 已结算', m.matured.h1 ?? 0)}${stat('T+5 已结算', m.matured.h5 ?? 0)}${stat('前 100 相对基准超额（T+5）', P(primary.mean_excess, 2), m.conclusive ? '' : '样本不足 · 仅观察')}${stat('NW t（滞后 4）', fmt(primary.nw_t_excess, 2), `预注册门槛 ≥ ${esc(doc.thresholds?.nw_t ?? 2)}`)}</div>
    <div class="ch-prog"><em>预注册样本进度：已结算 T+5 官方组 / ${esc(progress.need)}（虚线 = ${esc(progress.interim)} 组中期快照）</em><div class="ch-meter" style="--mid:${((progress.interim / progress.need) * 100).toFixed(1)}%">${meter(progress.have, progress.need, { label: `${progress.have}/${progress.need}` })}</div></div>
    <p class="note"><b>判定：</b>${verdictTxt} 唯一判定指标 = cohort_top100 每组 T+5 净收益减同组全体等权基准，逐组取差后求均值，需 > 0 且 Newey-West t ≥ 2.0；其余全部只报告。</p>
    ${curve.length >= 2 ? `<div class="charts"><figure><figcaption>5 份资金滚动净值（前 100，扣费，%；期末 ${P((last.sleeve_nav ?? 1) - 1, 2)}，基准 ${P((last.bench_nav ?? 1) - 1, 2)}）</figcaption>${line(curve.map((r) => (r.sleeve_nav - 1) * 100), { h: 140 })}</figure><figure><figcaption>5 份资金累计超额（相对全体等权，%）</figcaption>${line(curve.map((r) => r.excess * 100), { h: 140 })}</figure>${rolling.length >= 2 ? `<figure><figcaption>滚动 20 组超额均值（%，早期预警，不改判定）</figcaption>${line(rolling.map((r) => r.mean_excess * 100), { h: 140 })}</figure>` : ''}</div>` : `<p class="note">5 份资金滚动曲线：尚无到期分组（首组 T+5 结算后开始绘制）。</p>`}
    <h4 class="h4">T+5（E1 开盘 → E5 收盘）</h4>${tbl('h5')}
    <h4 class="h4">T+1（E1 开盘 → E1 收盘）</h4>${tbl('h1')}
    <h4 class="h4">最近窗口</h4>${recent.length ? `<div class="tbl-wrap"><table class="tbl compact">${whead}<tbody>${recent.map(wrow).join('')}</tbody></table></div>` : '<p class="note">尚无已结算 T+5 窗口。</p>'}
    ${pending.length ? `<p class="note">持有中 / 待入场：${pending.slice(-10).map((p) => `<span class="chip">${dateCn(p.signal_date)} → ${p.window_start ? `${dateCn(p.window_start)} 起` : '待入场'}</span>`).join(' ')}</p>` : ''}
    ${windows.length > 10 ? `<details><summary>全部 ${esc(windows.length)} 个已结算窗口</summary><div class="tbl-wrap"><table class="tbl compact">${whead}<tbody>${windows.slice().reverse().map(wrow).join('')}</tbody></table></div></details>` : ''}
    ${kv([['环境分组（T+5 前 100 超额）', `${rg('up', '上涨')}；${rg('down', '下跌')}`], ['无法成交计数', `涨停开盘未买入 ${esc(bl.entry_limit_up ?? 0)} · 出场停牌 ${esc(bl.exit_suspended ?? 0)} · 出场跌停 ${esc(bl.exit_limit_down ?? 0)}`], ['冲击压力（每只 100 万 / 500 万）', `${P(imp['1000000'], 2)} / ${P(imp['5000000'], 2)}`], ['局限', esc(doc.spec?.caveat || '—')], ['前瞻纪律', esc(doc.spec?.forward_only || '—')]])}` });
}

const FLAG_CN = { ic_below_backtest: '低于回测基线', ic_not_positive: '滚动均值为负', negative_streak: '连续负 IC' };
function lifecycleSection(d) {
  const m = lifecycleModel(d);
  const ttl = '因子生命周期看板 · 滚动 IC 与失效预警';
  if (m.status === 'missing') return panel({ title: ttl, body: missing(SOURCES.factorLifecycle.label) });
  if (m.status === 'unavailable') return panel({ title: ttl, body: `<div class="missing">看板尚未生成${m.reason ? `<small>${esc(m.reason)}</small>` : ''}</div>` });
  const { doc, sigs, alerts, progress } = m;
  const hs = arr(doc.horizons);
  const rd = doc.regime_days?.h5;
  const regimeOn = !!doc.regime_baseline?.used;
  const ic = (v) => (v === null || v === undefined || !Number.isFinite(+v) ? '<span class="n flat">—</span>' : `<span class="n ${+v > 0 ? 'up' : +v < 0 ? 'down' : 'flat'}">${+v > 0 ? '+' : ''}${(+v).toFixed(3)}</span>`);
  const head = hs.map((h) => `<th class="num">h${esc(h)} 均值</th>`).join('');
  const rows = sigs.map((s) => {
    const cells = hs.map((h) => { const x = s.r.by_h?.[`h${h}`] || {}; return `<td class="num" title="样本 ${esc(x.n ?? 0)} 日 · 命中 ${x.hit == null ? '—' : `${(x.hit * 100).toFixed(0)}%`} · NW t ${fmt(x.nw_t, 2)}">${ic(x.mean)}</td>`; }).join('');
    const x5 = s.r.by_h?.h5 || {};
    const flags = arr(x5.flags).map((f) => badge(FLAG_CN[f] || f, 'warn')).join(' ');
    const rg = (g) => { const r = x5.regime?.[g] || {}; return `<td class="num" title="全部已结算 ${esc(r.n ?? 0)} 日 · 均值 ${fmt(r.mean, 3)} · 该环境回测基线 ${fmt(r.baseline, 3)}">${ic(r.roll_mean)} <small>${esc(r.roll_n ?? 0)} 日</small></td>`; };
    const up = x5.regime?.up || {};
    const dn = x5.regime?.down || {};
    const base = x5.baseline_mode === 'regime'
      ? `<span title="滚动窗口逐日匹配环境后的基线均值 ${fmt(x5.baseline_expected, 3)}">涨 ${ic(up.baseline)} / 跌 ${ic(dn.baseline)}</span>`
      : ic(x5.baseline?.validation ?? x5.baseline?.research);
    return `<tr><th scope="row">${esc(s.label)}</th>${cells}<td class="num">${ic(x5.roll_mean)}</td>${rg('up')}${rg('down')}<td class="num">${base}</td><td class="num">${fmt(x5.gap_z, 2)}</td><td>${flags || '—'}</td></tr>`;
  }).join('');
  const bk = progress.books_required_periods ? `<div><em>影子账本成熟期</em>${meter(progress.books_matured_periods ?? 0, progress.books_required_periods, { label: `${progress.books_matured_periods ?? 0}/${progress.books_required_periods}` })}</div>` : '';
  const td = progress.tier_required_days ? `<div><em>双料王牌 T+5 样本日</em>${meter(progress.tier_h5_days ?? 0, progress.tier_required_days, { label: `${progress.tier_h5_days ?? 0}/${progress.tier_required_days}` })}</div>` : '';
  return panel({ title: ttl, sub: `前瞻信号日全截面 Spearman IC · 次日开盘起 h 日收益 · 截至 ${dateCn(doc.as_of)}`, meta: alerts.length ? badge(`${alerts.length} 条预警`, 'warn') : badge('无预警', 'pass'), cls: 'lc',
    body: `<p class="note">${esc(doc.honesty_banner || '')}</p>
    <div class="stats s5">${stat('前瞻信号日', doc.signal_days ?? 0)}${hs.map((h) => stat(`h${h} 已结算`, doc.matured?.[`h${h}`] ?? 0)).join('')}</div>
    <div class="tbl-wrap"><table class="tbl compact"><thead><tr><th>信号</th>${head}<th class="num">h5 滚动 ${esc(doc.roll_window || 20)} 日</th><th class="num">上涨环境 IC</th><th class="num">下跌环境 IC</th><th class="num">h5 回测基线</th><th class="num">落差 z</th><th>预警</th></tr></thead><tbody>${rows}</tbody></table></div>
    <p class="note">悬停数值可见样本日数、命中率与 NW t。上涨 / 下跌环境 = 该信号日之后 h 日 universe 等权收益为正 / 非正（事后标签，仅用于解释与匹配基线，不可交易）；环境列为滚动 ${esc(doc.roll_window || 20)} 日内该环境的 h5 IC 均值与日数${rd ? `，h5 全部已结算：上涨 ${esc(rd.up ?? 0)} 日 / 下跌 ${esc(rd.down ?? 0)} 日` : ''}。因子 IC 强依赖市场方向（下跌时显著更高），${regimeOn ? '因此 h5 基线按每日环境分别取上涨 / 下跌回测基线' : '分环境基线暂不可用，h5 使用混合基线'}。落差 z = (滚动均值 − 匹配基线均值) / 标准误，滚动窗口满 ${esc(doc.roll_window || 20)} 个信号日后才计算；z < −2 触发"低于回测基线"。</p>
    <div class="agrps">${bk}${td}</div>
    ${styleBlock(doc.style)}` });
}

function styleBlock(st) {
  if (!st) return '';
  const red = st.redundancy || {};
  const pairs = arr(red.high_pairs).map((p) => `${esc(p.a)} ↔ ${esc(p.b)}（ρ = ${fmt(p.rho, 2)}）`).join('；');
  const redTxt = red.n_factors ? `<p class="note"><b>因子冗余：</b>6 个分项的有效因子数 N<sub>eff</sub> = ${fmt(red.n_eff, 1)} / ${esc(red.n_factors)}（${esc(red.days)} 个信号日平均）${pairs ? `；高相关对：${pairs}` : ''}。${esc(st.baseline_corr_note || '')}。</p>` : '';
  const labels = st.styles || {};
  const res = st.results?.h5 || {};
  const rows = Object.values(res).map((g) => `<tr><th scope="row">${esc(g.label)}</th><td class="num">${esc(g.days)}</td><td class="num">${P(g.excess, 2)}</td>${Object.keys(labels).map((k) => `<td class="num" title="平均暴露 z = ${fmt(g.exposure?.[k], 2)}">${P(g.style?.[k], 2)}</td>`).join('')}<td class="num">${P(g.industry, 2)}</td><td class="num"><b>${P(g.alpha, 2)}</b></td><td>${esc(g.top_industry || '—')} ${pp(g.top_industry_share, 0)}</td></tr>`).join('');
  const tbl = rows ? `<h4 class="h4">T+5 超额收益归因（相对 universe 等权，跨日平均）</h4><div class="tbl-wrap"><table class="tbl compact"><thead><tr><th>组合</th><th class="num">信号日</th><th class="num">总超额</th>${Object.values(labels).map((l) => `<th class="num">${esc(l)}</th>`).join('')}<th class="num">行业</th><th class="num">选股 alpha</th><th>最大行业</th></tr></thead><tbody>${rows}</tbody></table></div><p class="note">${esc(st.note || '')}</p>` : '<p class="note">风格 / 行业归因：尚无已结算信号日。</p>';
  return `${redTxt}${tbl}`;
}

export function evidence(d) {
  const r = reviewSeries(d);
  const ev = d.strategyEvaluation || {};
  const dt = d.dualTrack || {};
  const integ = ev.integrity || dt.evaluation_integrity || {};
  const sc = integ.settlement_counts || {};
  const tot = (sc.settled || 0) + (sc.pending_settlement || 0) + (sc.data_missing || 0);
  const seg = (k, cls, label) => (sc[k] ? `<i class="${cls}" style="flex:${sc[k]}" title="${label} ${sc[k]}"></i>` : '');
  const tracks = Object.entries(ev.strategies || {}).map(([id, s]) => `<tr><td><b>${esc(s.strategy_name)}</b><br><code>${esc(id)}</code></td><td>${badge(s.flow_status || '—', toneOf(s.flow_status))}</td><td class="w-meter">${meter(s.sample_trade_days, s.required_trade_days || 60, { label: `${s.sample_trade_days ?? 0}/${s.required_trade_days || 60}` })}</td><td>${badge(s.effectiveness_status === 'not_validated' ? '尚未验证' : s.effectiveness_status || '—', s.effectiveness_status === 'validated' ? 'pass' : 'warn')}</td><td class="chips">${arr(s.failed_gates).map((g) => `<span class="chip">${esc(g)}</span>`).join('')}</td></tr>`).join('');
  const meth = ev.methodology || d.reviewTrack?.methodology || {};
  const labels = r.series.map((s) => s.date);
  const exc = Object.entries(integ.ai_exclusion_counts || {}).map(([k, v]) => [k, `<span class="n">${v}</span>`]);
  return `<div class="layout-wide arena">
  ${arenaSection(d)}
  <h2 class="sec-h">因子生命周期 · 前瞻监控</h2>
  ${lifecycleSection(d)}
  <h2 class="sec-h">双料王牌 · 前瞻监控</h2>
  ${doublePassSection(d)}
  <h2 class="sec-h">每日滚动分组 · 前瞻监控</h2>
  ${cohortSection(d)}
  <h2 class="sec-h">前瞻验证（真实发布记录）</h2>
  ${panel({ title: '历史战绩', sub: 'Top-20 等权 · T+1 开盘入场 · 含成本', meta: ageBadge(d.reviewTrack?.trade_date, tradeDate(d)), body: r.days ? `
    <div class="stats s5">${stat('信号日', r.days)}${stat('次日均值', pct(r.avgRet, 3))}${stat('平均命中率', `${fmt(r.avgHit, 1)}%`)}${stat('累计（复利）', pct(r.cum))}${stat('最大回撤', pct(r.maxDD))}</div>
    <div class="charts"><figure><figcaption>累计净值曲线</figcaption>${line(r.series.map((s) => s.cum), { h: 160 })}</figure>
    <figure><figcaption>逐日次日收益（%）</figcaption>${bars(r.series.map((s) => s.ret), { h: 160, labels })}</figure>
    <figure><figcaption>逐日命中率（%，50 为基准）</figcaption>${line(r.series.map((s) => s.hit - 50), { h: 120, cls: 'ln hit' })}</figure></div>
    <p class="note">${dateCn(r.series[0]?.date)} 至 ${dateCn(r.series[r.days - 1]?.date)}。历史段混合了多个策略版本，仅作审计对照，不用于晋级判定。</p>` : missing(SOURCES.reviewTrack.label) })}
  ${panel({ title: '前瞻验证轨道', sub: '每组需 ≥60 个新交易日样本并通过全部闸门', body: tracks ? `<div class="tbl-wrap"><table class="tbl"><thead><tr><th>策略组</th><th>运行</th><th>样本进度</th><th>有效性</th><th>未通过的闸门</th></tr></thead><tbody>${tracks}</tbody></table></div>${ev.historical_audit?.note ? `<p class="note">${esc(ev.historical_audit.note)}</p>` : ''}` : missing(SOURCES.strategyEvaluation.label) })}
  <div class="row2">
  ${panel({ title: '结算完整性', body: tot ? `<div class="stack">${seg('settled', 'pass', '已结算')}${seg('pending_settlement', 'warn', '待结算')}${seg('data_missing', 'block', '数据缺失')}</div>${kv([['已结算', sc.settled], ['待结算', sc.pending_settlement], ['数据缺失', sc.data_missing], ['虚假/不可能收益', integ.fake_or_impossible_return_count], ['代理价格行', integ.proxy_rows], ['AI 改名次行', integ.rank_changed_rows]].map(([k, v]) => [k, `<span class="n">${esc(v ?? '—')}</span>`]))}` : missing(SOURCES.strategyEvaluation.label) })}
  ${panel({ title: 'AI 证据剔除', sub: `合格 ${integ.ai_effectiveness_eligible_rows ?? '—'} 行`, body: exc.length ? `${kv(exc)}<p class="note">仅当日新鲜证据可计入 AI 有效性；未来回填、缺证据时间等一律剔除。</p>` : '<p class="muted">无</p>' })}
  </div>
  ${panel({ title: '方法论', body: kv([['信号时点', esc(meth.signal_timing)], ['主持有期', meth.primary_holding_period_days ? `${meth.primary_holding_period_days} 日` : '—'], ['成本', `${meth.round_trip_cost ?? '—'}（压力 ${meth.stress_round_trip_cost ?? '—'}）`], ['基准', esc(meth.benchmark)], ['缺价处理', esc(meth.missing_price_policy || '—')], ['代理价格', esc(meth.proxy_policy || '—')], ['AI 口径', esc(meth.ai_policy || '—')]]) })}
  </div>`;
}

export function lab(d) {
  const ref = tradeDate(d);
  const s3 = d.s3Watchlist;
  const s3b = s3 ? (() => {
    const c = s3.cumulative || {};
    const [done, total] = String(c.progress_60 || '0/60').split('/').map(Number);
    const ser = arr(s3.daily_series);
    return `<p class="honest">${esc(s3.honesty_banner)}</p>${meter(done, total || 60, { label: `前瞻 ${c.progress_60 || '—'} 笔`, tone: 'warn' })}
    <div class="stats">${stat('命中日', `${c.hit_days ?? '—'}/${c.n_days ?? '—'}`, c.hit_days_pct != null ? `${c.hit_days_pct}%` : '')}${stat('累计（中位成本）', pct(c.cum_net_med_pct))}${stat('累计（p75 成本）', pct(c.cum_net_p75_pct))}${stat('最大回撤', pct(c.max_drawdown_med_pct))}</div>
    <div class="charts c2"><figure><figcaption>累计（中位）</figcaption>${line(ser.map((x) => x.cum_med_pct), { h: 90 })}</figure><figure><figcaption>累计（p75）</figcaption>${line(ser.map((x) => x.cum_p75_pct), { h: 90 })}</figure></div>
    ${s3.backtest_context?.p75_warning ? `<p class="note">${esc(s3.backtest_context.p75_warning)}</p>` : ''}`;
  })() : missing(SOURCES.s3Watchlist.label);
  const se = d.setupEngine;
  const setups = se ? arr(se.setups).map((s) => `<li class="setup st-${esc(String(s.status || '').toLowerCase())}"><div><b>${esc(s.name_cn || s.id)}</b>${badge(s.status_cn || s.status, /REJECT/i.test(s.status) ? 'block' : /CANDIDATE/i.test(s.status) ? 'pass' : 'mute')}</div><p>${esc(s.hypothesis || '')}</p>${s.verdict_note ? `<small>${esc(s.verdict_note)}</small>` : ''}</li>`).join('') : '';
  const wts = se?.wts_tracking;
  const dt = d.dualTrack || {};
  const shortT = arr(dt.short_track_strategies).map((s) => `<tr><td><b>${esc(s.display_name)}</b><br><small>${esc(s.role || '')}</small></td><td>${badge(s.operational_status || s.status, toneOf(s.operational_status === 'healthy' ? 'pass' : s.status))}</td><td class="num">${s.candidate_count ?? '—'}</td><td>${esc(s.failure_reason || '')}</td></tr>`).join('');
  const evt = dt.event_track;
  const fe = d.factorEvolution;
  const fc = arr(fe?.factor_contribution).map((f) => `<tr><td>${esc(f.factor_name)}</td><td class="num">${fmt(f.this_week_ic, 4)}</td><td class="num">${fmt(f.last_week_ic, 4)}</td><td>${f.trend === 'up' ? '<span class="n up">↑</span>' : f.trend === 'down' ? '<span class="n down">↓</span>' : '·'}</td><td class="num">${fmt(f.weight, 3)}</td></tr>`).join('');
  const arch = { ...(d.decisionState?.archived_strategies || {}) };
  const archived = Object.values(arch).map((a) => `<li><b>${esc(a.strategy_name)}</b> <code>${esc(a.strategy_id)}</code><p>${esc(a.reason || '')}</p></li>`).join('');
  const retired = arr(dt.retired_strategies).filter((id) => !arch[id]).map((id) => `<span class="chip">${esc(id)}</span>`).join('');
  const sen = d.sentiment;
  const dist = sen ? Object.entries(sen.distribution || {}).map(([k, v]) => `<li><span>${esc(k)}</span>${meter(v.ratio, 1)}<b>${v.count}</b></li>`).join('') : '';
  return `<div class="layout-wide">
  ${dt.honesty_banner ? `<p class="honest">${esc(dt.honesty_banner)}</p>` : ''}
  <div class="row2">
  ${panel({ title: '双轨影子组合', sub: `运行 ${dt.flow_status || '—'} · 有效性 ${dt.effectiveness_status || '—'}`, meta: ageBadge(dt.trade_date, ref), body: shortT ? `<div class="tbl-wrap"><table class="tbl compact"><thead><tr><th>组别</th><th>状态</th><th class="num">候选</th><th>说明</th></tr></thead><tbody>${shortT}</tbody></table></div>${evt ? `<h4 class="h4">事件轨 · ${esc(evt.display_name)}</h4>${kv([['信号日', dateCn(evt.signal_date)], ['新公告事件', evt.new_announcement_event_count], ['合格事件', evt.eligible_event_count], ['样本', `${evt.sample_trade_days ?? '—'} 交易日`], ['证据范围', esc(evt.evidence_scope || '')]].map(([k, v]) => [k, esc(v)]))}` : ''}` : missing(SOURCES.dualTrack.label) })}
  ${panel({ title: s3?.title || 'S3 分时形态', sub: s3?.ranking_rule || '', meta: s3 ? ageBadge(s3.latest_signal_date, ref) : '', body: s3b })}
  </div>
  ${panel({ title: '剧本引擎', sub: se?.paradigm ? '从横截面打分转向剧本触发' : '', meta: se ? ageBadge(se.generated_at, ref) : '', body: se ? `<p class="note">${esc(se.paradigm)}</p><ul class="setups">${setups}</ul>${wts ? `<h4 class="h4">${esc(wts.name)}</h4>${kv([['状态', esc(wts.status_cn || wts.status)], ['账本', `${wts.ledger_n}/${wts.threshold}`], ['首日净均值', pct(wts.first_day_net_mean_pct, 3)], ['正/负', `${wts.first_day_positive}/${wts.first_day_negative}`]])}` : ''}` : missing(SOURCES.setupEngine.label) })}
  <div class="row2">
  ${panel({ title: '因子进化（O2C）', meta: fe ? ageBadge(fe.trade_date, ref) : '', body: fc ? `<div class="tbl-wrap"><table class="tbl compact"><thead><tr><th>因子</th><th class="num">本周 IC</th><th class="num">上周 IC</th><th>趋势</th><th class="num">权重</th></tr></thead><tbody>${fc}</tbody></table></div>${fe.evolution_recommendation ? `<p class="note">升级建议：${fe.evolution_recommendation.should_upgrade ? '升级' : '不升级'}（${esc(fe.evolution_recommendation.reason)}）</p>` : ''}` : missing(SOURCES.factorEvolution.label) })}
  ${panel({ title: 'AI 观点分布', sub: sen ? `近 ${sen.window_days} 日 · ${sen.sample_count} 条` : '', body: dist ? `<ul class="hbars">${dist}</ul><p class="note">${esc(sen.source)}</p>` : missing(SOURCES.sentiment.label) })}
  </div>
  ${panel({ title: '已归档策略', sub: '保留死因，不换皮重来', body: `${archived ? `<ul class="arch">${archived}</ul>` : ''}${retired ? `<div class="chips">${retired}</div>` : ''}` || '<p class="muted">无</p>' })}
  </div>`;
}

export function system(d) {
  const sv = d.systemVerdict || {};
  const ps = sv.pipeline_status || {};
  const dc = sv.date_contract || {};
  const pg = d.publishGuard;
  const sh = d.systemHealth;
  const reg = d.strategyRegistry;
  const rs = d.strategyRunState;
  const flag = (v) => badge(v === true ? '是' : v === false ? '否' : '—', v === true ? 'pass' : v === false ? 'block' : 'mute');
  return `<div class="layout-wide"><div class="row2">
  ${panel({ title: '流水线状态', sub: ps.lifecycle_label || '', body: `${kv([['选股', flag(ps.selection_ok)], ['研究', flag(ps.research_ok)], ['发布', flag(ps.publish_ok)], ['发布已恢复', flag(ps.publish_recovered)], ['编排器', flag(ps.orchestrator_ok)], ['执行权限', esc(ps.execution_authority || '—')]])}${ps.note ? `<p class="note">${esc(ps.note)}</p>` : ''}` })}
  ${panel({ title: '日期合同', sub: dc.summary || '', body: `<p>${badge(dc.status || '—', toneOf(dc.status))}</p>${kv(Object.entries(dc.checked_fields || {}).map(([k, v]) => [k, `<code>${esc(v)}</code>`]))}` })}
  </div><div class="row2">
  ${panel({ title: '发布守卫', meta: pg ? badge(pg.ok ? '通过' : '失败', pg.ok ? 'pass' : 'block') : '', body: pg ? `<ul class="checks">${arr(pg.checks).map((c) => `<li>${badge(c.ok ? '✓' : '✗', c.ok ? 'pass' : 'block')}<b>${esc(c.name)}</b><span>${esc(c.detail || '')}</span></li>`).join('')}</ul>${kv([['最新提交', `<code>${esc(String(pg.latest_commit || '').slice(0, 8))}</code>`], ['合同版本', esc(pg.contract_version)]])}` : missing(SOURCES.publishGuard.label) })}
  ${panel({ title: '系统健康', meta: sh ? badge(sh.ok ? '健康' : '异常', sh.ok ? 'pass' : 'block') : '', body: sh ? kv(Object.entries(sh.checks || {}).map(([k, v]) => [k, typeof v === 'boolean' ? flag(v) : `<span class="n">${esc(v)}</span>`])) : missing(SOURCES.systemHealth.label) })}
  </div>
  ${panel({ title: '策略档案', body: reg ? `<div class="tbl-wrap"><table class="tbl compact"><thead><tr><th>策略</th><th>版本</th><th>定位</th><th>证据类型</th><th>权重</th></tr></thead><tbody>${arr(reg.strategies).map((s) => `<tr><td><b>${esc(s.strategy_name)}</b><br><code>${esc(s.canonical_strategy_id || s.strategy_id)}</code></td><td><code>${esc(s.strategy_version || '')}</code></td><td>${esc(s.positioning || '')}</td><td>${esc(s.evidence_type || '')}</td><td class="num">${fmt(rs?.strategy_weights?.[s.strategy_id], 2)}</td></tr>`).join('')}</tbody></table></div>${arr(reg.observation_strategies).length ? `<h4 class="h4">观察策略</h4><div class="chips">${arr(reg.observation_strategies).map((s) => `<span class="chip">${esc(s.strategy_name || s.strategy_id || s)}</span>`).join('')}</div>` : ''}` : missing(SOURCES.strategyRegistry.label) })}
  </div>`;
}

export const VIEWS = { today, candidates, market, evidence, lab, system };
