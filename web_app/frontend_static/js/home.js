// Close a month by hand: income entered, card statements due, and a checklist (INT-003 c6)

let homeMonth = null; // null = let the server pick the latest month with card statements
let homeData = null;
let homeRequestId = 0;

const HOME_INCOME_TYPES = { salary: 'Salary', bonus: 'Bonus', bond_coupon: 'Bond coupon', dividend: 'Dividend', reimbursement: 'Reimbursement' };

function homeAmount(value) {
  return Math.round(Number(value) || 0).toLocaleString('en-US');
}

function homeMonthName(month, options = { month: 'long', year: 'numeric' }) {
  const [year, index] = month.split('-').map(Number);
  return new Date(year, index - 1, 1).toLocaleDateString('en-US', options);
}

function homeDay(day) {
  return new Date(`${day}T00:00:00`).toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
}

function homeShiftMonth(month, count) {
  const [year, index] = month.split('-').map(Number);
  const total = year * 12 + index - 1 + count;
  return `${Math.floor(total / 12)}-${String((total % 12) + 1).padStart(2, '0')}`;
}

async function homeRequest(url, options) {
  const res = await fetch(url, options);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || 'Something went wrong. Try again.');
  return data;
}

async function fetchAndRenderHome(month = homeMonth) {
  const root = document.getElementById('homeView');
  if (!root) return;
  const requestId = ++homeRequestId;
  try {
    const data = await homeRequest(`/api/month_overview${month ? `?month=${encodeURIComponent(month)}` : ''}`);
    if (requestId !== homeRequestId) return;
    homeMonth = month;
    renderHome(data);
  } catch (err) {
    if (requestId !== homeRequestId) return;
    root.innerHTML = `<div class="budget-empty-note">${escapeHtml(err.message)} <button type="button" class="btn-secondary" onclick="fetchAndRenderHome()">Try again</button></div>`;
  }
}

// Changes are saved one at a time, in the order they were made
let homeQueue = Promise.resolve();

function homeSave(method, url, body) {
  homeQueue = homeQueue.then(() => homeSendChange(method, url, body));
}

// Save one change, then show the month as the server has it
async function homeSendChange(method, url, body) {
  const requestId = ++homeRequestId;
  try {
    const data = await homeRequest(url, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: body ? JSON.stringify(body) : undefined
    });
    if (requestId !== homeRequestId) return;
    homeMonth = data.selected.month;
    renderHome(data);
  } catch (err) {
    if (requestId !== homeRequestId) return;
    renderHome(homeData);
    const note = document.querySelector('.home-error');
    note.textContent = err.message;
    note.hidden = false;
    note.scrollIntoView({ block: 'nearest' });
  }
}

function homeAddIncome(event) {
  event.preventDefault();
  const { type, amount, note } = event.target.elements;
  homeSave('POST', '/api/month_income', {
    month: homeData.selected.month,
    type: type.value,
    amount: amount.value,
    note: note.value
  });
}

function homeSetPaid(index) {
  const bill = homeData.selected.bills[index];
  homeSave('PATCH', '/api/card_bills', { id: bill.id, paid: !bill.paid });
}

function homeSetDue(index, value) {
  const bill = homeData.selected.bills[index];
  if (value && value !== bill.due_date) homeSave('PATCH', '/api/card_bills', { id: bill.id, due_date: value });
}

function homeSetCheck(item, checked) {
  homeSave('PUT', '/api/month_checks', { month: homeData.selected.month, item, checked });
}

function homeSetClosed(closed) {
  homeSave(closed ? 'PUT' : 'DELETE', `/api/month_closings/${homeData.selected.month}`);
}

function homePaidButton(paid, action, name, locked) {
  return `<button type="button" class="home-paid${paid ? ' done' : ''}" aria-pressed="${paid}" aria-label="${escapeHtml(name)}: ${paid ? 'paid' : 'not paid'}" onclick="${action}" ${locked ? 'disabled' : ''}>${paid ? '&#10003; Paid' : 'Mark as paid'}</button>`;
}

