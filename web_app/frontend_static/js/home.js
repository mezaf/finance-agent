// Month at a glance: received, spent, set aside, and left over, in pesos (INT-003 c3)

let homeMonth = null; // null = let the server pick the latest complete month
let homeRequestId = 0;

const HOME_PARTS = [
  { key: 'spent', label: 'Spent', cls: 'spent' },
  { key: 'set_aside', label: 'Set aside', cls: 'aside' },
  { key: 'left_over', label: 'Left over', cls: 'left' }
];

function homeAmount(value) {
  return Math.round(Number(value) || 0).toLocaleString('en-US');
}

function homeShort(value) {
  const num = Number(value) || 0;
  const abs = Math.abs(num);
  if (abs >= 1e6) return `${(num / 1e6).toFixed(2)}M`;
  if (abs >= 1e3) return `${Math.round(num / 1e3)}K`;
  return String(Math.round(num));
}

function homeMonthName(month, options = { month: 'long', year: 'numeric' }) {
  const [year, index] = month.split('-').map(Number);
  return new Date(year, index - 1, 1).toLocaleDateString('en-US', options);
}

function homeRow(name, note, amount, cls = '') {
  return `<div class="home-row ${cls}"><div>${escapeHtml(name)}${note ? `<small>${escapeHtml(note)}</small>` : ''}</div><span>${homeAmount(amount)}</span></div>`;
}

async function fetchAndRenderHome(month = homeMonth) {
  const root = document.getElementById('homeView');
  if (!root) return;
  const requestId = ++homeRequestId;
  try {
    const res = await fetch(`/api/month_overview${month ? `?month=${encodeURIComponent(month)}` : ''}`);
    const data = await res.json();
    if (requestId !== homeRequestId) return;
    if (!res.ok) throw new Error(data.error || 'Could not load the month.');
    homeMonth = month;
    renderHome(root, data);
  } catch (err) {
    if (requestId !== homeRequestId) return;
    root.innerHTML = `<div class="budget-empty-note">${escapeHtml(err.message || 'Could not load the month.')} <button type="button" class="btn-secondary" onclick="fetchAndRenderHome()">Try again</button></div>`;
  }
}

function renderHome(root, data) {
  const m = data.selected;
  if (!data.months.length) {
    root.innerHTML = '<div class="budget-empty-note">Upload a bank or card statement to see your month.</div>';
    return;
  }
  const before = data.months.filter(x => x < m.month).pop();
  const after = data.months.find(x => x > m.month);
  const nav = (target, label, sign) =>
    `<button type="button" class="btn-secondary" aria-label="${label}" ${target ? `onclick="fetchAndRenderHome('${target}')"` : 'disabled'}>${sign}</button>`;
  const share = value => (m.received > 0 ? ` · ${Math.round((value / m.received) * 100)}%` : '');
  const noIncome = m.received <= 0;
  const over = !noIncome && m.left_over < 0;
  const segments = HOME_PARTS.filter(p => m[p.key] > 0);

  root.innerHTML = `
    <div class="home-top">
      <div class="home-month">${nav(before, 'Previous month', '&lsaquo;')}<h1>${homeMonthName(m.month)}</h1>${nav(after, 'Next month', '&rsaquo;')}</div>
      <div class="home-muted">${escapeHtml(homeFxNote(m))}</div>
    </div>
    ${m.fx_missing ? `<div class="home-card home-line"><span><b>Dollar amounts are missing from these totals.</b> Add a MEP rate to include them.</span><button type="button" class="btn-primary" onclick="openRatesModal('fx')">Add rate</button></div>` : ''}
    <section class="home-card">
      <p class="home-lead">${noIncome ? `No income is loaded for this month. You spent <b>${homeShort(m.spent)}</b> and set aside <b>${homeShort(m.set_aside)}</b>.` : `You received <b>${homeShort(m.received)}</b>, spent <b>${homeShort(m.spent)}</b>, set aside <b>${homeShort(m.set_aside)}</b>, and ${over ? `went over by <b>${homeShort(-m.left_over)}</b>` : `have <b>${homeShort(m.left_over)}</b> left`}.`}</p>
      <div class="home-split" aria-hidden="true">${segments.map(p => `<div class="home-fill-${p.cls}" style="flex: ${m[p.key]}"></div>`).join('')}</div>
      <div class="home-kpis">
        <div><small>Received</small><b>${homeAmount(m.received)}</b></div>
        ${HOME_PARTS.filter(p => !noIncome || p.key !== 'left_over').map(p => `<div><small><i class="home-dot home-fill-${p.cls}"></i>${p.key === 'left_over' && over ? 'Over your income' : p.label}${share(Math.abs(m[p.key]))}</small><b>${homeAmount(p.key === 'left_over' ? Math.abs(m[p.key]) : m[p.key])}</b></div>`).join('')}
      </div>
    </section>
    <div class="home-columns">
      <section class="home-card">
        <h2>Received</h2>
        ${m.received_items.map(i => homeRow(
          i.name === 'Salary' ? `Salary in ${i.currency === 'USD' ? 'dollars' : 'pesos'}` : `Other income${i.currency === 'USD' ? ' in dollars' : ''}`,
          i.currency === 'USD' ? `USD ${homeAmount(i.native)}${m.fx ? ` × ${homeAmount(m.fx.rate)}` : ''}` : '', i.amount)).join('') || '<p class="home-muted">No income loaded for this month.</p>'}
        ${homeRow('Total', '', m.received, 'home-total')}
      </section>
      <section class="home-card">
        <h2><i class="home-dot home-fill-spent"></i>Spent</h2>
        ${homeRow('House loan', m.house_loan ? '' : 'No payment found', m.house_loan)}
        ${homeRow('Credit cards', homeCardsNote(m), m.cards.spent)}
        ${m.cards.lines.map(l => homeRow(l.name === 'Other/Uncategorized' ? 'No category yet' : l.name, '', l.amount, 'home-sub')).join('')}
        ${homeRow('Total', '', m.spent, 'home-total')}
      </section>
      <section class="home-card">
        <h2><i class="home-dot home-fill-aside"></i>Set aside</h2>
        ${m.set_aside_items.map(i => homeRow(i.name, i.category, i.amount)).join('') || '<p class="home-muted">Nothing set aside in the card bills paid this month.</p>'}
        ${homeRow('Total', '', m.set_aside, 'home-total')}
      </section>
    </div>
    ${homeHistory(data)}
    ${m.review.count ? `<div class="home-card home-line"><span><b>${m.review.count} ${m.review.count === 1 ? 'movement needs' : 'movements need'} a category</b> · ARS ${homeAmount(m.review.amount)} of this month</span><button type="button" class="btn-secondary" onclick="switchView('triage')">Review</button></div>` : ''}
    ${Math.abs(m.not_counted) >= 1 ? `<p class="home-muted">Not included: ARS ${homeAmount(m.not_counted)} in other bank account expenses, such as debit card, fees, and transfers without a category.</p>` : ''}
    ${m.sources.length ? `<details class="home-muted"><summary>Files used</summary>${m.sources.map(escapeHtml).join('<br>')}</details>` : ''}`;
}

