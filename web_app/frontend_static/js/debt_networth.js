// js/debt_networth.js — Debt summary, UVA loan monitor, installment ledger & Net Worth

// ==========================================================================
// DEBT & UVA LOAN MONITOR, INSTALLMENT LEDGER & MODALS (INT-004)
// ==========================================================================
const COST_OF_DEBT_LABELS = {
  financing_interest: 'Financing Interest',
  stamp_tax: 'Stamp Tax (Sellos)',
  card_maintenance: 'Card Maintenance'
};

const DEBT_TYPE_LABELS = {
  uva_loan: 'UVA Loan',
  personal_loan: 'Personal Loan',
  other: 'Other Loan'
};

function formatCurrencySummaryInline(summaryObj, fallbackText = 'ARS 0.00') {
  if (!summaryObj || typeof summaryObj !== 'object') return fallbackText;
  if (summaryObj.currency && summaryObj.total != null && Number.isFinite(Number(summaryObj.total))) {
    return formatCurrencyScalar(summaryObj.total, summaryObj.currency);
  }
  const byCurr = summaryObj.by_currency || {};
  const keys = Object.keys(byCurr).sort((a, b) => {
    const pref = ['ARS', 'USD'];
    const iA = pref.indexOf(a);
    const iB = pref.indexOf(b);
    if (iA !== -1 && iB !== -1) return iA - iB;
    if (iA !== -1) return -1;
    if (iB !== -1) return 1;
    return a.localeCompare(b);
  });
  if (!keys.length) return fallbackText;
  return keys.map(curr => formatCurrencyScalar(byCurr[curr], curr)).join(' + ');
}

function renderCurrencySummaryKpiHtml(summaryObj) {
  if (!summaryObj || typeof summaryObj !== 'object') {
    return '<div class="kpi-value">ARS 0.00</div>';
  }
  if (summaryObj.currency && summaryObj.total != null && Number.isFinite(Number(summaryObj.total))) {
    return `<div class="kpi-value">${escapeHtml(formatCurrencyScalar(summaryObj.total, summaryObj.currency))}</div>`;
  }
  const byCurr = summaryObj.by_currency || {};
  const keys = Object.keys(byCurr).sort((a, b) => {
    const pref = ['ARS', 'USD'];
    const iA = pref.indexOf(a);
    const iB = pref.indexOf(b);
    if (iA !== -1 && iB !== -1) return iA - iB;
    if (iA !== -1) return -1;
    if (iB !== -1) return 1;
    return a.localeCompare(b);
  });
  if (!keys.length) {
    return '<div class="kpi-value">ARS 0.00</div>';
  }
  return keys.map((curr, idx) => {
    const cls = idx === 0 ? 'kpi-value' : 'kpi-value secondary-line';
    return `<div class="${cls}">${escapeHtml(formatCurrencyScalar(byCurr[curr], curr))}</div>`;
  }).join('');
}

async function fetchAndRenderDebt(options = {}) {
  const silent = Boolean(options.silent);
  if (!silent) {
    setAppStatus('loading', 'Loading debt & UVA monitor...');
  }

  let url = '/api/debt/summary';
  if (activeConvertTo) {
    url += `?convert_to=${encodeURIComponent(activeConvertTo)}`;
  }

  try {
    const res = await fetch(url);
    if (res.ok) {
      debtSummaryData = await res.json();
      if (debtSummaryData.latest_uva) {
        latestUvaRate = debtSummaryData.latest_uva;
      }
      renderDebtView();
      if (!silent) {
        setAppStatus('idle', 'Ready');
      }
    } else if (!silent) {
      setAppStatus('error', 'Failed to load debt summary');
    }
  } catch (err) {
    console.warn('Could not fetch /api/debt/summary:', err);
    renderDebtView();
    if (!silent) {
      setAppStatus('error', 'Debt load failed');
    }
  }
}

function renderDebtView() {
  renderDebtKpiStrip();
  renderCardBalances();
  renderUvaAndManualLoans();
  renderInstallmentLedger();
  renderCostOfDebtBreakdown();
}

function renderDebtKpiStrip() {
  const cardsEl = document.getElementById('debtKpiCardsValue');
  const instEl = document.getElementById('debtKpiInstallmentsValue');
  const manualEl = document.getElementById('debtKpiManualValue');
  const totalEl = document.getElementById('debtKpiTotalValue');
  const totalSubEl = document.getElementById('debtKpiTotalSub');
  const uvaMissingBtn = document.getElementById('debtUvaMissingBadge');
  const latestUvaBadge = document.getElementById('debtLatestUvaBadge');

  if (!debtSummaryData) {
    if (cardsEl) cardsEl.innerHTML = '<div class="kpi-value">ARS 0.00</div>';
    if (instEl) instEl.innerHTML = '<div class="kpi-value">ARS 0.00</div>';
    if (manualEl) manualEl.innerHTML = '<div class="kpi-value">ARS 0.00</div>';
    if (totalEl) totalEl.innerHTML = '<div class="kpi-value">ARS 0.00</div>';
    return;
  }

  if (cardsEl) cardsEl.innerHTML = renderCurrencySummaryKpiHtml(debtSummaryData.card_balances);
  if (instEl) instEl.innerHTML = renderCurrencySummaryKpiHtml(debtSummaryData.upcoming_installments);
  if (manualEl) manualEl.innerHTML = renderCurrencySummaryKpiHtml(debtSummaryData.manual_loans);
  if (totalEl) totalEl.innerHTML = renderCurrencySummaryKpiHtml(debtSummaryData.total_debt);

  if (totalSubEl) {
    if (debtSummaryData.mode === 'converted' && debtSummaryData.fx_applied) {
      totalSubEl.textContent = `Unified ${debtSummaryData.currency} at MEP $${formatRateNumber(debtSummaryData.fx_applied.rate)} (${debtSummaryData.fx_applied.as_of_date})`;
    } else {
      const fx = debtSummaryData.mortgage_fx;
      totalSubEl.textContent = 'Cards + future cuotas + manual loans'
        + (fx ? ` · Mortgage in the house's currency at MEP $${formatRateNumber(fx.rate)} (${fx.as_of_date})` : '');
    }
  }

  if (uvaMissingBtn) {
    uvaMissingBtn.style.display = debtSummaryData.uva_missing ? 'inline-flex' : 'none';
  }

  if (latestUvaBadge) {
    const uva = debtSummaryData.latest_uva;
    if (uva && uva.ars_per_uva != null) {
      latestUvaBadge.textContent = `UVA ARS ${formatRateNumber(uva.ars_per_uva)} · ${uva.as_of_date || ''}`;
    } else {
      latestUvaBadge.textContent = 'No UVA rate entered';
    }
  }
}

const UNALLOCATED_REASON_LABELS = {
  card_unclear: 'More than one card could match',
  card_not_loaded: 'No statement loaded for this card',
  other_currency: 'Exceeds the balance in this currency'
};

function renderSourceFileLinks(files) {
  return (files || []).map(name =>
    `<a class="triage-pdf-link" style="font-size: 10px;" href="/api/source_pdf?name=${encodeURIComponent(name)}" target="_blank" rel="noopener">${escapeHtml(name)}</a>`
  ).join(' ');
}

function renderCardBalances() {
  const tbody = document.getElementById('cardBalancesBody');
  const wrap = document.getElementById('unallocatedPaymentsWrap');
  if (!tbody || !wrap) return;
  const cards = (debtSummaryData && debtSummaryData.cards) || [];
  const unallocated = (debtSummaryData && debtSummaryData.unallocated_payments) || [];
  const note = text => `<div style="font-size: 11px; color: var(--color-text-secondary);">${escapeHtml(text)}</div>`;

  tbody.innerHTML = cards.length ? cards.map(card => {
    const money = value => escapeHtml(formatCurrencyScalar(value, card.currency));
    const name = [card.bank, card.card_network].filter(Boolean).join(' ').toUpperCase();
    const payments = card.payments.map(p => `
      <div>${money(p.applied)} <span style="font-size: 11px; color: var(--color-text-secondary);">${escapeHtml(p.date)}</span> ${renderSourceFileLinks(p.source_files)}</div>`).join('');
    return `
      <tr>
        <td><b>${escapeHtml(name)}</b> (${escapeHtml(card.currency)})
          ${note(`Closed ${card.statement_close_date}`)}
          ${renderSourceFileLinks(card.source_files)}
          ${card.missing_statement_after ? note(`Statement missing after ${card.missing_statement_after}; earlier balance not included`) : ''}
        </td>
        <td>${money(card.carried_balance)}${card.carried_balance > 0 && !card.marked_paid ? note('No payment found for this part before closing') : ''}</td>
        <td>${money(card.statement_charges)}</td>
        <td>${payments || (card.marked_paid ? '' : '—')}${card.marked_paid ? note('Marked as paid in Overview') : ''}</td>
        <td><b>${money(card.unpaid)}</b>${card.unpaid > 0 ? note('Already paid? Mark it as paid in Overview') : ''}${card.credit > 0 ? note(`${formatCurrencyScalar(card.credit, card.currency)} in your favor`) : ''}</td>
      </tr>`;
  }).join('') : '<tr><td colspan="5">No card statements loaded yet.</td></tr>';

  wrap.style.display = unallocated.length ? 'block' : 'none';
  document.getElementById('unallocatedPaymentsCount').textContent = String(unallocated.length);
  document.getElementById('unallocatedPaymentsBody').innerHTML = unallocated.map(p => `
    <tr>
      <td>${escapeHtml(p.date)}</td>
      <td>${escapeHtml(p.description)}<div>${escapeHtml(String(p.bank || '').toUpperCase())} ${renderSourceFileLinks(p.source_files)}</div></td>
      <td>${escapeHtml(UNALLOCATED_REASON_LABELS[p.reason] || p.reason)}</td>
      <td>${escapeHtml(formatCurrencyScalar(p.amount, p.currency))}</td>
    </tr>`).join('');
}