function homeBill(bill, index, m, locked) {
  const usd = bill.usd ? ` · Includes USD ${homeAmount(bill.usd)}${m.fx ? ` at ${homeAmount(m.fx.rate)}` : ''}` : '';
  return `<div class="home-row">
      <div>${escapeHtml(bill.name)}<small>Statement closed ${homeDay(bill.close_date)}${usd}</small>
        <label class="home-due">Payment date <input type="date" value="${bill.due_date}" aria-label="Payment date of ${escapeHtml(bill.name)}" onblur="homeSetDue(${index}, this.value)" ${locked ? 'disabled' : ''} />${bill.due_is_estimate ? ' <em>estimated</em>' : ''}</label></div>
      <div class="home-pay"><span>${homeAmount(bill.amount)}</span>${homePaidButton(bill.paid, `homeSetPaid(${index})`, bill.name, locked)}</div>
    </div>`;
}

function homeSetLoan(value) {
  const loan = homeData.selected.house_loan;
  const amount = value.trim() === '' ? null : Number(value);
  if (amount === (loan && !loan.estimated_from ? loan.amount : null)) return;
  homeSave('PUT', '/api/month_loans', { month: homeData.selected.month, amount });
}

function homeLoan(loan, locked) {
  const known = loan && !loan.estimated_from;
  const note = !loan ? 'Enter what you pay this month'
    : loan.estimated_from ? `Same as ${homeMonthName(loan.estimated_from, { month: 'long' })}. Enter an amount to change it`
      : loan.entered ? 'Entered by you' : 'From your bank statement';
  return `<div class="home-row">
      <div>House loan<small>${note}</small>
        <label class="home-due">Payment in pesos <input type="number" min="0" step="0.01" aria-label="House loan payment in pesos" value="${known ? loan.amount : ''}" placeholder="${loan ? loan.amount : ''}" onblur="homeSetLoan(this.value)" onkeydown="if (event.key === 'Enter') this.blur()" ${locked ? 'disabled' : ''} /></label></div>
      <div class="home-pay"><span>${homeAmount(loan ? loan.amount : 0)}</span>${loan && loan.amount ? homePaidButton(loan.paid, `homeSetCheck('house_loan_paid', ${!loan.paid})`, 'House loan', locked) : ''}</div>
    </div>`;
}

const HOME_BASE_SOURCES = { loan: 'House loan line', cards: 'cards', bank: 'bank', investments: 'Investments' };

function homeBase(m, name) {
  const note = item => item.from.length
    ? `${item.estimated ? 'Estimated · ' : ''}From ${item.from.map(source => HOME_BASE_SOURCES[source]).join(' and ')}`
    : 'Nothing found';
  return `<section class="home-card">
      <h2>Base expenses in ${name}</h2>
      ${m.base.items.map(item => `<div class="home-row"><div>${escapeHtml(item.name)}<small>${escapeHtml(note(item))}</small></div><span>${homeAmount(item.amount)}</span></div>`).join('')}
      <div class="home-row home-total"><div>Base total</div><span>${homeAmount(m.base.total)}</span></div>
      <p class="home-muted">Card purchases count in the month you pay the bill. A missing item may need its category set in Transactions &amp; Triage.</p>
    </section>`;
}

function homeProjects(m, name) {
  if (!m.projects.items.length && !m.projects.fx_missing) return '';
  return `<section class="home-card">
      <h2>Project costs in ${name}</h2>
      ${m.projects.items.map(p => `<div class="home-row"><div>${escapeHtml(p.name)}</div><span>${homeAmount(p.amount)}</span></div>`).join('')}
      <p class="home-muted">${m.projects.fx_missing ? 'Dollar expenses are missing: add a MEP rate. ' : ''}Shown apart: not added to To pay or Base expenses.</p>
    </section>`;
}