function homeFxNote(m) {
  if (!m.fx) return 'All amounts in ARS';
  const usesUsd = m.received_items.some(i => i.currency === 'USD');
  const rate = `MEP rate ${homeAmount(m.fx.rate)}, entered for ${m.fx.as_of_date}`;
  return `All amounts in ARS · ${rate}${usesUsd && !m.fx.is_month_rate ? ' (no rate for this month)' : ''}`;
}

function homeCardsNote(m) {
  const notes = [];
  if (m.set_aside > 0) notes.push(`Bills of ${homeAmount(m.cards.bill)}, minus ${homeAmount(m.set_aside)} set aside`);
  if (m.cards.status.includes('estimated')) notes.push('Payment not loaded yet: uses the statement total');
  if (!m.cards.status.length) notes.push('No bills found');
  return notes.join('. ');
}

function homeHistory(data) {
  if (data.history.length < 2) return '';
  const HEIGHT = 170;
  const top = Math.max(1, ...data.history.map(h => Math.max(h.received, h.spent + h.set_aside)));
  const px = value => Math.max(0, Math.round((value / top) * HEIGHT));
  const bars = data.history.map(h => {
    const name = homeMonthName(h.month);
    const text = `${name}: received ${homeAmount(h.received)}, spent ${homeAmount(h.spent)}, set aside ${homeAmount(h.set_aside)}, ${h.received <= 0 ? 'no income loaded' : h.left_over < 0 ? `over by ${homeAmount(-h.left_over)}` : `left over ${homeAmount(h.left_over)}`}`;
    return `<button type="button" class="home-bar${h.month === data.selected.month ? ' current' : ''}" title="${escapeHtml(text)}" aria-label="${escapeHtml(text)}" onclick="fetchAndRenderHome('${h.month}')">
        <span>${homeShort(h.received)}</span>
        <div class="home-fill-left" style="height:${px(h.left_over)}px"></div>
        <div class="home-fill-aside" style="height:${px(h.set_aside)}px"></div>
        <div class="home-fill-spent" style="height:${px(h.spent)}px"></div>
        <span>${homeMonthName(h.month, { month: 'short', year: '2-digit' })}</span>
      </button>`;
  }).join('');
  return `<section class="home-card">
      <div class="home-top"><h2>Where each month's income went</h2>
        <div class="home-legend">${[...HOME_PARTS].reverse().map(p => `<span><i class="home-dot home-fill-${p.cls}"></i>${p.label}</span>`).join('')}</div></div>
      <div class="home-bars">${bars}</div>
      <p class="home-muted">The number above each bar is what you received. Select a month to open it.</p>
    </section>`;
}