function renderUvaAndManualLoans() {
  const uvaContainer = document.getElementById('uvaMonitorCards');
  const stdWrap = document.getElementById('standardManualLoansWrap');
  const stdList = document.getElementById('standardManualLoans');
  if (!uvaContainer) return;

  const uvaMonitor = (debtSummaryData && debtSummaryData.uva_monitor) || { loans: [] };
  const uvaLoans = Array.isArray(uvaMonitor.loans) ? uvaMonitor.loans : [];
  const allDebts = (debtSummaryData && Array.isArray(debtSummaryData.debts)) ? debtSummaryData.debts : [];
  const standardLoans = allDebts.filter(d => !d.is_uva_indexed && String(d.principal_unit || '').toUpperCase() !== 'UVA');

  if (!uvaLoans.length && !standardLoans.length) {
    uvaContainer.innerHTML = `
      <div class="budget-empty-note" style="grid-column: 1 / -1;">
        No manual or UVA-indexed loans tracked yet. Click <b>+ Add Loan / UVA Debt</b> above to monitor UVA indexation drag and principal payoff.
      </div>`;
    if (stdWrap) stdWrap.style.display = 'none';
    return;
  }

  if (!uvaLoans.length) {
    uvaContainer.innerHTML = `
      <div class="budget-empty-note" style="grid-column: 1 / -1;">
        No UVA-indexed loans tracked. Standard manual loans are listed below.
      </div>`;
  } else {
    uvaContainer.innerHTML = uvaLoans.map(loan => {
      const loanId = parseInt(loan.id, 10);
      const isAlert = Boolean(loan.uva_leakage_alert);
      const remainingUvaText = `${formatRateNumber(loan.principal_remaining_uva)} UVA`;
      const origUvaText = `of ${formatRateNumber(loan.original_principal_uva)} UVA orig.`;
      const currentArsText = loan.current_ars_principal != null
        ? formatCurrencyScalar(loan.current_ars_principal, 'ARS')
        : 'Add UVA Rate';
      const currentUsdText = loan.current_usd_principal != null
        ? formatCurrencyScalar(loan.current_usd_principal, 'USD')
        : 'Add MEP FX Rate';
      const nextPayText = loan.estimated_next_payment_ars != null
        ? formatCurrencyScalar(loan.estimated_next_payment_ars, 'ARS')
        : (loan.monthly_payment_units != null ? `${formatRateNumber(loan.monthly_payment_units)} UVA` : '—');
      const monthlyIntText = loan.monthly_tna_interest_ars != null
        ? `TNA interest: ${formatCurrencyScalar(loan.monthly_tna_interest_ars, 'ARS')}/mo`
        : `TNA ${Number(loan.interest_rate_tna || 0).toFixed(2)}%`;

      const interestUva = loan.principal_remaining_uva * Number(loan.interest_rate_tna || 0) / 1200;
      const paymentWarning = loan.monthly_payment_units != null && loan.monthly_payment_units < interestUva
        ? `<div class="uva-metric-sub" style="color: var(--color-danger);">A payment of ${escapeHtml(formatRateNumber(loan.monthly_payment_units))} UVA does not cover the interest. Edit the loan and enter the monthly payment in UVA.</div>`
        : '';
      const instBadge = loan.remaining_installments != null
        ? `<span class="rule-pill">${escapeHtml(loan.remaining_installments)} cuotas left</span>`
        : '';
      const tnaBadge = `<span class="rule-pill merchant">TNA ${escapeHtml(Number(loan.interest_rate_tna || 0).toFixed(2))}%</span>`;
      const alertBadge = isAlert
        ? `<span class="uva-alert-pill" title="UVA index rose faster than USD MEP, increasing debt in real USD terms">UVA Leakage Alert</span>`
        : '';

      let indexationBlock = '';
      if (loan.baseline_as_of_date && loan.uva_growth_pct != null) {
        const realUsdCls = (loan.real_usd_change != null && Number(loan.real_usd_change) > 0) ? ' warn' : ' ok';
        const realUsdDisplay = loan.real_usd_change != null
          ? `${formatSignedCurrency(loan.real_usd_change, 'USD')}${loan.real_usd_change_pct != null ? ` (${formatSignedPct(loan.real_usd_change_pct)})` : ''}`
          : 'Add FX rates to compare';
        indexationBlock = `
          <div class="uva-indexation-box">
            <div class="uva-indexation-title">
              <span>Indexation vs. USD MEP</span>
              <span style="color: var(--color-text-secondary); font-weight: 500;">Since ${escapeHtml(loan.baseline_as_of_date)}</span>
            </div>
            <div class="uva-indexation-stats">
              <div>UVA Growth: <b>${escapeHtml(formatSignedPct(loan.uva_growth_pct))}</b></div>
              <div>USD MEP Growth: <b>${escapeHtml(loan.mep_growth_pct != null ? formatSignedPct(loan.mep_growth_pct) : '—')}</b></div>
              <div>ARS Indexation Drag: <b>${escapeHtml(formatSignedCurrency(loan.ars_indexation_growth, 'ARS'))}</b></div>
              <div>Real USD Change: <span class="uva-stat-delta${realUsdCls}">${escapeHtml(realUsdDisplay)}</span></div>
            </div>
          </div>`;
      } else {
        indexationBlock = `
          <div class="uva-indexation-box">
            <div class="uva-indexation-title">
              <span>Indexation Tracking</span>
            </div>
            <div style="font-size: 11px; color: var(--color-text-secondary);">
              ${loan.latest_uva_rate == null
                ? 'Add a manual UVA rate in FX / UVA Rates to value this loan in ARS and monitor indexation drag.'
                : 'Add at least two dated UVA &amp; MEP rate snapshots to measure ARS indexation growth vs. real USD drift.'}
            </div>
          </div>`;
      }

      return `
        <article class="uva-loan-card${isAlert ? ' leakage-alert' : ''}">
          <div class="uva-card-head">
            <div>
              <div class="uva-loan-title">${escapeHtml(loan.name)}</div>
              <div class="uva-loan-lender">${escapeHtml(loan.lender)}${loan.start_date ? ` · Started ${escapeHtml(loan.start_date)}` : ''}</div>
            </div>
            <div class="uva-badges-row">
              ${instBadge}
              ${tnaBadge}
              ${alertBadge}
            </div>
          </div>

          <div class="uva-metrics-grid">
            <div class="uva-metric-tile">
              <div class="uva-metric-label">Remaining Principal</div>
              <div class="uva-metric-val">${escapeHtml(remainingUvaText)}</div>
              <div class="uva-metric-sub">${escapeHtml(origUvaText)}</div>
            </div>
            <div class="uva-metric-tile">
              <div class="uva-metric-label">Current Valuation</div>
              <div class="uva-metric-val">${escapeHtml(currentArsText)}</div>
              <div class="uva-metric-sub">${escapeHtml(currentUsdText)}</div>
            </div>
            <div class="uva-metric-tile" style="grid-column: 1 / -1;">
              <div class="uva-metric-label">Est. Next Payment &amp; Monthly Interest</div>
              <div class="uva-metric-val">${escapeHtml(nextPayText)}</div>
              <div class="uva-metric-sub">${escapeHtml(monthlyIntText)}</div>
              ${paymentWarning}
            </div>
          </div>

          ${indexationBlock}

          <div class="loan-actions-bar">
            <button type="button" class="btn-teal" onclick="openDebtPaymentModal(${loanId})">Log Payment</button>
            <button type="button" class="btn-secondary" onclick="openDebtModal(${loanId})">Edit</button>
            <button type="button" class="btn-danger-ghost" onclick="deleteDebtItem(${loanId}, this)">Delete</button>
          </div>
        </article>`;
    }).join('');
  }

  if (stdWrap && stdList) {
    if (!standardLoans.length) {
      stdWrap.style.display = 'none';
    } else {
      stdWrap.style.display = 'block';
      stdList.innerHTML = standardLoans.map(d => {
        const loanId = parseInt(d.id, 10);
        const unit = String(d.principal_unit || 'ARS').toUpperCase();
        const typeLabel = DEBT_TYPE_LABELS[d.debt_type] || d.debt_type || 'Loan';
        const instText = d.remaining_installments != null ? ` · ${d.remaining_installments} cuotas left` : '';
        const tnaText = `TNA ${Number(d.interest_rate_tna || 0).toFixed(2)}%`;
        const secondaryVal = (unit === 'ARS' && d.current_usd_value != null)
          ? `≈ ${formatCurrencyScalar(d.current_usd_value, 'USD')}`
          : ((unit === 'USD' && d.current_ars_value != null) ? `≈ ${formatCurrencyScalar(d.current_ars_value, 'ARS')}` : '');

        return `
          <div class="standard-loan-row">
            <div>
              <div style="font-size: 13px; font-weight: 700; color: var(--color-primary);">${escapeHtml(d.name)}</div>
              <div style="font-size: 11px; color: var(--color-text-secondary); margin-top: 2px;">
                <span class="rule-pill" style="margin-right: 6px;">${escapeHtml(typeLabel)}</span>
                ${escapeHtml(d.lender)} · ${escapeHtml(tnaText)}${escapeHtml(instText)}
              </div>
            </div>
            <div style="display: flex; align-items: center; gap: 14px; flex-wrap: wrap;">
              <div style="text-align: right; font-variant-numeric: tabular-nums;">
                <div style="font-size: 14px; font-weight: 700; color: var(--color-primary);">${escapeHtml(formatCurrencyScalar(d.principal_remaining, unit))}</div>
                ${secondaryVal ? `<div style="font-size: 11px; color: var(--color-text-secondary);">${escapeHtml(secondaryVal)}</div>` : ''}
              </div>
              <div style="display: flex; align-items: center; gap: 6px;">
                <button type="button" class="btn-teal" onclick="openDebtPaymentModal(${loanId})">Log Payment</button>
                <button type="button" class="btn-secondary" onclick="openDebtModal(${loanId})">Edit</button>
                <button type="button" class="btn-danger-ghost" onclick="deleteDebtItem(${loanId}, this)">Delete</button>
              </div>
            </div>
          </div>`;
      }).join('');
    }
  }
}