function renderHome(data) {
  homeData = data;
  const m = data.selected;
  const locked = Boolean(m.closed_at);
  const name = homeMonthName(m.month, { month: 'long' });
  const loan = m.house_loan;
  const short = m.left_over < 0;
  const ready = m.checks.every(c => c.checked);
  const nav = (count, label, sign) =>
    `<button type="button" class="btn-secondary" aria-label="${label}" onclick="fetchAndRenderHome('${homeShiftMonth(m.month, count)}')">${sign}</button>`;

  document.getElementById('homeView').innerHTML = `
    <div class="home-top">
      <div class="home-month">${nav(-1, 'Previous month', '&lsaquo;')}<h1>${homeMonthName(m.month)}</h1>${nav(1, 'Next month', '&rsaquo;')}<span class="home-badge${locked ? '' : ' open'}">${locked ? 'Closed' : 'Open'}</span></div>
      <div class="home-muted">What you have to pay this month, all in ARS${m.fx ? ` · Dollars at ${homeAmount(m.fx.rate)} (${m.fx.source === 'balanz' ? 'your Balanz average' : 'MEP'}, ${m.fx.as_of_date})` : ''}</div>
    </div>
    <div class="home-card home-error" role="alert" hidden></div>
    ${m.closed_with ? `<div class="home-card home-line"><span><b>Something changed after you closed ${name}.</b> You closed it with ${homeAmount(m.closed_with.received)} of income and ${homeAmount(m.closed_with.to_pay)} to pay. Reopen it to review.</span></div>` : ''}
    ${m.fx_missing ? `<div class="home-card home-line"><span><b>Dollar purchases are missing from the totals.</b> Add a MEP rate to include them.</span><button type="button" class="btn-primary" onclick="openRatesModal('fx')">Add rate</button></div>` : ''}
    <section class="home-card">
      <h2>Income to pay for ${name}</h2>
      ${locked ? '' : `<form class="home-form" onsubmit="homeAddIncome(event)">
        <label>Type<select name="type" class="form-select">${Object.entries(HOME_INCOME_TYPES).map(([value, label]) => `<option value="${value}">${label}</option>`).join('')}</select></label>
        <label>Amount in pesos<input name="amount" class="form-input" type="number" min="0.01" step="0.01" required /></label>
        <label>Note (optional)<input name="note" class="form-input" type="text" maxlength="200" /></label>
        <button type="submit" class="btn-primary">Add income</button>
      </form>`}
      ${m.income.map(i => `<div class="home-row"><div>${HOME_INCOME_TYPES[i.income_type]}${i.note ? `<small>${escapeHtml(i.note)}</small>` : ''}</div><div class="home-pay"><span>${homeAmount(i.amount)}</span>${locked ? '' : `<button type="button" class="home-remove" aria-label="Remove ${HOME_INCOME_TYPES[i.income_type]} ${homeAmount(i.amount)}" onclick="homeSave('DELETE', '/api/month_income/${i.id}')">Remove</button>`}</div></div>`).join('') || '<p class="home-muted">No income entered yet.</p>'}
    </section>
    <section class="home-card home-kpis">
      <div><small>Income</small><b>${homeAmount(m.received)}</b>${m.reimbursed ? `<small>Includes ${homeAmount(m.reimbursed)} reimbursed to you</small>` : ''}</div>
      <div><small>To pay</small><b>${homeAmount(m.to_pay)}</b><small>${m.to_pay && !m.pending ? 'All paid' : `${homeAmount(m.pending)} not paid yet`}</small></div>
      <div class="${short ? 'home-short' : ''}"><small>${short ? 'Short' : 'Left over'}</small><b>${homeAmount(Math.abs(m.left_over))}</b></div>
    </section>
    ${homeBase(m, name)}
    ${homeProjects(m, name)}
    <div class="home-columns">
      <section class="home-card">
        <h2>To pay in ${name}</h2>
        ${m.bills.map((bill, index) => homeBill(bill, index, m, locked)).join('') || `<p class="home-muted">No card statement with a payment date in ${name}.</p>`}
        ${homeLoan(loan, locked)}
        <div class="home-row home-total"><div>Total to pay</div><span>${homeAmount(m.to_pay)}</span></div>
        ${m.categories.length ? `<details class="home-muted"><summary>What the cards were for</summary>${m.categories.map(c => `<div class="home-row"><div>${escapeHtml(c.name === 'Other/Uncategorized' ? 'No category yet' : c.name)}</div><span>${homeAmount(c.amount)}</span></div>`).join('')}</details>` : ''}
        ${m.sources.length ? `<details class="home-muted"><summary>${m.sources.length} ${m.sources.length === 1 ? 'file' : 'files'} used</summary>${m.sources.map(escapeHtml).join('<br>')}</details>` : ''}
      </section>
      <section class="home-card">
        <h2>Verify and close ${name}</h2>
        ${m.checks.map(c => `<label class="home-check"><input type="checkbox" ${c.checked ? 'checked' : ''} ${locked ? 'disabled' : ''} onchange="homeSetCheck('${c.item}', this.checked)" /><span>${escapeHtml(c.label)}${c.note ? `<small>${escapeHtml(c.note)}</small>` : ''}</span></label>`).join('')}
        <div class="home-close">${locked
          ? '<button type="button" class="btn-secondary" onclick="homeSetClosed(false)">Reopen month</button>'
          : `<button type="button" class="btn-primary" onclick="homeSetClosed(true)" ${ready ? '' : 'disabled'}>Close ${name}</button>${ready ? '' : '<span class="home-muted">Check every line to close the month.</span>'}`}</div>
      </section>
    </div>
    ${homeHistory(data)}`;
}

