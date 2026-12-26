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
  const provisional = m.status === 'provisional';
  const name = homeMonthName(m.month, { month: 'long' });
  const toPay = m.spent + m.set_aside;
  const unpaid = m.cards.bills.some(b => !b.paid.length);
  const segments = HOME_PARTS.filter(p => m[p.key] > 0);

  root.innerHTML = `
    <div class="home-top">
      <div class="home-month">${nav(before, 'Previous month', '&lsaquo;')}<h1>${homeMonthName(m.month)}</h1>${nav(after, 'Next month', '&rsaquo;')}<span class="home-badge${provisional ? ' provisional' : ''}">${provisional ? 'Provisional' : 'Complete'}</span></div>
      <div class="home-muted">${escapeHtml(homeFxNote(m))}</div>
    </div>
    ${m.fx_missing ? `<div class="home-card home-line"><span><b>Dollar amounts are missing from these totals.</b> Add a MEP rate to include them.</span><button type="button" class="btn-primary" onclick="openRatesModal('fx')">Add rate</button></div>` : ''}
    <section class="home-card">
      <p class="home-lead">${noIncome ? `No money coming in is loaded for this month. You have <b>${homeShort(toPay)}</b> to pay.` : `${provisional ? 'So far, with estimates: ' : ''}<b>${homeShort(m.received)}</b> came into your accounts, <b>${homeShort(toPay)}</b> ${unpaid ? 'goes' : 'went'} to cards and the house loan, and ${over ? `you are <b>${homeShort(-m.left_over)}</b> short` : `<b>${homeShort(m.left_over)}</b> is left`}.`}</p>
      <div class="home-split" aria-hidden="true">${segments.map(p => `<div class="home-fill-${p.cls}" style="flex: ${m[p.key]}"></div>`).join('')}</div>
      <div class="home-kpis">
        <div><small>Into your accounts</small><b>${homeAmount(m.received)}</b></div>
        ${HOME_PARTS.filter(p => !noIncome || p.key !== 'left_over').map(p => `<div><small><i class="home-dot home-fill-${p.cls}"></i>${p.key === 'left_over' && over ? 'Short' : p.label}${share(Math.abs(m[p.key]))}</small><b>${homeAmount(p.key === 'left_over' ? Math.abs(m[p.key]) : m[p.key])}</b></div>`).join('')}
      </div>
    </section>
    <div class="home-columns home-flow">
      <section class="home-card">
        <h2>Money into your accounts in ${name}</h2>
        ${m.accounts.map(homeAccount).join('') || '<p class="home-muted">No money coming in is loaded.</p>'}
        ${m.moved_between_accounts >= 1 ? homeRow('Moved between your own accounts', 'Already counted where it first came in', -m.moved_between_accounts) : ''}
        ${m.pesos_to_come >= 1 ? homeRow('Pesos still to come from Balanz', `Estimate for your dollars${m.fx ? ` at ${homeAmount(m.fx.rate)}` : ''}`, m.pesos_to_come) : ''}
        ${homeRow('Total in pesos', '', m.received, 'home-total')}
      </section>
      <section class="home-card">
        <h2>To pay in ${name}</h2>
        ${m.cards.bills.map(bill => homeRow(bill.name, homeBillNote(bill, m), bill.amount)).join('') || homeRow('Credit cards', 'No bills found', 0)}
        ${homeRow('House loan', m.house_loan_estimated_from ? homeEstimate(m.house_loan_estimated_from) : m.house_loan ? '' : 'No payment found', m.house_loan)}
        ${homeRow('Total to pay', '', toPay, 'home-total')}
        ${noIncome ? '' : homeRow(over ? 'Short' : 'Left over', '', m.left_over, 'home-total')}
        <details class="home-muted" style="margin-top: 10px;"><summary>What the cards were for</summary>
          ${m.cards.lines.map(l => homeRow(l.name === 'Other/Uncategorized' ? 'No category yet' : l.name, '', l.amount)).join('')}
          ${m.set_aside_items.map(i => homeRow(i.name, `Set aside: ${i.category}`, i.amount)).join('')}
        </details>
      </section>
      <section class="home-card">
        <h2>${provisional ? `Still needed for ${name}` : `Everything is loaded for ${name}`}</h2>
        ${m.missing.map(item => `<div class="home-row"><div>${escapeHtml(item.name)}<small>To confirm: ${escapeHtml(item.reasons.join(', '))}</small></div></div>`).join('')}
        ${m.sources.length ? `<details class="home-muted" style="margin-top: 8px;"><summary>${m.sources.length} ${m.sources.length === 1 ? 'file' : 'files'} used</summary>${m.sources.map(escapeHtml).join('<br>')}</details>` : ''}
      </section>
      ${homeBalanz(m, name)}
    </div>
    ${homeHistory(data)}
    ${m.review.count ? `<div class="home-card home-line"><span><b>${m.review.count} ${m.review.count === 1 ? 'movement needs' : 'movements need'} a category</b> · ARS ${homeAmount(m.review.amount)} of this month</span><button type="button" class="btn-secondary" onclick="switchView('triage')">Review</button></div>` : ''}
    ${Math.abs(m.not_counted) >= 1 ? `<p class="home-muted">Not included: ARS ${homeAmount(m.not_counted)} in other bank account expenses, such as debit card, fees, and transfers without a category.</p>` : ''}`;
}

function homeEstimate(month) {
  return `Estimate: same as ${homeMonthName(month, { month: 'long' })}`;
}