function renderInstallmentLedger() {
  const tbody = document.getElementById('installmentLedgerBody');
  const countEl = document.getElementById('installmentLedgerCount');
  const freedPill = document.getElementById('freedNextMonthPill');
  if (!tbody) return;

  const ledger = (debtSummaryData && debtSummaryData.installment_ledger) || {};
  const plans = Array.isArray(ledger.plans) ? ledger.plans : [];
  const ledgerCurrency = ledger.currency || null;

  if (countEl) {
    countEl.textContent = `${plans.length} ${plans.length === 1 ? 'plan' : 'plans'}`;
  }
  if (freedPill) {
    const freedText = formatCurrencySummaryInline(ledger.freed_next_month, 'ARS 0.00');
    freedPill.textContent = `Cash Flow Freed Next Month: ${freedText}`;
  }

  if (!plans.length) {
    tbody.innerHTML = `
      <tr>
        <td colspan="6" style="text-align: center; color: var(--color-text-secondary); padding: 18px;">
          No active credit card installment plans found in the latest card statements.
        </td>
      </tr>`;
    return;
  }

  tbody.innerHTML = plans.map(plan => {
    const cardLabel = [plan.bank, plan.card_network].filter(Boolean).join(' · ').toUpperCase() || 'TDC';
    const progressLabel = `${plan.current_cuota}/${plan.total_cuotas}`;
    const finishingTag = plan.finishing_this_cycle
      ? '<span class="finishing-badge">Finishing</span>'
      : '';
    const pdfMarkup = plan.file_name
      ? `<div style="margin-top: 2px;"><a class="triage-pdf-link" style="font-size: 10px;" href="/api/source_pdf?name=${encodeURIComponent(plan.file_name)}" target="_blank" rel="noopener">${escapeHtml(plan.file_name)}</a></div>`
      : '';
    const showConvertedMonthly = ledgerCurrency && plan.converted_monthly_amount != null && ledgerCurrency !== plan.currency;
    const showConvertedRem = ledgerCurrency && plan.converted_remaining_principal != null && ledgerCurrency !== plan.currency;

    return `
      <tr>
        <td>
          <div style="font-weight: 700; color: var(--color-text-primary);">${escapeHtml(plan.normalized_merchant || plan.description)}</div>
          <div class="triage-raw-desc" style="font-size: 10px;">${escapeHtml(plan.description || '')}</div>
          ${pdfMarkup}
        </td>
        <td><span class="triage-bank-pill">${escapeHtml(cardLabel)}</span></td>
        <td style="white-space: nowrap;">
          <span class="rule-pill">${escapeHtml(progressLabel)}</span>${finishingTag}
        </td>
        <td style="font-variant-numeric: tabular-nums; font-weight: 600;">${escapeHtml(plan.payoff_month || '—')}</td>
        <td style="font-variant-numeric: tabular-nums; white-space: nowrap;">
          <div style="font-weight: 700; color: var(--color-primary);">${escapeHtml(formatCurrencyScalar(plan.monthly_amount, plan.currency))}</div>
          ${showConvertedMonthly ? `<div style="font-size: 10px; color: var(--color-secondary);">≈ ${escapeHtml(formatCurrencyScalar(plan.converted_monthly_amount, ledgerCurrency))}</div>` : ''}
        </td>
        <td style="font-variant-numeric: tabular-nums; white-space: nowrap;">
          <div style="font-weight: 600;">${escapeHtml(formatCurrencyScalar(plan.remaining_principal, plan.currency))}</div>
          ${showConvertedRem ? `<div style="font-size: 10px; color: var(--color-secondary);">≈ ${escapeHtml(formatCurrencyScalar(plan.converted_remaining_principal, ledgerCurrency))}</div>` : ''}
        </td>
      </tr>`;
  }).join('');
}

function renderCostOfDebtBreakdown() {
  const grid = document.getElementById('costOfDebtByTypeGrid');
  const totalPill = document.getElementById('costOfDebtTotalPill');
  const sourcesEl = document.getElementById('costOfDebtSources');
  if (!grid) return;

  const cod = (debtSummaryData && debtSummaryData.cost_of_debt) || {};
  const byType = Array.isArray(cod.by_type) ? cod.by_type : [];
  const sources = Array.isArray(cod.source_files) ? cod.source_files : [];

  if (totalPill) {
    totalPill.textContent = formatCurrencySummaryInline(cod.totals, 'ARS 0.00');
  }

  const canonicalTypes = ['financing_interest', 'stamp_tax', 'card_maintenance'];
  const grouped = {};
  canonicalTypes.forEach(t => { grouped[t] = []; });
  byType.forEach(item => {
    const key = item.cost_type || 'other';
    if (!grouped[key]) grouped[key] = [];
    grouped[key].push(item);
  });

  grid.innerHTML = canonicalTypes.map(typeKey => {
    const label = COST_OF_DEBT_LABELS[typeKey] || typeKey;
    const entries = grouped[typeKey] || [];
    const linesMarkup = entries.length
      ? entries.map((entry, idx) => {
          const cls = idx === 0 ? 'kpi-value' : 'kpi-value secondary-line';
          return `<div class="${cls}" style="font-size: ${idx === 0 ? '16px' : '12px'};">${escapeHtml(formatCurrencyScalar(entry.total, entry.currency))}</div>`;
        }).join('')
      : '<div class="kpi-value" style="font-size: 15px; color: var(--color-text-secondary);">ARS 0.00</div>';

    return `
      <article class="cost-debt-card">
        <div class="kpi-label">${escapeHtml(label)}</div>
        <div class="kpi-value-stack">${linesMarkup}</div>
      </article>`;
  }).join('');

  if (sourcesEl) {
    if (!sources.length) {
      sourcesEl.style.display = 'none';
      sourcesEl.innerHTML = '';
    } else {
      sourcesEl.style.display = 'flex';
      const links = sources.slice(0, 8).map(name =>
        `<a class="triage-pdf-link" href="/api/source_pdf?name=${encodeURIComponent(name)}" target="_blank" rel="noopener">${escapeHtml(name)}</a>`
      ).join(' · ');
      sourcesEl.innerHTML = `<span><b>Source Statements:</b></span> ${links}`;
    }
  }
}

// ---- Add / Edit Debt Modal ----
function handleDebtTypeChange() {
  const typeSelect = document.getElementById('debtTypeSelect');
  const unitSelect = document.getElementById('debtUnitSelect');
  if (!typeSelect || !unitSelect) return;
  if (typeSelect.value === 'uva_loan') {
    unitSelect.value = 'UVA';
  } else if (unitSelect.value === 'UVA') {
    unitSelect.value = 'ARS';
  }
  updateDebtUvaHint();
}

function updateDebtUvaHint() {
  const hint = document.getElementById('debtUvaHint');
  if (hint) hint.style.display = document.getElementById('debtUnitSelect').value === 'UVA' ? '' : 'none';
}

let onDebtCreated = null; // set while the house form waits for a new mortgage