function homeHistory(data) {
  if (data.history.length < 2) return '';
  return `<section class="home-card home-history"><h2>Months</h2>
      <table><thead><tr><th>Month</th><th>Income</th><th>Base expenses</th><th>To pay</th><th>Left over</th><th>Status</th></tr></thead>
      <tbody>${[...data.history].reverse().map(h => `<tr><td><button type="button" onclick="fetchAndRenderHome('${h.month}')">${homeMonthName(h.month)}</button></td><td>${homeAmount(h.received)}</td><td>${homeAmount(h.base)}</td><td>${homeAmount(h.to_pay)}</td><td>${homeAmount(h.left_over)}</td><td>${h.closed_at ? 'Closed' : 'Open'}</td></tr>`).join('')}</tbody></table>
    </section>`;
}

// Projects: costs loaded from PDFs, confirmed by the user (INT-009)

let projectsData = null;
let projectFile = null; // { file, fileName } of the PDF being confirmed

function projectMoney(total) {
  return ['ARS', 'USD'].filter(c => total[c]).map(c => formatCurrencyScalar(total[c], c)).join(' + ') || '—';
}

// The user's own day, not the UTC one
function projectToday() {
  const now = new Date();
  return new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
}

function resetProjectDate(form) {
  if (!form.elements.date.value) form.elements.date.value = projectToday();
}

function projectsNote(text, failed) {
  const note = document.getElementById('projectNote');
  note.textContent = text;
  note.classList.toggle('home-short', Boolean(failed));
}

async function fetchAndRenderProjects() {
  resetProjectDate(document.getElementById('projectNameInput').form);
  try {
    renderProjects(await homeRequest('/api/projects'));
  } catch (err) {
    projectsNote(err.message, true);
  }
}