function homeAccount(account) {
  const usd = account.currency === 'USD';
  const items = account.items.map(i =>
    `${i.name} ${homeAmount(i.amount)}${i.estimated_from ? ` (${homeEstimate(i.estimated_from)})` : ''}`);
  if (account.to_balanz >= 1) items.push(`Sent to Balanz: ${homeAmount(account.to_balanz)}`);
  return `<div class="home-row"><div>${escapeHtml(account.name)}<small>${items.map(escapeHtml).join('<br>')}${usd ? '<br>In dollars: not added to the peso total' : ''}</small></div><span>${usd ? 'USD ' : ''}${homeAmount(account.amount)}</span></div>`;
}

function homeDay(day) {
  return new Date(`${day}T00:00:00`).toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
}

function homeBillNote(bill, m) {
  const notes = [];
  if (bill.closed.length) notes.push(`What you bought until ${homeDay(bill.closed[bill.closed.length - 1])}`);
  else notes.push('Card statement not loaded');
  if (bill.paid.length) notes.push(`Paid ${bill.paid.map(homeDay).join(' and ')}`);
  else if (bill.due) notes.push(`${m.status === 'complete' ? 'No payment found, usually' : 'Usually'} due around ${homeDay(bill.due)}`);
  if (bill.usd >= 1) notes.push(`Includes USD ${homeAmount(bill.usd)}${m.fx ? ` at ${homeAmount(m.fx.rate)}` : ''}`);
  if (bill.set_aside >= 1) notes.push(`${homeAmount(bill.set_aside)} of it is set aside`);
  return notes.join(' · ');
}

function homeFxNote(m) {
  if (!m.fx) return 'All amounts in ARS';
  if (m.fx.source === 'balanz' && m.fx.is_month_rate) return `All amounts in ARS · Your average rate at Balanz: ${homeAmount(m.fx.rate)}`;
  const usesUsd = m.accounts.some(i => i.currency === 'USD');
  const origin = m.fx.source === 'balanz' ? `your last average at Balanz, ${m.fx.as_of_date}` : `entered for ${m.fx.as_of_date}`;
  return `All amounts in ARS · MEP rate ${homeAmount(m.fx.rate)}, ${origin}${usesUsd && !m.fx.is_month_rate ? ' (none for this month)' : ''}`;
}

function homeBalanz(m, name) {
  const b = m.balanz;
  if (!b) return '';
  const dollars = (label, value, note = '') => `<div class="home-row"><div>${label}${note ? `<small>${note}</small>` : ''}</div><span>USD ${homeAmount(value)}</span></div>`;
  return `<section class="home-card">
      <h2>Through Balanz in ${name}</h2>
      ${b.sent_usd ? dollars('Received from your banks', b.sent_usd) : ''}
      ${b.exchanged_usd ? dollars('Exchanged', b.exchanged_usd, `For ARS ${homeAmount(b.exchanged_ars)}, after costs`) : ''}
      ${b.returned_ars ? homeRow('Pesos sent to your accounts', '', b.returned_ars) : ''}
      ${b.exchanged_ars - b.returned_ars >= 1 ? homeRow('Pesos from these exchanges not sent yet', 'Not in the total above', b.exchanged_ars - b.returned_ars) : ''}
      ${b.other_usd >= 1 ? `<p class="home-muted" style="margin-top: 8px;"><b>USD ${homeAmount(b.other_usd)} of what you exchanged (ARS ${homeAmount(b.other_ars)}) is more than the salary and bonus loaded</b>. It can be dollars you already had, or income in a statement you have not loaded.</p>` : ''}
      ${b.interest_usd ? `<p class="home-muted" style="margin-top: 8px;">Interest paid into Balanz: USD ${homeAmount(b.interest_usd)}, not in the totals.</p>` : ''}
    </section>`;
}

function homeHistory(data) {
  if (data.history.length < 2) return '';
  const HEIGHT = 170;
  const top = Math.max(1, ...data.history.map(h => Math.max(h.received, h.spent + h.set_aside)));
  const px = value => Math.max(0, Math.round((value / top) * HEIGHT));
  const bars = data.history.map(h => {
    const name = homeMonthName(h.month);
    const text = `${name}: ${homeAmount(h.received)} came in, spent ${homeAmount(h.spent)}, set aside ${homeAmount(h.set_aside)}, ${h.received <= 0 ? 'no income loaded' : h.left_over < 0 ? `short by ${homeAmount(-h.left_over)}` : `left over ${homeAmount(h.left_over)}`}`;
    return `<button type="button" class="home-bar${h.month === data.selected.month ? ' current' : ''}" title="${escapeHtml(text)}" aria-label="${escapeHtml(text)}" onclick="fetchAndRenderHome('${h.month}')">
        <span>${homeShort(h.received)}</span>
        <div class="home-fill-left" style="height:${px(h.left_over)}px"></div>
        <div class="home-fill-aside" style="height:${px(h.set_aside)}px"></div>
        <div class="home-fill-spent" style="height:${px(h.spent)}px"></div>
        <span>${homeMonthName(h.month, { month: 'short', year: '2-digit' })}</span>
      </button>`;
  }).join('');
  return `<section class="home-card">
      <div class="home-top"><h2>Where each month's money went</h2>
        <div class="home-legend">${[...HOME_PARTS].reverse().map(p => `<span><i class="home-dot home-fill-${p.cls}"></i>${p.label}</span>`).join('')}</div></div>
      <div class="home-bars">${bars}</div>
      <p class="home-muted">The number above each bar is what came into your accounts. Select a month to open it.${data.history.some(h => h.status === 'provisional') ? ' This month is provisional.' : ''} Other provisional months are left out.</p>
    </section>`;
}