function openDebtModal(debtId = null, { forHouse = null } = {}) {
  onDebtCreated = forHouse;
  const modal = document.getElementById('debtModal');
  if (!modal) return;

  const titleEl = document.getElementById('debtModalTitle');
  const saveBtn = document.getElementById('saveDebtBtn');
  const editIdInput = document.getElementById('debtEditIdInput');
  const nameInput = document.getElementById('debtNameInput');
  const lenderInput = document.getElementById('debtLenderInput');
  const typeSelect = document.getElementById('debtTypeSelect');
  const unitSelect = document.getElementById('debtUnitSelect');
  const tnaInput = document.getElementById('debtTnaInput');
  const origInput = document.getElementById('debtOriginalPrincipalInput');
  const remInput = document.getElementById('debtRemainingPrincipalInput');
  const monthlyInput = document.getElementById('debtMonthlyPaymentInput');
  const instInput = document.getElementById('debtRemainingInstInput');
  const startInput = document.getElementById('debtStartDateInput');
  const notesInput = document.getElementById('debtNotesInput');

  const existing = debtId != null && debtSummaryData && Array.isArray(debtSummaryData.debts)
    ? debtSummaryData.debts.find(d => Number(d.id) === Number(debtId))
    : null;

  if (existing) {
    if (titleEl) titleEl.textContent = `Edit Loan — ${existing.name}`;
    if (saveBtn) saveBtn.textContent = 'Update Loan';
    editIdInput.value = String(existing.id);
    nameInput.value = existing.name || '';
    lenderInput.value = existing.lender || '';
    typeSelect.value = existing.debt_type || (existing.is_uva_indexed ? 'uva_loan' : 'personal_loan');
    unitSelect.value = String(existing.principal_unit || 'ARS').toUpperCase();
    tnaInput.value = existing.interest_rate_tna != null ? String(existing.interest_rate_tna) : '0';
    origInput.value = existing.original_principal != null ? String(existing.original_principal) : '';
    remInput.value = existing.principal_remaining != null ? String(existing.principal_remaining) : '';
    monthlyInput.value = existing.monthly_payment_units != null ? String(existing.monthly_payment_units) : '';
    instInput.value = existing.remaining_installments != null ? String(existing.remaining_installments) : '';
    startInput.value = existing.start_date || '';
    notesInput.value = existing.notes || '';
  } else {
    if (titleEl) titleEl.textContent = forHouse ? 'Add Mortgage' : 'Add Loan / UVA Debt';
    if (saveBtn) saveBtn.textContent = forHouse ? 'Save Mortgage' : 'Save Loan';
    editIdInput.value = '';
    nameInput.value = forHouse ? 'Mortgage' : '';
    lenderInput.value = '';
    typeSelect.value = 'uva_loan';
    unitSelect.value = 'UVA';
    tnaInput.value = '0';
    origInput.value = '';
    remInput.value = '';
    monthlyInput.value = '';
    instInput.value = '';
    startInput.value = '';
    notesInput.value = '';
  }

  updateDebtUvaHint();
  modal.classList.add('open');
}

function closeDebtModal() {
  onDebtCreated = null;
  const modal = document.getElementById('debtModal');
  if (modal) modal.classList.remove('open');
}

function handleDebtModalBackdropClick(event) {
  if (event.target && event.target.id === 'debtModal') {
    closeDebtModal();
  }
}

async function handleSaveDebt(event) {
  event.preventDefault();
  const editId = (document.getElementById('debtEditIdInput').value || '').trim();
  const name = (document.getElementById('debtNameInput').value || '').trim();
  const lender = (document.getElementById('debtLenderInput').value || '').trim();
  const debtType = document.getElementById('debtTypeSelect').value || 'personal_loan';
  const principalUnit = document.getElementById('debtUnitSelect').value || 'ARS';
  const isUva = debtType === 'uva_loan' || principalUnit === 'UVA';
  const origRaw = document.getElementById('debtOriginalPrincipalInput').value;
  const remRaw = (document.getElementById('debtRemainingPrincipalInput').value || '').trim();
  const origPrincipal = parseFloat(origRaw !== '' ? origRaw : remRaw);
  const tnaRaw = (document.getElementById('debtTnaInput').value || '').trim();
  const monthlyRaw = (document.getElementById('debtMonthlyPaymentInput').value || '').trim();
  const instRaw = (document.getElementById('debtRemainingInstInput').value || '').trim();
  const startDate = (document.getElementById('debtStartDateInput').value || '').trim();
  const notes = (document.getElementById('debtNotesInput').value || '').trim();
  const submitBtn = document.getElementById('saveDebtBtn');

  if (!name || !lender || !Number.isFinite(origPrincipal) || origPrincipal <= 0) {
    showInlineFeedback('debtFormFeedback', 'Enter the name, the lender, and the total owed today.', true);
    return;
  }

  const payload = {
    name: name,
    lender: lender,
    debt_type: debtType,
    is_uva_indexed: isUva,
    original_principal: origPrincipal,
    principal_unit: principalUnit,
    interest_rate_tna: tnaRaw !== '' && Number.isFinite(parseFloat(tnaRaw)) ? parseFloat(tnaRaw) : 0,
    principal_remaining: remRaw !== '' ? parseFloat(remRaw) : origPrincipal,
    monthly_payment_units: monthlyRaw !== '' ? parseFloat(monthlyRaw) : null,
    remaining_installments: instRaw !== '' ? parseInt(instRaw, 10) : null,
    start_date: startDate || null,
    notes: notes || null
  };

  submitBtn.disabled = true;
  setAppStatus('loading', editId ? 'Updating loan...' : 'Saving loan...');

  try {
    const url = editId ? `/api/debts/${encodeURIComponent(editId)}` : '/api/debts';
    const method = editId ? 'PUT' : 'POST';
    const res = await fetch(url, {
      method: method,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to save loan.');
    }

    showInlineFeedback('debtFormFeedback', editId ? 'Loan updated' : 'Loan added', false);
    setAppStatus('success', editId ? 'Loan updated' : 'Loan added');
    if (!editId && onDebtCreated) onDebtCreated(data.debt);
    await Promise.all([
      fetchAndRenderDebt({ silent: true }),
      fetchAndRenderNetWorth({ silent: true })
    ]);
    closeDebtModal();
  } catch (err) {
    showInlineFeedback('debtFormFeedback', err.message || 'Could not save loan.', true);
    setAppStatus('error', 'Save loan failed');
  } finally {
    submitBtn.disabled = false;
  }
}

async function deleteDebtItem(debtId, btnEl) {
  if (btnEl) btnEl.disabled = true;
  setAppStatus('loading', 'Deleting loan...');

  try {
    const res = await fetch(`/api/debts/${debtId}`, { method: 'DELETE' });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to delete loan.');
    }
    setAppStatus('success', 'Loan deleted');
    await Promise.all([
      fetchAndRenderDebt({ silent: true }),
      fetchAndRenderNetWorth({ silent: true })
    ]);
  } catch (err) {
    setAppStatus('error', err.message || 'Delete loan failed');
    if (btnEl) btnEl.disabled = false;
  }
}

// ---- Log Debt Payment Modal ----
async function openDebtPaymentModal(debtId) {
  const modal = document.getElementById('debtPaymentModal');
  if (!modal) return;

  const loan = debtSummaryData && Array.isArray(debtSummaryData.debts)
    ? debtSummaryData.debts.find(d => Number(d.id) === Number(debtId))
    : null;
  activeDebtPaymentsLoan = loan || { id: debtId, name: `Loan #${debtId}`, principal_unit: 'ARS' };

  const subtitleEl = document.getElementById('debtPaymentModalSubtitle');
  const loanIdInput = document.getElementById('debtPayLoanIdInput');
  const dateInput = document.getElementById('debtPayDateInput');
  const amountInput = document.getElementById('debtPayAmountInput');
  const currSelect = document.getElementById('debtPayCurrencySelect');
  const prinInput = document.getElementById('debtPayPrincipalReducedInput');
  const intInput = document.getElementById('debtPayInterestArsInput');
  const uvaInput = document.getElementById('debtPayUvaRateInput');
  const noteInput = document.getElementById('debtPayNoteInput');
  const decCb = document.getElementById('debtPayDecrementCb');

  const unit = String(activeDebtPaymentsLoan.principal_unit || 'ARS').toUpperCase();
  const isUva = Boolean(activeDebtPaymentsLoan.is_uva_indexed) || unit === 'UVA';

  if (subtitleEl) {
    const remText = activeDebtPaymentsLoan.principal_remaining != null
      ? `${formatRateNumber(activeDebtPaymentsLoan.principal_remaining)} ${unit} remaining`
      : '';
    subtitleEl.textContent = `${activeDebtPaymentsLoan.name}${remText ? ' · ' + remText : ''}`;
  }
  loanIdInput.value = String(debtId);
  dateInput.value = getTodayIsoDate();
  amountInput.value = activeDebtPaymentsLoan.monthly_payment_units != null
    ? String(activeDebtPaymentsLoan.monthly_payment_units)
    : '';
  currSelect.value = unit;
  prinInput.value = '';
  intInput.value = '';
  uvaInput.value = (isUva && latestUvaRate && latestUvaRate.ars_per_uva != null)
    ? String(latestUvaRate.ars_per_uva)
    : '';
  noteInput.value = '';
  decCb.checked = true;

  modal.classList.add('open');
  await loadDebtPaymentsHistory(debtId);
}

function closeDebtPaymentModal() {
  const modal = document.getElementById('debtPaymentModal');
  if (modal) modal.classList.remove('open');
}

function handleDebtPaymentModalBackdropClick(event) {
  if (event.target && event.target.id === 'debtPaymentModal') {
    closeDebtPaymentModal();
  }
}

async function loadDebtPaymentsHistory(debtId) {
  const tbody = document.getElementById('debtPaymentsTableBody');
  if (tbody) {
    tbody.innerHTML = '<tr><td colspan="6" style="text-align: center; color: var(--color-text-secondary); padding: 14px;">Loading payment history...</td></tr>';
  }

  try {
    const res = await fetch(`/api/debts/${debtId}/payments`);
    if (res.ok) {
      const data = await res.json();
      activeDebtPaymentsList = Array.isArray(data.payments) ? data.payments : [];
      if (data.debt) activeDebtPaymentsLoan = data.debt;
    } else {
      activeDebtPaymentsList = [];
    }
  } catch (err) {
    console.warn('Could not load debt payments:', err);
    activeDebtPaymentsList = [];
  }

  renderDebtPaymentsTable();
}