function renderProjects(data) {
  projectsData = data;
  document.getElementById('projectNames').innerHTML = data.projects.map(p => `<option value="${escapeHtml(p.name)}"></option>`).join('');
  const nameInput = document.getElementById('projectNameInput');
  if (!nameInput.value && data.projects.length === 1) nameInput.value = data.projects[0].name;
  document.getElementById('projectList').innerHTML = data.projects.map(p => `
    <section class="home-card">
      <h2>${escapeHtml(p.name)}</h2>
      <div class="home-row home-total"><div>Total cost</div><span>${escapeHtml(projectMoney(p.total))}</span></div>
      <div class="home-row"><div>Not paid yet</div><span>${escapeHtml(Object.keys(p.unpaid).length ? projectMoney(p.unpaid) : 'All paid')}</span></div>
      ${p.months.map(m => `<div class="home-row"><div>${homeMonthName(m.month)}</div><span>${escapeHtml(projectMoney(m.total))}</span></div>`).join('')}
      ${p.expenses.length ? '<h2>Expenses</h2>' : '<p class="home-muted">No expenses yet.</p>'}
      ${p.expenses.map(e => `<div class="home-row">
          <div>${escapeHtml(e.description || e.file_name || 'Expense')}<small>Registered ${escapeHtml(e.expense_date)}${e.paid_date ? ` · Paid ${escapeHtml(e.paid_date)}` : ''}${e.file_hash ? ` · <a class="triage-pdf-link" href="/api/projects/file/${escapeHtml(e.file_hash)}" target="_blank" rel="noopener">${escapeHtml(e.file_name || 'PDF')}</a>` : ''}</small></div>
          <div class="home-pay"><span>${escapeHtml(formatCurrencyScalar(e.amount, e.currency))}</span><button type="button" class="home-paid${e.paid_date ? ' done' : ''}" aria-pressed="${Boolean(e.paid_date)}" onclick="setProjectPaid(${Number(e.id)}, ${!e.paid_date})">${e.paid_date ? '&#10003; Paid' : 'Mark as paid'}</button><button type="button" class="home-remove" onclick="removeProjectExpense(${Number(e.id)})">Remove</button></div>
        </div>`).join('')}
    </section>`).join('');
}

async function readProjectPdf(input) {
  projectFile = null;
  if (!input.files.length) return projectsNote('', false);
  const body = new FormData();
  body.append('file', input.files[0]);
  projectsNote('Reading the PDF...', false);
  try {
    const read = await homeRequest('/api/projects/read', { method: 'POST', body });
    projectFile = { file: read.file, fileName: read.file_name };
    const form = input.form.elements;
    form.amount.value = read.amount || '';
    form.currency.value = read.currency;
    form.description.value = '';
    resetProjectDate(input.form);
    projectsNote(read.amount
      ? 'Amount read from the PDF. Check it before saving.'
      : 'The amount could not be read. Type it and save.', false);
  } catch (err) {
    input.value = '';
    projectsNote(err.message, true);
  }
}

async function saveProjectExpense(event) {
  event.preventDefault();
  const form = event.target;
  const { project, date, amount, currency, description } = form.elements;
  try {
    renderProjects(await homeRequest('/api/projects/expenses', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        project: project.value, date: date.value, amount: amount.value, currency: currency.value,
        description: description.value, file: projectFile && projectFile.file,
        file_name: projectFile && projectFile.fileName
      })
    }));
    const keep = project.value;
    form.reset();
    project.value = keep;
    resetProjectDate(form);
    projectFile = null;
    projectsNote('Saved.', false);
  } catch (err) {
    projectsNote(err.message, true);
  }
}

async function setProjectPaid(id, paid) {
  if (!paid && !window.confirm('Mark this expense as not paid? Its payment date is removed.')) return;
  try {
    renderProjects(await homeRequest(`/api/projects/expenses/${id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ paid_date: paid ? projectToday() : null })
    }));
    projectsNote(paid ? 'Payment recorded.' : 'Marked as not paid.', false);
  } catch (err) {
    projectsNote(err.message, true);
  }
}

async function removeProjectExpense(id) {
  if (!window.confirm('Remove this expense?')) return;
  try {
    renderProjects(await homeRequest(`/api/projects/expenses/${id}`, { method: 'DELETE' }));
  } catch (err) {
    projectsNote(err.message, true);
  }
}