function renderDebtPaymentsTable() {
  const tbody = document.getElementById('debtPaymentsTableBody');
  if (!tbody) return;

  if (!activeDebtPaymentsList.length) {
    tbody.innerHTML = '<tr><td colspan="6" style="text-align: center; color: var(--color-text-secondary); padding: 14px;">No payments logged for this loan yet.</td></tr>';
    return;
  }

  const unit = String((activeDebtPaymentsLoan && activeDebtPaymentsLoan.principal_unit) || 'ARS').toUpperCase();
  tbody.innerHTML = activeDebtPaymentsList.map(p => {
    const paidText = `${formatRateNumber(p.amount_units)} ${String(p.amount_currency || 'ARS').toUpperCase()}`;
    const prinText = p.principal_reduced_units != null ? `${formatRateNumber(p.principal_reduced_units)} ${unit}` : '—';
    const intText = p.interest_paid_ars != null ? formatCurrencyScalar(p.interest_paid_ars, 'ARS') : '—';
    const uvaText = p.uva_rate_used != null ? `ARS ${formatRateNumber(p.uva_rate_used)}` : '—';
    return `
      <tr>
        <td style="font-variant-numeric: tabular-nums; font-weight: 600; white-space: nowrap;">${escapeHtml(p.payment_date || '—')}</td>
        <td style="font-variant-numeric: tabular-nums; font-weight: 700; color: var(--color-primary); white-space: nowrap;">${escapeHtml(paidText)}</td>
        <td style="font-variant-numeric: tabular-nums; color: var(--color-secondary);">${escapeHtml(prinText)}</td>
        <td style="font-variant-numeric: tabular-nums;">${escapeHtml(intText)}</td>
        <td style="font-variant-numeric: tabular-nums;">${escapeHtml(uvaText)}</td>
        <td style="color: var(--color-text-secondary);">${escapeHtml(p.note || '—')}</td>
      </tr>`;
  }).join('');
}

async function handleSaveDebtPayment(event) {
  event.preventDefault();
  const debtId = (document.getElementById('debtPayLoanIdInput').value || '').trim();
  const paymentDate = (document.getElementById('debtPayDateInput').value || '').trim();
  const amountInput = document.getElementById('debtPayAmountInput');
  const amountCurrency = document.getElementById('debtPayCurrencySelect').value || 'ARS';
  const prinInput = document.getElementById('debtPayPrincipalReducedInput');
  const intInput = document.getElementById('debtPayInterestArsInput');
  const uvaInput = document.getElementById('debtPayUvaRateInput');
  const noteInput = document.getElementById('debtPayNoteInput');
  const decrementRemaining = Boolean(document.getElementById('debtPayDecrementCb').checked);
  const submitBtn = document.getElementById('saveDebtPaymentBtn');

  const amountUnits = parseFloat(amountInput.value);
  if (!debtId || !paymentDate || !Number.isFinite(amountUnits) || amountUnits <= 0) {
    showInlineFeedback('debtPaymentFeedback', 'Payment date and positive amount are required.', true);
    return;
  }

  const payload = {
    payment_date: paymentDate,
    amount_units: amountUnits,
    amount_currency: amountCurrency,
    decrement_remaining: decrementRemaining
  };
  if ((prinInput.value || '').trim() !== '') {
    payload.principal_reduced_units = parseFloat(prinInput.value);
  }
  if ((intInput.value || '').trim() !== '') {
    payload.interest_paid_ars = parseFloat(intInput.value);
  }
  if ((uvaInput.value || '').trim() !== '') {
    payload.uva_rate_used = parseFloat(uvaInput.value);
  }
  if ((noteInput.value || '').trim() !== '') {
    payload.note = noteInput.value.trim();
  }

  submitBtn.disabled = true;
  setAppStatus('loading', 'Recording loan payment...');

  try {
    const res = await fetch(`/api/debts/${encodeURIComponent(debtId)}/payments`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to record payment.');
    }

    prinInput.value = '';
    intInput.value = '';
    noteInput.value = '';

    showInlineFeedback('debtPaymentFeedback', 'Payment recorded', false);
    setAppStatus('success', 'Payment recorded');
    await Promise.all([
      loadDebtPaymentsHistory(debtId),
      fetchAndRenderDebt({ silent: true }),
      fetchAndRenderNetWorth({ silent: true })
    ]);
  } catch (err) {
    showInlineFeedback('debtPaymentFeedback', err.message || 'Could not record payment.', true);
    setAppStatus('error', 'Payment failed');
  } finally {
    submitBtn.disabled = false;
  }
}

// ==========================================================================
// NET WORTH EQUATION, TIMELINE, ACCOUNTS & 2-MIN CHECK-IN (INT-005)
// ==========================================================================

function renderSignedSummaryKpiHtml(summaryObj, highlightNegative = false) {
  if (!summaryObj || typeof summaryObj !== 'object') {
    return '<div class="kpi-value">ARS 0.00</div>';
  }
  if (summaryObj.currency && summaryObj.total != null && Number.isFinite(Number(summaryObj.total))) {
    const val = Number(summaryObj.total);
    const negCls = (highlightNegative && val < 0) ? ' negative' : '';
    return `<div class="kpi-value${negCls}">${escapeHtml(formatSignedCurrencyClean(val, summaryObj.currency))}</div>`;
  }
  const byCurr = summaryObj.by_currency || {};
  const keys = Object.keys(byCurr).sort((a, b) => {
    const pref = ['ARS', 'USD'];
    const iA = pref.indexOf(a);
    const iB = pref.indexOf(b);
    if (iA !== -1 && iB !== -1) return iA - iB;
    if (iA !== -1) return -1;
    if (iB !== -1) return 1;
    return a.localeCompare(b);
  });
  if (!keys.length) {
    return '<div class="kpi-value">ARS 0.00</div>';
  }
  return keys.map((curr, idx) => {
    const val = Number(byCurr[curr] || 0);
    const negCls = (highlightNegative && val < 0) ? ' negative' : '';
    const cls = idx === 0 ? `kpi-value${negCls}` : `kpi-value secondary-line${negCls}`;
    return `<div class="${cls}">${escapeHtml(formatSignedCurrencyClean(val, curr))}</div>`;
  }).join('');
}

async function fetchAndRenderNetWorth(options = {}) {
  const silent = Boolean(options.silent);
  if (!silent) {
    setAppStatus('loading', 'Loading net worth...');
  }

  const params = new URLSearchParams();
  params.append('scope', netWorthScope || 'total');
  if (activeConvertTo) {
    params.append('convert_to', activeConvertTo);
  }
  const url = `/api/net_worth?${params.toString()}`;

  try {
    const res = await fetch(url);
    if (res.ok) {
      netWorthData = await res.json();
      if (netWorthData.latest_uva) {
        latestUvaRate = netWorthData.latest_uva;
      }
      renderNetWorthView();
      if (!silent) {
        setAppStatus('idle', 'Ready');
      }
    } else if (!silent) {
      setAppStatus('error', 'Failed to load net worth');
    }
  } catch (err) {
    console.warn('Could not fetch /api/net_worth:', err);
    renderNetWorthView();
    if (!silent) {
      setAppStatus('error', 'Net worth load failed');
    }
  }
}

function renderNetWorthView() {
  updateNetWorthScopeUI();
  renderNetWorthKpiStrip();
  renderNetWorthTimelineChart();
  renderNetWorthAccountsList();
}

function renderNetWorthKpiStrip() {
  const liqEl = document.getElementById('nwKpiLiquidValue');
  const invEl = document.getElementById('nwKpiInvestValue');
  const invSubEl = document.getElementById('nwKpiInvestSub');
  const debtEl = document.getElementById('nwKpiDebtValue');
  const debtSubEl = document.getElementById('nwKpiDebtSub');
  const nwEl = document.getElementById('nwKpiNetWorthValue');
  const metaEl = document.getElementById('nwKpiNetWorthMeta');
  const asOfPill = document.getElementById('netWorthAsOfPill');

  if (!netWorthData) {
    if (liqEl) liqEl.innerHTML = '<div class="kpi-value">ARS 0.00</div>';
    if (invEl) invEl.innerHTML = '<div class="kpi-value">ARS 0.00</div>';
    if (debtEl) debtEl.innerHTML = '<div class="kpi-value">ARS 0.00</div>';
    if (nwEl) nwEl.innerHTML = '<div class="kpi-value">ARS 0.00</div>';
    if (metaEl) metaEl.innerHTML = '';
    if (asOfPill) asOfPill.textContent = 'As of —';
    return;
  }

  const scope = netWorthData.scope || netWorthScope || 'total';
  if (liqEl) liqEl.innerHTML = renderSignedSummaryKpiHtml(netWorthData.liquid_assets, false);
  if (invEl) invEl.innerHTML = renderSignedSummaryKpiHtml(netWorthData.investment_assets, false);
  if (debtEl) debtEl.innerHTML = renderSignedSummaryKpiHtml(netWorthData.total_debt, false);
  if (nwEl) nwEl.innerHTML = renderSignedSummaryKpiHtml(netWorthData.net_worth, true);
  if (asOfPill) {
    const scopeTag = scope === 'liquid' ? 'Liquid & Marketable' : 'Total Wealth';
    asOfPill.textContent = `As of ${netWorthData.as_of_date || '—'} · ${scopeTag}`;
  }

  const reAssets = netWorthData.real_estate_assets || null;
  const reInline = reAssets ? formatCurrencySummaryInline(reAssets, '') : '';
  const tiers = netWorthData.wealth_tiers || null;
  const reNetEqInline = (tiers && tiers.real_estate_net_equity)
    ? formatCurrencySummaryInline(tiers.real_estate_net_equity, '')
    : '';

  if (invSubEl) {
    if (scope === 'liquid') {
      invSubEl.textContent = 'Marketable investments only (excl. Retirement & House)';
    } else if (reInline && reInline !== 'ARS 0.00') {
      invSubEl.textContent = `Market + Retirement · House: ${reInline}`;
    } else {
      invSubEl.textContent = 'Brokers, CEDEARs, FCI, Retirement & Portfolio';
    }
  }

  if (debtSubEl) {
    debtSubEl.textContent = scope === 'liquid'
      ? 'Non-mortgage debt only (cards + cuotas + loans)'
      : 'Cards + cuotas + manual, UVA & mortgage loans';
    const fx = netWorthData.mortgage_fx;
    if (fx && scope === 'total') debtSubEl.textContent += ` · Mortgage in the house's currency at MEP $${formatRateNumber(fx.rate)} (${fx.as_of_date})`;
    if (netWorthData.estimated) debtSubEl.textContent += ' · Estimated';
  }

  if (metaEl) {
    const pills = [];
    if (scope === 'total' && reNetEqInline && reNetEqInline !== 'ARS 0.00') {
      pills.push(`<span class="nw-delta-pill neutral">Home Equity ${escapeHtml(reNetEqInline)}</span>`);
    }
    const delta = netWorthData.mom_delta;
    if (delta && typeof delta === 'object') {
      if (delta.currency && delta.amount != null && Number.isFinite(Number(delta.amount))) {
        const amt = Number(delta.amount);
        const cls = amt < 0 ? ' negative' : (amt === 0 ? ' neutral' : '');
        const pctPart = (delta.pct != null && Number.isFinite(Number(delta.pct))) ? ` (${formatSignedPct(delta.pct)})` : '';
        pills.push(`<span class="nw-delta-pill${cls}">MoM ${escapeHtml(formatSignedCurrency(amt, delta.currency))}${escapeHtml(pctPart)}</span>`);
      } else if (delta.by_currency && typeof delta.by_currency === 'object') {
        Object.keys(delta.by_currency).sort().forEach(curr => {
          const amt = Number(delta.by_currency[curr] || 0);
          const cls = amt < 0 ? ' negative' : (amt === 0 ? ' neutral' : '');
          pills.push(`<span class="nw-delta-pill${cls}">MoM ${escapeHtml(formatSignedCurrency(amt, curr))}</span>`);
        });
      }
    }
    if (delta && delta.house_added) {
      pills.push('<span class="kpi-sub">MoM includes the house you added this month</span>');
    }
    if (netWorthData.latest_savings_rate != null && Number.isFinite(Number(netWorthData.latest_savings_rate))) {
      const sr = Number(netWorthData.latest_savings_rate);
      const srCls = sr < 0 ? ' negative' : '';
      pills.push(`<span class="nw-delta-pill${srCls}">Savings Rate ${escapeHtml(sr.toFixed(1))}%</span>`);
    }
    if (!pills.length) {
      pills.push('<span class="kpi-sub">Record 2+ monthly check-ins for MoM delta</span>');
    }
    metaEl.innerHTML = pills.join('');
  }
}

function renderNetWorthTimelineChart() {
  const chartEl = document.getElementById('netWorthTimelineChart');
  const emptyEl = document.getElementById('netWorthTimelineEmpty');
  const estimatedEl = document.getElementById('netWorthEstimatedNote');
  if (!chartEl) return;

  const timeline = (netWorthData && Array.isArray(netWorthData.timeline)) ? netWorthData.timeline : [];
  if (estimatedEl) {
    const loans = [...new Set(timeline.flatMap(t => t.estimated_loans || []))];
    estimatedEl.style.display = loans.length ? 'block' : 'none';
    estimatedEl.textContent = `Months marked "est." use an estimated debt for: ${loans.join(', ')}. Add the missing UVA rates, and log past loan payments with "Subtract from the current balance" unchecked if the balance already includes them.`;
  }
  if (!timeline.length) {
    if (emptyEl) emptyEl.style.display = 'block';
    chartEl.style.display = 'none';
    return;
  }

  if (emptyEl) emptyEl.style.display = 'none';
  chartEl.style.display = 'block';

  if (typeof Plotly === 'undefined') return;

  const mode = netWorthData.mode || 'native';
  const targetCurr = netWorthData.currency || null;
  const months = timeline.map(t => t.estimated ? `${t.month} est.` : t.month);
  const srLabels = timeline.map(t => (t.savings_rate != null && Number.isFinite(Number(t.savings_rate))) ? `${Number(t.savings_rate).toFixed(1)}%` : '—');

  let traces = [];
  let layout = {};

  if (mode === 'converted' && targetCurr) {
    const liqY = timeline.map(t => Number((t.liquid_assets && t.liquid_assets.total) || 0));
    const invY = timeline.map(t => Number((t.investment_assets && t.investment_assets.total) || 0));
    const debtY = timeline.map(t => Number((t.total_debt && t.total_debt.total) || 0));
    const nwY = timeline.map(t => Number((t.net_worth && t.net_worth.total) || 0));

    traces = [
      {
        x: months,
        y: liqY,
        customdata: srLabels,
        name: 'Liquid Assets',
        type: 'bar',
        marker: { color: 'var(--chart-teal)', cornerradius: 3 },
        hovertemplate: `<b>%{x} · Liquid Assets</b><br>${targetCurr} %{y:,.2f}<br>Savings Rate: %{customdata}<extra></extra>`
      },
      {
        x: months,
        y: invY,
        customdata: srLabels,
        name: 'Investments',
        type: 'bar',
        marker: { color: 'var(--chart-sage)', cornerradius: 3 },
        hovertemplate: `<b>%{x} · Investments</b><br>${targetCurr} %{y:,.2f}<br>Savings Rate: %{customdata}<extra></extra>`
      },
      {
        x: months,
        y: debtY,
        customdata: srLabels,
        name: 'Total Debt',
        type: 'scatter',
        mode: 'lines+markers',
        line: { color: 'var(--color-danger)', width: 2, dash: 'dot' },
        marker: { size: 6, color: 'var(--color-danger)' },
        hovertemplate: `<b>%{x} · Total Debt</b><br>${targetCurr} %{y:,.2f}<br>Savings Rate: %{customdata}<extra></extra>`
      },
      {
        x: months,
        y: nwY,
        customdata: srLabels,
        name: 'Net Worth',
        type: 'scatter',
        mode: 'lines+markers',
        line: { color: 'var(--chart-navy)', width: 3 },
        marker: { size: 7, color: 'var(--chart-navy)' },
        hovertemplate: `<b>%{x} · Net Worth</b><br>${targetCurr} %{y:,.2f}<br>Savings Rate: %{customdata}<extra></extra>`
      }
    ];

    layout = {
      barmode: 'stack',
      margin: { l: 72, r: 20, t: 24, b: 36 },
      paper_bgcolor: 'rgba(0,0,0,0)',
      plot_bgcolor: 'rgba(0,0,0,0)',
      font: { family: 'Inter', size: 11, color: 'var(--color-text-primary)' },
      xaxis: { type: 'category', gridcolor: 'var(--color-border)' },
      yaxis: { gridcolor: 'var(--color-border)', tickprefix: `${targetCurr} ` },
      legend: { orientation: 'h', x: 0, y: 1.15 }
    };
  } else {
    const currSet = new Set();
    timeline.forEach(t => {
      const bc = (t.net_worth && t.net_worth.by_currency) || {};
      Object.keys(bc).forEach(c => currSet.add(c));
    });
    const hasArs = currSet.has('ARS');
    const hasUsd = currSet.has('USD');

    if (hasArs && hasUsd) {
      const arsY = timeline.map(t => {
        const bc = (t.net_worth && t.net_worth.by_currency) || {};
        return bc.ARS != null ? Number(bc.ARS) : null;
      });
      const usdY = timeline.map(t => {
        const bc = (t.net_worth && t.net_worth.by_currency) || {};
        return bc.USD != null ? Number(bc.USD) : null;
      });

      traces = [
        {
          x: months,
          y: arsY,
          customdata: srLabels,
          name: 'Net Worth (ARS)',
          type: 'scatter',
          mode: 'lines+markers',
          yaxis: 'y',
          line: { color: 'var(--chart-navy)', width: 3 },
          marker: { size: 7, color: 'var(--chart-navy)' },
          hovertemplate: '<b>%{x} (ARS)</b><br>ARS %{y:,.2f}<br>Savings Rate: %{customdata}<extra></extra>'
        },
        {
          x: months,
          y: usdY,
          customdata: srLabels,
          name: 'Net Worth (USD)',
          type: 'scatter',
          mode: 'lines+markers',
          yaxis: 'y2',
          line: { color: 'var(--chart-teal)', width: 3 },
          marker: { size: 7, color: 'var(--chart-teal)' },
          hovertemplate: '<b>%{x} (USD)</b><br>USD %{y:,.2f}<br>Savings Rate: %{customdata}<extra></extra>'
        }
      ];

      layout = {
        margin: { l: 74, r: 74, t: 24, b: 36 },
        paper_bgcolor: 'rgba(0,0,0,0)',
        plot_bgcolor: 'rgba(0,0,0,0)',
        font: { family: 'Inter', size: 11, color: 'var(--color-text-primary)' },
        xaxis: { type: 'category', gridcolor: 'var(--color-border)' },
        yaxis: {
          title: { text: 'ARS', font: { color: 'var(--chart-navy)', size: 11 } },
          gridcolor: 'var(--color-border)',
          tickprefix: 'ARS '
        },
        yaxis2: {
          title: { text: 'USD', font: { color: 'var(--chart-teal)', size: 11 } },
          overlaying: 'y',
          side: 'right',
          showgrid: false,
          tickprefix: 'USD '
        },
        legend: { orientation: 'h', x: 0, y: 1.15 }
      };
    } else {
      const singleCurr = Array.from(currSet)[0] || 'ARS';
      const liqY = timeline.map(t => Number(((t.liquid_assets && t.liquid_assets.by_currency) || {})[singleCurr] || 0));
      const invY = timeline.map(t => Number(((t.investment_assets && t.investment_assets.by_currency) || {})[singleCurr] || 0));
      const debtY = timeline.map(t => Number(((t.total_debt && t.total_debt.by_currency) || {})[singleCurr] || 0));
      const nwY = timeline.map(t => Number(((t.net_worth && t.net_worth.by_currency) || {})[singleCurr] || 0));

      traces = [
        {
          x: months,
          y: liqY,
          customdata: srLabels,
          name: `Liquid (${singleCurr})`,
          type: 'bar',
          marker: { color: 'var(--chart-teal)', cornerradius: 3 },
          hovertemplate: `<b>%{x} · Liquid</b><br>${singleCurr} %{y:,.2f}<br>Savings Rate: %{customdata}<extra></extra>`
        },
        {
          x: months,
          y: invY,
          customdata: srLabels,
          name: `Investments (${singleCurr})`,
          type: 'bar',
          marker: { color: 'var(--chart-sage)', cornerradius: 3 },
          hovertemplate: `<b>%{x} · Investments</b><br>${singleCurr} %{y:,.2f}<br>Savings Rate: %{customdata}<extra></extra>`
        },
        {
          x: months,
          y: debtY,
          customdata: srLabels,
          name: `Total Debt (${singleCurr})`,
          type: 'scatter',
          mode: 'lines+markers',
          line: { color: 'var(--color-danger)', width: 2, dash: 'dot' },
          marker: { size: 6, color: 'var(--color-danger)' },
          hovertemplate: `<b>%{x} · Debt</b><br>${singleCurr} %{y:,.2f}<br>Savings Rate: %{customdata}<extra></extra>`
        },
        {
          x: months,
          y: nwY,
          customdata: srLabels,
          name: `Net Worth (${singleCurr})`,
          type: 'scatter',
          mode: 'lines+markers',
          line: { color: 'var(--chart-navy)', width: 3 },
          marker: { size: 7, color: 'var(--chart-navy)' },
          hovertemplate: `<b>%{x} · Net Worth</b><br>${singleCurr} %{y:,.2f}<br>Savings Rate: %{customdata}<extra></extra>`
        }
      ];

      layout = {
        barmode: 'stack',
        margin: { l: 74, r: 20, t: 24, b: 36 },
        paper_bgcolor: 'rgba(0,0,0,0)',
        plot_bgcolor: 'rgba(0,0,0,0)',
        font: { family: 'Inter', size: 11, color: 'var(--color-text-primary)' },
        xaxis: { type: 'category', gridcolor: 'var(--color-border)' },
        yaxis: { gridcolor: 'var(--color-border)', tickprefix: `${singleCurr} ` },
        legend: { orientation: 'h', x: 0, y: 1.15 }
      };
    }
  }

  Plotly.react('netWorthTimelineChart', themedColors(traces), themedColors(layout), { displayModeBar: false, responsive: true });
}

function renderNetWorthAccountsList() {
  const container = document.getElementById('netWorthAccountsList');
  const countPill = document.getElementById('nwAccountsCountPill');
  if (!container) return;

  const accounts = (netWorthData && Array.isArray(netWorthData.accounts_latest)) ? netWorthData.accounts_latest : [];
  if (countPill) countPill.textContent = String(accounts.length);

  if (!accounts.length) {
    container.innerHTML = `
      <div class="budget-empty-note" style="grid-column: 1 / -1;">
        No active liquid or investment accounts yet. Click <b>+ Add Account</b> to register your bank accounts, wallets, brokers, or cash holdings.
      </div>`;
    return;
  }

  container.innerHTML = accounts.map(acct => {
    const acctId = parseInt(acct.account_id, 10);
    const assetClass = String(acct.asset_class || 'liquid').toLowerCase();
    const assetLabel = assetClass === 'investment' ? 'Investment' : 'Liquid';
    const bankMeta = [acct.bank, acct.account_type].filter(Boolean).join(' · ').toUpperCase();
    const snaps = Array.isArray(acct.latest_snapshots) ? acct.latest_snapshots : [];

    let snapsHtml = '';
    if (!snaps.length) {
      snapsHtml = '<div class="nw-snap-date">No snapshot yet</div>';
    } else {
      snapsHtml = snaps.map(s => `
        <div class="nw-snap-bal">${escapeHtml(formatSignedCurrencyClean(s.balance, s.currency))}</div>
        <div class="nw-snap-date">As of ${escapeHtml(s.as_of_date || '—')}</div>
      `).join('');
    }

    return `
      <article class="nw-account-card">
        <div class="nw-account-head">
          <div>
            <div class="nw-account-name">${escapeHtml(acct.name)}</div>
            <div class="nw-account-meta">${escapeHtml(bankMeta)} · ${escapeHtml(acct.currency || 'ARS')}</div>
          </div>
          <span class="asset-class-pill ${escapeHtml(assetClass)}">${escapeHtml(assetLabel)}</span>
        </div>
        <div class="nw-account-footer">
          <div class="nw-snap-lines">${snapsHtml}</div>
          <button type="button" class="btn-danger-ghost" data-acct-name="${escapeHtml(acct.name)}" onclick="deleteAccountItem(${acctId}, this.dataset.acctName, this)">Remove</button>
        </div>
      </article>`;
  }).join('');
}

async function deleteAccountItem(accountId, accountName, btnEl) {
  if (btnEl) btnEl.disabled = true;
  setAppStatus('loading', 'Removing account...');

  try {
    const res = await fetch(`/api/accounts/${accountId}`, { method: 'DELETE' });
    const data = await res.json();

    if (res.status === 409) {
      const shouldDeactivate = window.confirm(
        `${data.error || 'This account has linked transactions or snapshots.'}\n\nDeactivate "${accountName}" instead so historical records stay intact?`
      );
      if (!shouldDeactivate) {
        setAppStatus('idle', 'Ready');
        if (btnEl) btnEl.disabled = false;
        return;
      }
      const patchRes = await fetch(`/api/accounts/${accountId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ is_active: false })
      });
      const patchData = await patchRes.json();
      if (!patchRes.ok) {
        throw new Error(patchData.error || 'Failed to deactivate account.');
      }
      setAppStatus('success', 'Account deactivated');
      await fetchAndRenderNetWorth({ silent: true });
      return;
    }

    if (!res.ok) {
      throw new Error(data.error || 'Failed to remove account.');
    }

    setAppStatus('success', 'Account removed');
    await fetchAndRenderNetWorth({ silent: true });
  } catch (err) {
    setAppStatus('error', err.message || 'Account removal failed');
    if (btnEl) btnEl.disabled = false;
  }
}

// ---- Add Account Modal ----
function handleAccountTypeChange() {
  const typeSelect = document.getElementById('acctTypeSelect');
  const classSelect = document.getElementById('acctAssetClassSelect');
  if (!typeSelect || !classSelect) return;
  const val = typeSelect.value;
  if (val === 'broker' || val === 'crypto') {
    classSelect.value = 'investment';
  } else {
    classSelect.value = 'liquid';
  }
}

function openAccountModal() {
  const modal = document.getElementById('accountModal');
  if (!modal) return;
  document.getElementById('acctNameInput').value = '';
  document.getElementById('acctBankInput').value = '';
  document.getElementById('acctTypeSelect').value = 'checking';
  document.getElementById('acctAssetClassSelect').value = 'liquid';
  document.getElementById('acctCurrencySelect').value = 'ARS';
  const feedbackEl = document.getElementById('accountFormFeedback');
  if (feedbackEl) {
    clearTimeout(feedbackEl._hideTimer);
    feedbackEl.textContent = '';
    feedbackEl.classList.remove('visible', 'error');
  }
  modal.classList.add('open');
}

function closeAccountModal() {
  const modal = document.getElementById('accountModal');
  if (modal) modal.classList.remove('open');
}

function handleAccountModalBackdropClick(event) {
  if (event.target && event.target.id === 'accountModal') {
    closeAccountModal();
  }
}

async function handleSaveAccount(event) {
  event.preventDefault();
  const name = (document.getElementById('acctNameInput').value || '').trim();
  const bank = (document.getElementById('acctBankInput').value || '').trim();
  const accountType = document.getElementById('acctTypeSelect').value || 'checking';
  const assetClass = document.getElementById('acctAssetClassSelect').value || 'liquid';
  const currency = document.getElementById('acctCurrencySelect').value || 'ARS';
  const submitBtn = document.getElementById('saveAccountBtn');

  if (!name || !bank) {
    showInlineFeedback('accountFormFeedback', 'Account name and institution are required.', true);
    return;
  }

  submitBtn.disabled = true;
  setAppStatus('loading', 'Saving account...');

  try {
    const res = await fetch('/api/accounts', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name: name,
        bank: bank,
        account_type: accountType,
        asset_class: assetClass,
        currency: currency,
        is_active: true
      })
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to save account.');
    }

    showInlineFeedback('accountFormFeedback', `Added ${name}`, false);
    setAppStatus('success', 'Account added');
    await fetchAndRenderNetWorth({ silent: true });
    closeAccountModal();
  } catch (err) {
    showInlineFeedback('accountFormFeedback', err.message || 'Could not save account.', true);
    setAppStatus('error', 'Add account failed');
  } finally {
    submitBtn.disabled = false;
  }
}

// ---- 2-Minute Monthly Balance Check-In Modal ----
async function openCheckinModal() {
  const modal = document.getElementById('checkinModal');
  if (!modal) return;
  const dateInput = document.getElementById('checkinDateInput');
  if (dateInput) {
    dateInput.value = getTodayIsoDate();
  }
  if (!netWorthData) {
    await fetchAndRenderNetWorth({ silent: true });
  }
  renderCheckinFormRows();
  modal.classList.add('open');
  await loadRecentBalanceSnapshots();
}

function closeCheckinModal() {
  const modal = document.getElementById('checkinModal');
  if (modal) modal.classList.remove('open');
}

function handleCheckinModalBackdropClick(event) {
  if (event.target && event.target.id === 'checkinModal') {
    closeCheckinModal();
  }
}

function renderCheckinFormRows() {
  const container = document.getElementById('checkinRowsContainer');
  if (!container) return;

  const accounts = (netWorthData && Array.isArray(netWorthData.accounts_latest)) ? netWorthData.accounts_latest : [];
  if (!accounts.length) {
    container.innerHTML = `
      <div class="budget-empty-note">
        No active liquid or investment accounts yet. Click <b>+ Add Account</b> first to register your accounts.
      </div>`;
    return;
  }

  const rowDefs = [];
  accounts.forEach(acct => {
    const snaps = Array.isArray(acct.latest_snapshots) ? acct.latest_snapshots : [];
    if (snaps.length > 0) {
      snaps.forEach(s => {
        rowDefs.push({
          account_id: acct.account_id,
          name: acct.name,
          bank: acct.bank,
          asset_class: acct.asset_class,
          balance: s.balance != null ? String(s.balance) : '',
          currency: String(s.currency || 'ARS').toUpperCase(),
          note: s.note || ''
        });
      });
    } else {
      const defaultCurr = (acct.currency === 'USD') ? 'USD' : 'ARS';
      rowDefs.push({
        account_id: acct.account_id,
        name: acct.name,
        bank: acct.bank,
        asset_class: acct.asset_class,
        balance: '',
        currency: defaultCurr,
        note: ''
      });
    }
  });

  container.innerHTML = rowDefs.map((row, idx) => {
    const assetClass = String(row.asset_class || 'liquid').toLowerCase();
    const isUsd = row.currency === 'USD';
    return `
      <div class="checkin-row" data-account-id="${escapeHtml(row.account_id)}" data-row-idx="${idx}">
        <div>
          <div style="font-size: 12px; font-weight: 700; color: var(--color-primary);">${escapeHtml(row.name)}</div>
          <div style="font-size: 10px; color: var(--color-text-secondary);">${escapeHtml((row.bank || '').toUpperCase())} · ${escapeHtml(assetClass)}</div>
        </div>
        <input class="form-input checkin-balance-input" type="number" step="0.01" value="${escapeHtml(row.balance)}" placeholder="Balance..." aria-label="Balance for ${escapeHtml(row.name)}" />
        <select class="form-select checkin-currency-select" aria-label="Currency for ${escapeHtml(row.name)}">
          <option value="ARS"${!isUsd ? ' selected' : ''}>ARS</option>
          <option value="USD"${isUsd ? ' selected' : ''}>USD</option>
        </select>
        <input class="form-input checkin-note-input" type="text" value="${escapeHtml(row.note)}" placeholder="Optional note" aria-label="Note for ${escapeHtml(row.name)}" />
      </div>`;
  }).join('');
}

async function loadRecentBalanceSnapshots() {
  const tbody = document.getElementById('recentSnapshotsBody');
  try {
    const res = await fetch('/api/balance_snapshots?limit=20');
    if (res.ok) {
      const data = await res.json();
      recentSnapshotsList = Array.isArray(data.snapshots) ? data.snapshots : [];
    }
  } catch (err) {
    console.warn('Could not fetch /api/balance_snapshots:', err);
  }

  if (!tbody) return;
  if (!recentSnapshotsList.length) {
    tbody.innerHTML = '<tr><td colspan="5" style="text-align: center; color: var(--color-text-secondary); padding: 14px;">No balance snapshots recorded yet.</td></tr>';
    return;
  }

  tbody.innerHTML = recentSnapshotsList.map(s => {
    const snapId = parseInt(s.id, 10);
    return `
      <tr>
        <td style="font-variant-numeric: tabular-nums; font-weight: 600; white-space: nowrap;">${escapeHtml(s.as_of_date || '—')}</td>
        <td>
          <div style="font-weight: 600;">${escapeHtml(s.account_name || `Account #${s.account_id}`)}</div>
          <div style="font-size: 10px; color: var(--color-text-secondary);">${escapeHtml((s.bank || '').toUpperCase())} · ${escapeHtml(s.source || 'manual')}</div>
        </td>
        <td style="font-variant-numeric: tabular-nums; font-weight: 700; color: var(--color-primary); white-space: nowrap;">${escapeHtml(formatSignedCurrencyClean(s.balance, s.currency))}</td>
        <td style="color: var(--color-text-secondary);">${escapeHtml(s.note || '—')}</td>
        <td>
          <button type="button" class="btn-danger-ghost" onclick="deleteBalanceSnapshotItem(${snapId}, this)">Delete</button>
        </td>
      </tr>`;
  }).join('');
}

async function handleSaveCheckinBatch(event) {
  event.preventDefault();
  const asOfDate = (document.getElementById('checkinDateInput').value || '').trim();
  const submitBtn = document.getElementById('saveCheckinBtn');
  const rowEls = Array.from(document.querySelectorAll('#checkinRowsContainer .checkin-row'));

  if (!asOfDate) {
    showInlineFeedback('checkinFeedback', 'Snapshot date is required.', true);
    return;
  }

  const snapshots = [];
  for (const rowEl of rowEls) {
    const acctId = parseInt(rowEl.dataset.accountId, 10);
    const balRaw = (rowEl.querySelector('.checkin-balance-input').value || '').trim();
    if (balRaw === '') continue;
    const balVal = parseFloat(balRaw);
    if (!Number.isFinite(balVal)) {
      showInlineFeedback('checkinFeedback', 'All filled balances must be valid numbers.', true);
      return;
    }
    const currVal = rowEl.querySelector('.checkin-currency-select').value || 'ARS';
    const noteVal = (rowEl.querySelector('.checkin-note-input').value || '').trim();
    const snap = {
      account_id: acctId,
      balance: balVal,
      currency: currVal
    };
    if (noteVal) snap.note = noteVal;
    snapshots.push(snap);
  }

  if (!snapshots.length) {
    showInlineFeedback('checkinFeedback', 'Enter at least one account balance to save.', true);
    return;
  }

  submitBtn.disabled = true;
  setAppStatus('loading', 'Saving balance check-in...');

  try {
    const res = await fetch('/api/balance_snapshots', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        as_of_date: asOfDate,
        source: 'manual',
        snapshots: snapshots
      })
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to save balance check-in.');
    }

    const count = Array.isArray(data.snapshots) ? data.snapshots.length : snapshots.length;
    showInlineFeedback('checkinFeedback', `Saved ${count} balance ${count === 1 ? 'snapshot' : 'snapshots'}`, false);
    setAppStatus('success', 'Balance check-in saved');
    await Promise.all([
      fetchAndRenderNetWorth({ silent: true }),
      loadRecentBalanceSnapshots()
    ]);
  } catch (err) {
    showInlineFeedback('checkinFeedback', err.message || 'Check-in save failed.', true);
    setAppStatus('error', 'Check-in failed');
  } finally {
    submitBtn.disabled = false;
  }
}

async function deleteBalanceSnapshotItem(snapshotId, btnEl) {
  if (btnEl) btnEl.disabled = true;
  setAppStatus('loading', 'Deleting snapshot...');

  try {
    const res = await fetch(`/api/balance_snapshots/${snapshotId}`, { method: 'DELETE' });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to delete snapshot.');
    }

    showInlineFeedback('checkinFeedback', 'Snapshot deleted', false);
    setAppStatus('success', 'Snapshot deleted');
    await Promise.all([
      loadRecentBalanceSnapshots(),
      fetchAndRenderNetWorth({ silent: true })
    ]);
  } catch (err) {
    showInlineFeedback('checkinFeedback', err.message || 'Delete failed.', true);
    setAppStatus('error', 'Delete failed');
    if (btnEl) btnEl.disabled = false;
  }
}
