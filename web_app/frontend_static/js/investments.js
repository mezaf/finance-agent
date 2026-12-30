// js/investments.js — Investments & Two-Tier Wealth Portfolio (INT-008)

const INVESTMENT_VEHICLE_LABELS = {
  stock: 'Stocks & CEDEARs',
  bond: 'Bonds & ONs',
  fund_deposit: 'Funds & Plazo Fijo',
  retirement: 'Offshore Retirement',
  real_estate: 'House / Real Estate'
};

const INVESTMENT_VEHICLE_COLORS = {
  stock: 'var(--chart-navy)',
  bond: 'var(--chart-teal)',
  fund_deposit: 'var(--chart-sage)',
  retirement: 'var(--chart-green)',
  real_estate: 'var(--chart-amber)'
};

const INVESTMENT_LIQUIDITY_LABELS = {
  market_liquid: 'Market Liquid',
  long_term_locked: 'Long-Term Locked',
  illiquid_equity: 'Illiquid Equity'
};

const INVESTMENT_EVENT_LABELS = {
  contribution: 'Contribution',
  withdrawal: 'Withdrawal',
  dividend_coupon: 'Dividend / Coupon',
  valuation: 'Valuation',
  capex: 'Capex',
  fee: 'Fee'
};

function formatVehicleLabel(vtype) {
  return INVESTMENT_VEHICLE_LABELS[vtype] || String(vtype || 'Investment').replace(/_/g, ' ');
}

function formatInvestmentEventLabel(evType) {
  return INVESTMENT_EVENT_LABELS[evType] || String(evType || 'Event').replace(/_/g, ' ');
}

function formatLiquidityLabel(tier) {
  return INVESTMENT_LIQUIDITY_LABELS[tier] || String(tier || '').replace(/_/g, ' ');
}

// ==========================================================================
// TWO-TIER NET WORTH SCOPE TOGGLE (Synced across Investments & Net Worth)
// ==========================================================================
function updateNetWorthScopeUI() {
  const isTotal = (netWorthScope || 'total') === 'total';
  const pairs = [
    ['invScopeTotalBtn', isTotal],
    ['invScopeLiquidBtn', !isTotal],
    ['nwScopeTotalBtn', isTotal],
    ['nwScopeLiquidBtn', !isTotal]
  ];
  pairs.forEach(([id, active]) => {
    const btn = document.getElementById(id);
    if (!btn) return;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-pressed', active ? 'true' : 'false');
  });
}

function setNetWorthScope(scope) {
  const normalized = scope === 'liquid' ? 'liquid' : 'total';
  if (netWorthScope === normalized) return;
  netWorthScope = normalized;
  updateNetWorthScopeUI();

  if (activeView === 'investments') {
    fetchAndRenderInvestments();
    if (netWorthData) fetchAndRenderNetWorth({ silent: true });
  } else if (activeView === 'debt') {
    fetchAndRenderNetWorth();
    if (investmentsSummary) fetchAndRenderInvestments({ silent: true });
  } else {
    fetchAndRenderInvestments({ silent: true });
    fetchAndRenderNetWorth({ silent: true });
  }
}

// ==========================================================================
// DATA FETCH & MASTER RENDERER
// ==========================================================================
async function fetchAndRenderInvestments(options = {}) {
  const silent = Boolean(options.silent);
  if (!silent) {
    setAppStatus('loading', 'Loading investments portfolio...');
  }

  const params = new URLSearchParams();
  params.append('scope', netWorthScope || 'total');
  if (activeMonthFilter) params.append('month', activeMonthFilter);
  if (activeConvertTo) params.append('convert_to', activeConvertTo);

  try {
    const res = await fetch(`/api/investments/summary?${params.toString()}`);
    if (res.ok) {
      investmentsSummary = await res.json();
      if (Array.isArray(investmentsSummary.holdings)) {
        activeInvestmentsList = investmentsSummary.holdings;
      }
      renderInvestmentsView();
      if (!silent) {
        setAppStatus('idle', 'Ready');
      }
    } else if (!silent) {
      setAppStatus('error', 'Failed to load investments');
    }
  } catch (err) {
    console.warn('Could not fetch /api/investments/summary:', err);
    renderInvestmentsView();
    if (!silent) {
      setAppStatus('error', 'Investments load failed');
    }
  }
}

function renderInvestmentsView() {
  updateNetWorthScopeUI();
  renderInvestmentsKpis();
  renderInvestmentsAllocation();
  renderOngoingInvestmentPlans();
  renderInvestmentsHoldings();
  renderInvestmentEventsLedger();
}

// ==========================================================================
// KPI STRIP
// ==========================================================================
function renderInvestmentsKpis() {
  const valLabelEl = document.getElementById('invKpiValueLabel');
  const valEl = document.getElementById('invKpiValue');
  const valSubEl = document.getElementById('invKpiValueSub');
  const retEl = document.getElementById('invKpiReturn');
  const retSubEl = document.getElementById('invKpiReturnSub');
  const monthlyValEl = document.getElementById('invKpiMonthlyValue');
  const monthlyBarEl = document.getElementById('invKpiMonthlyBar');
  const monthlyPctEl = document.getElementById('invKpiMonthlyPct');
  const monthlySubEl = document.getElementById('invKpiMonthlySub');
  const passiveEl = document.getElementById('invKpiPassiveValue');
  const exposureEl = document.getElementById('invKpiExposurePills');

  if (!investmentsSummary) {
    if (valEl) valEl.innerHTML = '<div class="kpi-value">USD 0.00</div>';
    if (retEl) retEl.innerHTML = '<div class="kpi-value">USD 0.00</div>';
    if (monthlyValEl) monthlyValEl.innerHTML = '<div class="kpi-value">—</div>';
    if (passiveEl) passiveEl.innerHTML = '<div class="kpi-value">USD 0.00</div>';
    return;
  }

  const s = investmentsSummary;
  const isTotalScope = (s.scope || netWorthScope) === 'total';
  const isConverted = s.mode === 'converted' && Boolean(s.currency);

  // KPI 1: Portfolio & Net Equity
  if (valLabelEl) {
    valLabelEl.textContent = isTotalScope ? 'Total Portfolio & Net Equity' : 'Liquid & Marketable Investments';
  }
  if (valEl) {
    valEl.innerHTML = renderSignedSummaryKpiHtml(s.portfolio_net_value, true);
  }
  if (valSubEl) {
    if (!isTotalScope) {
      valSubEl.textContent = 'Excludes House Equity & Locked Retirement';
    } else {
      const mortText = formatCurrencySummaryInline(s.linked_mortgage_debt, '');
      valSubEl.textContent = mortText
        ? `Net of linked mortgage (${mortText})`
        : `${(s.holdings || []).length} active holdings · ${s.month || ''}`;
    }
  }

  // KPI 2: Total Return vs Net Cost Basis
  if (retEl) {
    retEl.innerHTML = renderSignedSummaryKpiHtml(s.total_return, true);
    const totalRet = s.total_return || {};
    if (isConverted && totalRet.total != null) {
      const firstVal = retEl.querySelector('.kpi-value');
      if (firstVal) {
        firstVal.classList.toggle('positive', Number(totalRet.total) > 0);
        firstVal.classList.toggle('negative', Number(totalRet.total) < 0);
      }
    }
  }
  if (retSubEl) {
    const cbText = formatCurrencySummaryInline(s.cost_basis, 'USD 0.00');
    const yldText = formatCurrencySummaryInline(s.realized_yield_total, '');
    retSubEl.textContent = yldText && yldText !== 'ARS 0.00'
      ? `Cost Basis: ${cbText} · Yield: ${yldText}`
      : `vs. Net Cost Basis (${cbText})`;
  }

  // KPI 3: Ongoing Monthly (20% Target)
  const ongoing = s.ongoing_plans || {};
  const fundedCount = Number(ongoing.funded_count || 0);
  const totalPlans = Number(ongoing.total_plans || 0);
  const fundedMap = ongoing.funded_by_currency || {};
  const schedMap = ongoing.scheduled_by_currency || {};
  const budget20 = Array.isArray(ongoing.budget_20_pct) ? ongoing.budget_20_pct : [];

  let pct = 0;
  let monthlyMainHtml = '<div class="kpi-value">No recurring plans</div>';
  let monthlySubText = 'Add a recurring monthly target on any holding';

  if (budget20.length > 0 && budget20[0].pct_used != null && Number.isFinite(Number(budget20[0].pct_used))) {
    const b = budget20[0];
    pct = Math.max(0, Math.min(100, Math.round(Number(b.pct_used))));
    const bCurr = b.currency || 'ARS';
    monthlyMainHtml = `<div class="kpi-value">${escapeHtml(formatCurrencyScalar(b.actual || 0, bCurr))}</div>`;
    monthlySubText = b.target != null
      ? `of ${formatCurrencyScalar(b.target, bCurr)} 20% target · ${fundedCount}/${totalPlans} plans funded`
      : `${fundedCount}/${totalPlans} plans funded (${s.month || ''})`;
  } else if (totalPlans > 0) {
    const currs = Object.keys(schedMap).sort();
    monthlyMainHtml = currs.map((curr, idx) => {
      const cls = idx === 0 ? 'kpi-value' : 'kpi-value secondary-line';
      return `<div class="${cls}">${escapeHtml(formatCurrencyScalar(fundedMap[curr] || 0, curr))} / ${escapeHtml(formatCurrencyScalar(schedMap[curr] || 0, curr))}</div>`;
    }).join('');
    if (currs.length === 1 && Number(schedMap[currs[0]]) > 0) {
      pct = Math.max(0, Math.min(100, Math.round((Number(fundedMap[currs[0]] || 0) / Number(schedMap[currs[0]])) * 100)));
    } else {
      pct = Math.round((fundedCount / totalPlans) * 100);
    }
    const pending = totalPlans - fundedCount;
    monthlySubText = pending === 0
      ? `All ${totalPlans} recurring plans funded (${s.month || ''})`
      : `${pending} of ${totalPlans} recurring plan(s) pending for ${s.month || ''}`;
  }

  if (monthlyValEl) monthlyValEl.innerHTML = monthlyMainHtml;
  if (monthlyPctEl) monthlyPctEl.textContent = `${pct}%`;
  if (monthlyBarEl) monthlyBarEl.style.width = `${pct}%`;
  if (monthlySubEl) monthlySubEl.textContent = monthlySubText;

  // KPI 4: Est. Annual Passive Income & Exposure Pills
  if (passiveEl) {
    passiveEl.innerHTML = renderSignedSummaryKpiHtml(s.estimated_annual_passive_income, false);
  }
  if (exposureEl) {
    const pills = [];
    const byJur = s.by_jurisdiction || {};
    const byCurr = s.by_currency || {};
    if (isConverted && s.portfolio_net_value && Number(s.portfolio_net_value.total) > 0) {
      const totalVal = Number(s.portfolio_net_value.total);
      const offVal = Number((byJur.offshore && byJur.offshore.total) || 0);
      const usdVal = Number((byCurr.USD && byCurr.USD.total) || 0);
      const offPct = Math.max(0, Math.min(100, Math.round((offVal / totalVal) * 100)));
      const usdPct = Math.max(0, Math.min(100, Math.round((usdVal / totalVal) * 100)));
      pills.push(`<span class="rule-pill">Offshore ${offPct}%</span>`);
      pills.push(`<span class="rule-pill merchant">USD ${usdPct}%</span>`);
    } else {
      if (byJur.offshore) {
        pills.push(`<span class="rule-pill">Offshore: ${escapeHtml(formatCurrencySummaryInline(byJur.offshore, '0'))}</span>`);
      }
      if (byJur.onshore) {
        pills.push(`<span class="rule-pill merchant">Onshore: ${escapeHtml(formatCurrencySummaryInline(byJur.onshore, '0'))}</span>`);
      }
      if (!pills.length) {
        pills.push('<span class="kpi-sub">Add holdings to inspect exposure</span>');
      }
    }
    exposureEl.innerHTML = pills.join('');
  }
}

// ==========================================================================
// ALLOCATION, LIQUIDITY & JURISDICTION CARD
// ==========================================================================
function extractSummaryScalarForBar(summaryObj, preferredCurrency) {
  if (!summaryObj || typeof summaryObj !== 'object') return 0;
  if (summaryObj.total != null && Number.isFinite(Number(summaryObj.total))) {
    return Math.max(0, Number(summaryObj.total));
  }
  const byCurr = summaryObj.by_currency || {};
  if (preferredCurrency && byCurr[preferredCurrency] != null) {
    return Math.max(0, Number(byCurr[preferredCurrency]));
  }
  return 0;
}

function renderInvestmentsAllocation() {
  const barEl = document.getElementById('invAllocStackedBar');
  const rowsEl = document.getElementById('invAllocBreakdown');
  const jurBarEl = document.getElementById('invJurisdictionBar');
  const jurLabelEl = document.getElementById('invJurisdictionLabel');
  if (!barEl || !rowsEl) return;

  if (!investmentsSummary || !(investmentsSummary.holdings || []).length) {
    barEl.innerHTML = '';
    rowsEl.innerHTML = '<div class="budget-empty-note">Add your first holding to visualize asset allocation, liquidity tiers, and custody split.</div>';
    if (jurBarEl) jurBarEl.innerHTML = '';
    if (jurLabelEl) jurLabelEl.textContent = '—';
    return;
  }

  const s = investmentsSummary;
  const isConverted = s.mode === 'converted' && Boolean(s.currency);
  const byVehicle = s.by_vehicle || {};
  const vehicleOrder = ['stock', 'bond', 'fund_deposit', 'retirement', 'real_estate'];
  const activeVehicles = vehicleOrder.filter(v => byVehicle[v]);

  // Determine whether we can draw proportional bar widths cleanly without client FX math (INV-04)
  const nativeCurrencies = Object.keys((s.portfolio_net_value && s.portfolio_net_value.by_currency) || {});
  const canComputeExactShares = isConverted || nativeCurrencies.length === 1;
  const singleCurr = !isConverted && nativeCurrencies.length === 1 ? nativeCurrencies[0] : null;

  let denom = 0;
  if (canComputeExactShares) {
    denom = activeVehicles.reduce((acc, v) => acc + extractSummaryScalarForBar(byVehicle[v], singleCurr), 0);
  }

  if (canComputeExactShares && denom > 0) {
    barEl.innerHTML = activeVehicles.map(v => {
      const val = extractSummaryScalarForBar(byVehicle[v], singleCurr);
      const widthPct = (val / denom) * 100;
      const color = INVESTMENT_VEHICLE_COLORS[v] || 'var(--chart-stone)';
      return `<div style="width: ${widthPct.toFixed(2)}%; background-color: ${color};" title="${escapeHtml(formatVehicleLabel(v))}: ${widthPct.toFixed(1)}%"></div>`;
    }).join('');
  } else {
    barEl.innerHTML = '<div style="width: 100%; background-color: var(--color-track);" title="Switch currency toggle to USD or ARS for unified allocation shares"></div>';
  }

  rowsEl.innerHTML = activeVehicles.map(v => {
    const color = INVESTMENT_VEHICLE_COLORS[v] || 'var(--chart-stone)';
    const displayVal = formatCurrencySummaryInline(byVehicle[v], 'USD 0.00');
    let shareBadge = '';
    if (canComputeExactShares && denom > 0) {
      const sharePct = (extractSummaryScalarForBar(byVehicle[v], singleCurr) / denom) * 100;
      shareBadge = `<span class="section-count-pill">${sharePct.toFixed(1)}%</span>`;
    }
    return `
      <div class="inv-alloc-row">
        <div class="inv-alloc-name">
          <span class="cat-dot" style="background-color: ${color};"></span>
          <span>${escapeHtml(formatVehicleLabel(v))}</span>
        </div>
        <div class="inv-alloc-vals">
          <span style="font-weight: 700; color: var(--color-primary);">${escapeHtml(displayVal)}</span>
          ${shareBadge}
        </div>
      </div>`;
  }).join('');

  // Jurisdiction Bar
  if (jurBarEl && jurLabelEl) {
    const byJur = s.by_jurisdiction || {};
    const offInline = byJur.offshore ? formatCurrencySummaryInline(byJur.offshore, '0') : '0';
    const onInline = byJur.onshore ? formatCurrencySummaryInline(byJur.onshore, '0') : '0';

    if (canComputeExactShares) {
      const offNum = extractSummaryScalarForBar(byJur.offshore, singleCurr);
      const onNum = extractSummaryScalarForBar(byJur.onshore, singleCurr);
      const jurTot = offNum + onNum;
      const offPct = jurTot > 0 ? Math.round((offNum / jurTot) * 100) : 0;
      const onPct = jurTot > 0 ? (100 - offPct) : 0;
      jurBarEl.innerHTML = `
        <div style="width: ${offPct}%; background-color: var(--chart-navy);" title="Offshore ${offPct}%"></div>
        <div style="width: ${onPct}%; background-color: var(--chart-teal);" title="Onshore ${onPct}%"></div>`;
      jurLabelEl.textContent = `Offshore ${offPct}% · Onshore ${onPct}%`;
    } else {
      jurBarEl.innerHTML = '<div style="width: 100%; background-color: var(--color-track);"></div>';
      jurLabelEl.textContent = `Offshore: ${offInline} · Onshore: ${onInline}`;
    }
  }
}

// ==========================================================================
// ONGOING MONTHLY INVESTMENT PLANS
// ==========================================================================
function renderOngoingInvestmentPlans() {
  const listEl = document.getElementById('invRecurringPlansList');
  const pillEl = document.getElementById('invPlansProgressPill');
  if (!listEl) return;

  const ongoing = (investmentsSummary && investmentsSummary.ongoing_plans) || {};
  const plans = Array.isArray(ongoing.plans) ? ongoing.plans : [];
  const fundedCount = Number(ongoing.funded_count || 0);
  const totalPlans = Number(ongoing.total_plans || plans.length);

  if (pillEl) {
    pillEl.textContent = `${fundedCount} / ${totalPlans} funded`;
  }

  if (!plans.length) {
    listEl.innerHTML = `
      <div class="budget-empty-note">
        No recurring monthly plans configured yet. Add a recurring monthly target to any Stock, Bond, or Retirement holding to track DCA discipline.
      </div>`;
    return;
  }

  listEl.innerHTML = plans.map(p => {
    const invId = Number(p.investment_id);
    const isFunded = Boolean(p.is_funded_this_month);
    const badgeCls = isFunded ? 'on_track' : 'watch';
    const badgeText = isFunded ? 'Funded' : 'Pending';
    const streakHtml = p.streak_months > 0
      ? `<span class="rule-pill merchant">${escapeHtml(p.streak_months)}m streak</span>`
      : '';
    const feeHtml = p.fee_drag_alert
      ? `<span class="uva-alert-pill" title="Annual fee > 1.25%">Fee ${escapeHtml(Number(p.annual_fee_pct).toFixed(2))}%/yr</span>`
      : '';

    return `
      <div class="inv-plan-row">
        <div>
          <div style="font-size: 13px; font-weight: 700; color: var(--color-primary);">${escapeHtml(p.name)}</div>
          <div style="font-size: 11px; color: var(--color-text-secondary); margin-top: 2px; display: flex; flex-wrap: wrap; gap: 6px; align-items: center;">
            <span>${escapeHtml(formatCurrencyScalar(p.funded_this_month || 0, p.currency))} / ${escapeHtml(formatCurrencyScalar(p.recurring_target_amount || 0, p.currency))}</span>
            <span>· YTD: ${escapeHtml(formatCurrencyScalar(p.ytd_contributions || 0, p.currency))}</span>
            ${streakHtml}
            ${feeHtml}
          </div>
        </div>
        <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
          <span class="burn-badge ${badgeCls}">${badgeText}</span>
          <button type="button" class="btn-xs resolve" onclick="openInvestmentEventModal(${invId}, 'contribution', ${Number(p.recurring_target_amount || 0)})">Log Now</button>
        </div>
      </div>`;
  }).join('');
}

// ==========================================================================
// ASSET FILTER STRIP & VEHICLE TABLES / CARDS
// ==========================================================================
function setInvestmentsFilter(filterKey) {
  investmentsFilter = filterKey || 'all';
  const buttons = document.querySelectorAll('#invFilterStrip .leak-filter-btn');
  buttons.forEach(btn => {
    const active = btn.dataset.invFilter === investmentsFilter;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-pressed', active ? 'true' : 'false');
  });
  renderInvestmentsHoldings();
}

function renderInvestmentsHoldings() {
  const holdings = (investmentsSummary && Array.isArray(investmentsSummary.holdings))
    ? investmentsSummary.holdings
    : [];

  const stocks = holdings.filter(h => h.vehicle_type === 'stock');
  const bonds = holdings.filter(h => h.vehicle_type === 'bond' || h.vehicle_type === 'fund_deposit');
  const retirement = holdings.filter(h => h.vehicle_type === 'retirement');
  const realEstate = holdings.filter(h => h.vehicle_type === 'real_estate');

  const secStock = document.getElementById('invSecStock');
  const secBond = document.getElementById('invSecBond');
  const secRet = document.getElementById('invSecRetirement');
  const secRE = document.getElementById('invSecRealEstate');

  const f = investmentsFilter || 'all';
  if (secStock) secStock.style.display = (f === 'all' || f === 'stock') ? 'flex' : 'none';
  if (secBond) secBond.style.display = (f === 'all' || f === 'bond') ? 'flex' : 'none';
  if (secRet) secRet.style.display = (f === 'all' || f === 'retirement') ? 'flex' : 'none';
  if (secRE) secRE.style.display = (f === 'all' || f === 'real_estate') ? 'flex' : 'none';

  renderStocksTable(stocks);
  renderBondsTable(bonds);
  renderRetirementCards(retirement);
  renderRealEstateCards(realEstate);
}

function renderHoldingPnlCell(h) {
  const pnl = Number(h.unrealized_pnl || 0);
  const pct = h.unrealized_pnl_pct;
  const color = pnl > 0 ? 'var(--color-secondary)' : (pnl < 0 ? 'var(--color-danger)' : 'var(--color-text-secondary)');
  const pctStr = (pct != null && Number.isFinite(Number(pct))) ? ` (${formatSignedPct(pct)})` : '';
  return `<div style="font-weight: 700; color: ${color}; font-variant-numeric: tabular-nums;">${escapeHtml(formatSignedCurrency(pnl, h.currency))}${escapeHtml(pctStr)}</div>`;
}

function renderHoldingValueCell(h) {
  const showConv = h.converted_currency && h.converted_current_value != null && h.converted_currency !== h.currency;
  return `
    <div style="font-weight: 700; color: var(--color-primary); font-variant-numeric: tabular-nums;">${escapeHtml(formatCurrencyScalar(h.current_value, h.currency))}</div>
    ${showConv ? `<div style="font-size: 10px; color: var(--color-secondary); font-variant-numeric: tabular-nums;">≈ ${escapeHtml(formatCurrencyScalar(h.converted_current_value, h.converted_currency))}</div>` : ''}`;
}

function renderHoldingActionsCell(invId) {
  return `
    <div style="display: inline-flex; align-items: center; gap: 5px; justify-content: flex-end;">
      <button type="button" class="btn-xs resolve" onclick="openInvestmentEventModal(${invId})">Event</button>
      <button type="button" class="btn-xs" onclick="openInvestmentModal(${invId})">Edit</button>
      <button type="button" class="btn-danger-ghost" style="padding: 3px 7px; font-size: 10px;" onclick="deleteInvestmentHolding(${invId}, this)">Delete</button>
    </div>`;
}

function renderStocksTable(stocks) {
  const tbody = document.getElementById('invStocksBody');
  const totalEl = document.getElementById('invStockSectionTotal');
  if (totalEl) {
    const bv = investmentsSummary && investmentsSummary.by_vehicle && investmentsSummary.by_vehicle.stock;
    totalEl.textContent = bv ? formatCurrencySummaryInline(bv, 'USD 0.00') : '0 holdings';
  }
  if (!tbody) return;

  if (!stocks.length) {
    tbody.innerHTML = '<tr><td colspan="7" style="text-align: center; color: var(--color-text-secondary); padding: 16px;">No stocks, ETFs, or CEDEARs tracked yet.</td></tr>';
    return;
  }

  tbody.innerHTML = stocks.map(h => {
    const id = Number(h.id);
    const tickerPart = h.ticker ? `<span class="rule-pill" style="margin-right: 5px;">${escapeHtml(h.ticker)}</span>` : '';
    const qtyText = h.quantity != null ? formatRateNumber(h.quantity) : '—';
    return `
      <tr>
        <td>
          <div style="font-weight: 700; color: var(--color-primary);">${tickerPart}${escapeHtml(h.name)}</div>
          <div style="font-size: 10px; color: var(--color-text-secondary); margin-top: 2px;">${escapeHtml(h.jurisdiction || 'onshore')} · ${escapeHtml(h.currency)}</div>
        </td>
        <td>${escapeHtml(h.custodian || '—')}</td>
        <td style="font-variant-numeric: tabular-nums;">${escapeHtml(qtyText)}</td>
        <td style="font-variant-numeric: tabular-nums;">${escapeHtml(formatCurrencyScalar(h.cost_basis, h.currency))}</td>
        <td>${renderHoldingValueCell(h)}</td>
        <td>${renderHoldingPnlCell(h)}</td>
        <td style="text-align: right; white-space: nowrap;">${renderHoldingActionsCell(id)}</td>
      </tr>`;
  }).join('');
}

function renderBondsTable(bonds) {
  const tbody = document.getElementById('invBondsBody');
  const totalEl = document.getElementById('invBondSectionTotal');
  if (totalEl) {
    const bv = investmentsSummary && investmentsSummary.by_vehicle && investmentsSummary.by_vehicle.bond;
    totalEl.textContent = bv ? formatCurrencySummaryInline(bv, 'USD 0.00') : `${bonds.length} holdings`;
  }
  if (!tbody) return;

  if (!bonds.length) {
    tbody.innerHTML = '<tr><td colspan="8" style="text-align: center; color: var(--color-text-secondary); padding: 16px;">No bonds, corporate ONs, treasuries, or funds tracked yet.</td></tr>';
    return;
  }

  tbody.innerHTML = bonds.map(h => {
    const id = Number(h.id);
    const tickerPart = h.ticker ? `<span class="rule-pill" style="margin-right: 5px;">${escapeHtml(h.ticker)}</span>` : '';
    const vTag = h.vehicle_type === 'fund_deposit' ? ' · Fund/Deposit' : '';
    const qtyText = h.quantity != null ? formatRateNumber(h.quantity) : '—';
    const couponText = h.coupon_rate_pct != null ? `${Number(h.coupon_rate_pct).toFixed(2)}%` : '—';
    const matParts = [];
    if (h.maturity_date) matParts.push(`Mat: ${h.maturity_date}`);
    if (h.next_payout_date) matParts.push(`Next: ${h.next_payout_date}`);
    const matHtml = matParts.length ? escapeHtml(matParts.join(' · ')) : '—';

    return `
      <tr>
        <td>
          <div style="font-weight: 700; color: var(--color-primary);">${tickerPart}${escapeHtml(h.name)}</div>
          <div style="font-size: 10px; color: var(--color-text-secondary); margin-top: 2px;">${escapeHtml(h.jurisdiction || 'onshore')} · ${escapeHtml(h.currency)}${escapeHtml(vTag)}</div>
        </td>
        <td>${escapeHtml(h.custodian || '—')}</td>
        <td style="font-variant-numeric: tabular-nums;">${escapeHtml(qtyText)}</td>
        <td style="font-variant-numeric: tabular-nums; font-weight: 600;">${escapeHtml(couponText)}</td>
        <td style="font-variant-numeric: tabular-nums; font-size: 11px;">${matHtml}</td>
        <td style="font-variant-numeric: tabular-nums;">${escapeHtml(formatCurrencyScalar(h.cost_basis, h.currency))}</td>
        <td>${renderHoldingValueCell(h)}</td>
        <td style="text-align: right; white-space: nowrap;">
          ${renderHoldingPnlCell(h)}
          <div style="margin-top: 5px;">${renderHoldingActionsCell(id)}</div>
        </td>
      </tr>`;
  }).join('');
}

function renderRetirementCards(plans) {
  const container = document.getElementById('invRetirementCards');
  if (!container) return;

  if (!plans.length) {
    const note = (netWorthScope === 'liquid')
      ? 'Hidden in "Liquid & Marketable Only" scope. Switch to Total Wealth to view locked retirement plans.'
      : 'No offshore retirement plans tracked yet. Click + Add Holding and choose Retirement.';
    container.innerHTML = `<div class="budget-empty-note" style="grid-column: 1 / -1;">${escapeHtml(note)}</div>`;
    return;
  }

  container.innerHTML = plans.map(h => {
    const id = Number(h.id);
    const unlockYear = h.unlock_date ? String(h.unlock_date).slice(0, 4) : '—';
    const feePct = h.annual_fee_pct != null ? Number(h.annual_fee_pct) : null;
    const isFeeAlert = Boolean(h.fee_drag_alert);
    const feeBadge = isFeeAlert
      ? `<span class="uva-alert-pill" title="Annual fee exceeds 1.25%/yr">Fee Drag: ${escapeHtml(feePct.toFixed(2))}%/yr</span>`
      : (feePct != null ? `<span class="rule-pill">Fee ${escapeHtml(feePct.toFixed(2))}%/yr</span>` : '');
    const pnlPctText = h.unrealized_pnl_pct != null ? formatSignedPct(h.unrealized_pnl_pct) : '—';

    return `
      <article class="uva-loan-card${isFeeAlert ? ' leakage-alert' : ''}">
        <div class="uva-card-head">
          <div>
            <div class="uva-loan-title">${escapeHtml(h.name)}</div>
            <div class="uva-loan-lender">${escapeHtml(h.custodian || 'Custodian')} · ${escapeHtml(h.jurisdiction || 'offshore')} · Unlock ${escapeHtml(unlockYear)}</div>
          </div>
          <div class="uva-badges-row">
            <span class="rule-pill merchant">${escapeHtml(formatLiquidityLabel(h.liquidity_tier))}</span>
            ${feeBadge}
          </div>
        </div>

        <div class="uva-metrics-grid">
          <div class="uva-metric-tile">
            <div class="uva-metric-label">Cumulative Contributed</div>
            <div class="uva-metric-val">${escapeHtml(formatCurrencyScalar(h.cost_basis, h.currency))}</div>
            <div class="uva-metric-sub">YTD funded: ${escapeHtml(formatCurrencyScalar(h.ytd_contributions || 0, h.currency))}</div>
          </div>
          <div class="uva-metric-tile">
            <div class="uva-metric-label">Current Value</div>
            <div class="uva-metric-val">${escapeHtml(formatCurrencyScalar(h.current_value, h.currency))}</div>
            <div class="uva-metric-sub">Compounding: ${escapeHtml(pnlPctText)} (${escapeHtml(formatSignedCurrency(h.unrealized_pnl || 0, h.currency))})</div>
          </div>
        </div>

        <div class="loan-actions-bar">
          <button type="button" class="btn-teal" onclick="openInvestmentEventModal(${id}, 'contribution', ${Number(h.recurring_target_amount || 0)})">Log Contribution</button>
          <button type="button" class="btn-secondary" onclick="openInvestmentModal(${id})">Edit</button>
          <button type="button" class="btn-danger-ghost" onclick="deleteInvestmentHolding(${id}, this)">Delete</button>
        </div>
      </article>`;
  }).join('');
}

function renderRealEstateCards(properties) {
  const container = document.getElementById('invRealEstateCards');
  if (!container) return;

  if (!properties.length) {
    const note = (netWorthScope === 'liquid')
      ? 'Hidden in "Liquid & Marketable Only" scope. Switch to Total Wealth to view House / Real Estate equity.'
      : 'No house or real estate tracked yet. Click + Add House to enter it with its mortgage.';
    container.innerHTML = `<div class="budget-empty-note" style="grid-column: 1 / -1;">${escapeHtml(note)}</div>`;
    return;
  }

  container.innerHTML = properties.map(h => {
    const id = Number(h.id);
    const ld = h.linked_debt || null;
    const eqPct = (h.equity_pct != null && Number.isFinite(Number(h.equity_pct))) ? Math.max(0, Math.min(100, Number(h.equity_pct))) : null;
    const ltvPct = (h.ltv_pct != null && Number.isFinite(Number(h.ltv_pct))) ? Math.max(0, Math.min(100, Number(h.ltv_pct))) : null;

    let debtText = 'No mortgage';
    let debtSub = '';
    if (ld) {
      if (ld.uva_missing) {
        debtText = 'Add UVA Rate';
        debtSub = `${ld.name} (${formatRateNumber(ld.principal_remaining)} UVA)`;
      } else if (ld.debt_fx_missing) {
        debtText = formatCurrencyScalar(ld.native_amount, ld.native_currency);
        debtSub = `${ld.name} — Add MEP FX rate to convert to ${h.currency}`;
      } else if (ld.amount_in_holding_currency != null) {
        debtText = formatCurrencyScalar(ld.amount_in_holding_currency, h.currency);
        debtSub = ld.is_uva_indexed
          ? `${ld.name} (${formatRateNumber(ld.principal_remaining)} UVA)`
          : `${ld.name} (${ld.lender})`;
      }
    }

    const eqBarHtml = (eqPct != null && ltvPct != null)
      ? `
        <div class="inv-equity-bridge">
          <div style="display: flex; justify-content: space-between; font-size: 11px; margin-bottom: 5px; font-variant-numeric: tabular-nums;">
            <span style="color: var(--color-secondary); font-weight: 700;">Ownership Equity: ${eqPct.toFixed(1)}%</span>
            <span style="color: var(--color-danger); font-weight: 600;">LTV: ${ltvPct.toFixed(1)}%</span>
          </div>
          <div class="inv-stacked-bar">
            <div style="width: ${eqPct}%; background-color: var(--chart-teal);"></div>
            <div style="width: ${ltvPct}%; background-color: var(--color-danger);"></div>
          </div>
        </div>`
      : '';

    const warnHint = h.debt_fx_missing
      ? `<button type="button" class="rates-trigger-btn warning" style="padding: 2px 8px; font-size: 10px;" onclick="openRatesModal('fx')">Add FX Rate for Net Equity</button>`
      : (ld && ld.uva_missing
          ? `<button type="button" class="rates-trigger-btn warning" style="padding: 2px 8px; font-size: 10px;" onclick="openRatesModal('uva')">Add UVA Rate</button>`
          : '');

    return `
      <article class="uva-loan-card">
        <div class="uva-card-head">
          <div>
            <div class="uva-loan-title">${escapeHtml(h.name)}</div>
            <div class="uva-loan-lender">${escapeHtml(h.custodian || 'Self-Held Deed')} · ${escapeHtml(h.currency)}</div>
          </div>
          <div class="uva-badges-row">
            <span class="rule-pill">Illiquid Equity</span>
            ${warnHint}
          </div>
        </div>

        <div class="uva-metrics-grid" style="grid-template-columns: repeat(3, minmax(0, 1fr));">
          <div class="uva-metric-tile">
            <div class="uva-metric-label">Est. Market Value</div>
            <div class="uva-metric-val">${escapeHtml(formatCurrencyScalar(h.current_value, h.currency))}</div>
            <div class="uva-metric-sub">Cost: ${escapeHtml(formatCurrencyScalar(h.cost_basis, h.currency))}</div>
          </div>
          <div class="uva-metric-tile">
            <div class="uva-metric-label">Linked Mortgage</div>
            <div class="uva-metric-val" style="color: ${ld ? 'var(--color-danger)' : 'var(--color-text-secondary)'};">${escapeHtml(debtText)}</div>
            <div class="uva-metric-sub">${ld ? escapeHtml(debtSub) : `<button type="button" class="btn-secondary" style="margin-top: 4px;" onclick="openInvestmentModal(${id})">Link a mortgage</button>`}</div>
          </div>
          <div class="uva-metric-tile">
            <div class="uva-metric-label">Net Home Equity</div>
            <div class="uva-metric-val" style="color: var(--color-secondary);">${escapeHtml(formatCurrencyScalar(h.net_equity != null ? h.net_equity : h.current_value, h.currency))}</div>
            <div class="uva-metric-sub">Included in Total Wealth</div>
          </div>
        </div>

        ${eqBarHtml}

        <div class="loan-actions-bar">
          <button type="button" class="btn-teal" onclick="openInvestmentEventModal(${id}, 'capex')">Log Capex / Val.</button>
          <button type="button" class="btn-secondary" onclick="openInvestmentModal(${id})">Edit</button>
          <button type="button" class="btn-danger-ghost" onclick="deleteInvestmentHolding(${id}, this)">Delete</button>
        </div>
      </article>`;
  }).join('');
}

// ==========================================================================
// RECENT INVESTMENT EVENTS LEDGER
// ==========================================================================
function renderInvestmentEventsLedger() {
  const container = document.getElementById('invEventsList');
  if (!container) return;

  const events = (investmentsSummary && Array.isArray(investmentsSummary.recent_events))
    ? investmentsSummary.recent_events
    : [];

  if (!events.length) {
    container.innerHTML = '<div class="budget-empty-note">No investment events recorded yet. Log a contribution, coupon, or valuation check-in above.</div>';
    return;
  }

  container.innerHTML = `
    <div class="rules-table-wrapper">
      <table class="rules-table">
        <thead>
          <tr>
            <th>Date</th>
            <th>Holding</th>
            <th>Event</th>
            <th>Note &amp; Source</th>
            <th>Amount</th>
            <th>Action</th>
          </tr>
        </thead>
        <tbody>
          ${events.map(ev => {
            const evId = Number(ev.id);
            const srcMarkup = ev.source_file ? renderSourceCitationMarkup([ev.source_file]) : '';
            const amtColor = (ev.event_type === 'dividend_coupon' || ev.event_type === 'contribution')
              ? 'var(--color-secondary)'
              : (ev.event_type === 'fee' || ev.event_type === 'withdrawal' ? 'var(--color-danger)' : 'var(--color-primary)');
            return `
              <tr>
                <td style="font-variant-numeric: tabular-nums; font-weight: 600; white-space: nowrap;">${escapeHtml(ev.event_date || '—')}</td>
                <td>
                  <div style="font-weight: 700; color: var(--color-primary);">${escapeHtml(ev.investment_name || '')}</div>
                  ${ev.ticker ? `<div style="font-size: 10px; color: var(--color-text-secondary);">${escapeHtml(ev.ticker)}</div>` : ''}
                </td>
                <td><span class="rule-pill">${escapeHtml(formatInvestmentEventLabel(ev.event_type))}</span></td>
                <td>
                  <div style="font-size: 11px; color: var(--color-text-secondary);">${escapeHtml(ev.note || '—')}</div>
                  ${srcMarkup ? `<div style="margin-top: 2px;">${srcMarkup}</div>` : ''}
                </td>
                <td style="font-variant-numeric: tabular-nums; font-weight: 700; color: ${amtColor}; white-space: nowrap;">
                  ${escapeHtml(formatCurrencyScalar(ev.amount || 0, ev.currency || 'USD'))}
                </td>
                <td>
                  <button type="button" class="btn-danger-ghost" onclick="deleteInvestmentEventItem(${evId}, this)">Delete</button>
                </td>
              </tr>`;
          }).join('')}
        </tbody>
      </table>
    </div>`;
}

// ==========================================================================
// MODAL 1: ADD / EDIT INVESTMENT HOLDING (Vehicle-Adaptive)
// ==========================================================================
function setInvestmentModalVehicleType(vtype) {
  investmentsModalVehicleType = vtype || 'stock';
  const btns = document.querySelectorAll('#invVehicleTypeSelector .leak-filter-btn');
  btns.forEach(btn => {
    const active = btn.dataset.vtype === investmentsModalVehicleType;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-pressed', active ? 'true' : 'false');
  });

  const liqSelect = document.getElementById('invLiquiditySelect');
  const jurSelect = document.getElementById('invJurisdictionSelect');
  const bondGroup = document.getElementById('invBondFieldsGroup');
  const retGroup = document.getElementById('invRetirementFieldsGroup');
  const reGroup = document.getElementById('invRealEstateFieldsGroup');
  const qtyGroup = document.getElementById('invQtyTickerGroup');

  if (bondGroup) bondGroup.style.display = (investmentsModalVehicleType === 'bond') ? 'grid' : 'none';
  if (retGroup) retGroup.style.display = (investmentsModalVehicleType === 'retirement' || investmentsModalVehicleType === 'stock' || investmentsModalVehicleType === 'bond' || investmentsModalVehicleType === 'fund_deposit') ? 'grid' : 'none';
  if (reGroup) reGroup.style.display = (investmentsModalVehicleType === 'real_estate') ? 'grid' : 'none';
  const isHouse = investmentsModalVehicleType === 'real_estate';
  document.querySelectorAll('[data-inv-hide-house]').forEach(el => { el.style.display = isHouse ? 'none' : ''; });
  document.getElementById('invCostBasisLabel').textContent = isHouse ? 'Purchase Price' : 'Cost Basis';
  document.getElementById('invCurrentValueLabel').textContent = isHouse ? 'Value Today' : 'Current Value';
  document.getElementById('saveInvestmentBtn').textContent =
    `${document.getElementById('invEditIdInput').value ? 'Update' : 'Save'} ${isHouse ? 'House' : 'Holding'}`;
  if (qtyGroup) qtyGroup.style.display = (investmentsModalVehicleType === 'real_estate') ? 'none' : 'grid';

  if (liqSelect) {
    if (investmentsModalVehicleType === 'real_estate') liqSelect.value = 'illiquid_equity';
    else if (investmentsModalVehicleType === 'retirement') liqSelect.value = 'long_term_locked';
    else liqSelect.value = 'market_liquid';
  }
  if (jurSelect && !document.getElementById('invEditIdInput').value) {
    if (investmentsModalVehicleType === 'retirement') jurSelect.value = 'offshore';
    else if (investmentsModalVehicleType === 'real_estate') jurSelect.value = 'onshore';
  }
}

function mortgageOption(debt) {
  return `<option value="${escapeHtml(debt.id)}">${escapeHtml(debt.name)} (${escapeHtml(debt.lender)} · ${escapeHtml(formatRateNumber(debt.principal_remaining))} ${escapeHtml(debt.principal_unit)})</option>`;
}

// Opens the loan form over the house form, then selects the new mortgage
function addMortgageForHouse() {
  openDebtModal(null, {
    forHouse: debt => {
      const select = document.getElementById('invLinkedDebtSelect');
      select.insertAdjacentHTML('beforeend', mortgageOption(debt));
      select.value = String(debt.id);
      showInlineFeedback('invFormFeedback', 'Mortgage added. Save the house to link it.');
    }
  });
}

async function openInvestmentModal(invId = null, vehicleType = 'stock') {
  const modal = document.getElementById('investmentModal');
  if (!modal) return;

  const feedbackEl = document.getElementById('invFormFeedback');
  if (feedbackEl) {
    clearTimeout(feedbackEl._hideTimer);
    feedbackEl.textContent = '';
    feedbackEl.classList.remove('visible', 'error');
  }

  // Populate linked debt & linked account dropdowns
  try {
    const [debtsRes, acctsRes] = await Promise.all([
      fetch('/api/debts'),
      fetch('/api/accounts')
    ]);
    const debtSelect = document.getElementById('invLinkedDebtSelect');
    const acctSelect = document.getElementById('invLinkedAccountSelect');

    if (debtsRes.ok && debtSelect) {
      const dData = await debtsRes.json();
      const debts = Array.isArray(dData.debts) ? dData.debts : [];
      debtSelect.innerHTML = '<option value="">No mortgage</option>' + debts.map(mortgageOption).join('');
    }
    if (acctsRes.ok && acctSelect) {
      const aData = await acctsRes.json();
      const accts = Array.isArray(aData.accounts) ? aData.accounts.filter(a => a.is_active !== 0) : [];
      acctSelect.innerHTML = '<option value="">None (Standalone Holding)</option>' + accts.map(a =>
        `<option value="${escapeHtml(a.id)}">${escapeHtml(a.name)} (${escapeHtml(a.bank)} · ${escapeHtml(a.currency)})</option>`
      ).join('');
    }
  } catch (err) {
    console.warn('Could not load debts/accounts for investment modal:', err);
  }

  const existing = invId != null
    ? activeInvestmentsList.find(h => Number(h.id) === Number(invId))
    : null;

  const titleEl = document.getElementById('investmentModalTitle');
  document.getElementById('invEditIdInput').value = existing ? String(existing.id) : '';
  document.getElementById('invNameInput').value = existing ? (existing.name || '') : '';
  document.getElementById('invCustodianInput').value = existing ? (existing.custodian || '') : '';
  document.getElementById('invCurrencySelect').value = existing ? (existing.currency || 'USD') : 'USD';
  document.getElementById('invJurisdictionSelect').value = existing ? (existing.jurisdiction || 'offshore') : 'offshore';
  document.getElementById('invCostBasisInput').value = existing && existing.cost_basis != null ? String(existing.cost_basis) : '';
  document.getElementById('invCurrentValueInput').value = existing && existing.current_value != null ? String(existing.current_value) : '';
  document.getElementById('invTickerInput').value = existing ? (existing.ticker || '') : '';
  document.getElementById('invQuantityInput').value = existing && existing.quantity != null ? String(existing.quantity) : '';
  document.getElementById('invCouponRateInput').value = existing && existing.coupon_rate_pct != null ? String(existing.coupon_rate_pct) : '';
  document.getElementById('invMaturityDateInput').value = existing ? (existing.maturity_date || '') : '';
  document.getElementById('invNextPayoutInput').value = existing ? (existing.next_payout_date || '') : '';
  document.getElementById('invRecurringTargetInput').value = existing && existing.recurring_target_amount != null ? String(existing.recurring_target_amount) : '';
  document.getElementById('invUnlockDateInput').value = existing ? (existing.unlock_date || '') : '';
  document.getElementById('invAnnualFeeInput').value = existing && existing.annual_fee_pct != null ? String(existing.annual_fee_pct) : '';
  document.getElementById('invLinkedDebtSelect').value = existing && existing.linked_debt_id != null ? String(existing.linked_debt_id) : '';
  document.getElementById('invLinkedAccountSelect').value = existing && existing.account_id != null ? String(existing.account_id) : '';
  document.getElementById('invNotesInput').value = existing ? (existing.notes || '') : '';

  setInvestmentModalVehicleType(existing ? existing.vehicle_type : vehicleType);
  if (existing && existing.liquidity_tier) {
    document.getElementById('invLiquiditySelect').value = existing.liquidity_tier;
  }

  if (titleEl) titleEl.textContent = existing ? `Edit Holding — ${existing.name}` : 'Add Investment Holding';

  modal.classList.add('open');
}

function closeInvestmentModal() {
  const modal = document.getElementById('investmentModal');
  if (modal) modal.classList.remove('open');
}

function handleInvestmentModalBackdropClick(event) {
  if (event.target && event.target.id === 'investmentModal') {
    closeInvestmentModal();
  }
}

async function handleSaveInvestment(event) {
  event.preventDefault();
  const editId = (document.getElementById('invEditIdInput').value || '').trim();
  const name = (document.getElementById('invNameInput').value || '').trim();
  const custodian = (document.getElementById('invCustodianInput').value || '').trim();
  const currency = document.getElementById('invCurrencySelect').value || 'USD';
  const jurisdiction = document.getElementById('invJurisdictionSelect').value || 'offshore';
  const liquidityTier = document.getElementById('invLiquiditySelect').value || 'market_liquid';
  const costBasis = parseFloat(document.getElementById('invCostBasisInput').value);
  const currentValue = parseFloat(document.getElementById('invCurrentValueInput').value);
  const ticker = (document.getElementById('invTickerInput').value || '').trim();
  const qtyRaw = (document.getElementById('invQuantityInput').value || '').trim();
  const couponRaw = (document.getElementById('invCouponRateInput').value || '').trim();
  const maturityDate = (document.getElementById('invMaturityDateInput').value || '').trim();
  const nextPayout = (document.getElementById('invNextPayoutInput').value || '').trim();
  const recurringRaw = (document.getElementById('invRecurringTargetInput').value || '').trim();
  const unlockDate = (document.getElementById('invUnlockDateInput').value || '').trim();
  const annualFeeRaw = (document.getElementById('invAnnualFeeInput').value || '').trim();
  const linkedDebtRaw = (document.getElementById('invLinkedDebtSelect').value || '').trim();
  const linkedAcctRaw = (document.getElementById('invLinkedAccountSelect').value || '').trim();
  const notes = (document.getElementById('invNotesInput').value || '').trim();
  const submitBtn = document.getElementById('saveInvestmentBtn');

  if (!name || !Number.isFinite(costBasis) || costBasis < 0 || !Number.isFinite(currentValue) || currentValue < 0) {
    showInlineFeedback('invFormFeedback', investmentsModalVehicleType === 'real_estate' ? 'Enter the name, the purchase price, and the value today.' : 'Name, non-negative Cost Basis, and Current Value are required.', true);
    return;
  }

  const payload = {
    name: name,
    vehicle_type: investmentsModalVehicleType,
    liquidity_tier: liquidityTier,
    jurisdiction: jurisdiction,
    currency: currency,
    custodian: custodian || null,
    ticker: ticker || null,
    quantity: qtyRaw !== '' ? parseFloat(qtyRaw) : null,
    cost_basis: costBasis,
    current_value: currentValue,
    coupon_rate_pct: couponRaw !== '' ? parseFloat(couponRaw) : null,
    maturity_date: maturityDate || null,
    next_payout_date: nextPayout || null,
    recurring_target_amount: recurringRaw !== '' ? parseFloat(recurringRaw) : null,
    recurring_frequency: recurringRaw !== '' ? 'monthly' : null,
    unlock_date: unlockDate || null,
    annual_fee_pct: annualFeeRaw !== '' ? parseFloat(annualFeeRaw) : null,
    linked_debt_id: linkedDebtRaw !== '' ? parseInt(linkedDebtRaw, 10) : null,
    account_id: linkedAcctRaw !== '' ? parseInt(linkedAcctRaw, 10) : null,
    notes: notes || null
  };

  submitBtn.disabled = true;
  setAppStatus('loading', editId ? 'Updating holding...' : 'Saving holding...');

  try {
    const url = editId ? `/api/investments/${encodeURIComponent(editId)}` : '/api/investments';
    const method = editId ? 'PUT' : 'POST';
    const res = await fetch(url, {
      method: method,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to save investment holding.');
    }

    setAppStatus('success', editId ? 'Holding updated' : 'Holding added');
    closeInvestmentModal();
    await Promise.all([
      fetchAndRenderInvestments({ silent: true }),
      fetchAndRenderNetWorth({ silent: true }),
      fetchAndRenderBudget({ silent: true }),
      fetchAndRenderLeakage({ silent: true }),
      loadTriageAndRules({ silent: true })
    ]);
  } catch (err) {
    showInlineFeedback('invFormFeedback', err.message || 'Could not save holding.', true);
    setAppStatus('error', 'Save holding failed');
  } finally {
    submitBtn.disabled = false;
  }
}

async function deleteInvestmentHolding(invId, btnEl) {
  if (btnEl) btnEl.disabled = true;
  setAppStatus('loading', 'Deleting holding...');

  try {
    const res = await fetch(`/api/investments/${invId}`, { method: 'DELETE' });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to delete holding.');
    }
    setAppStatus('success', 'Holding deleted');
    await Promise.all([
      fetchAndRenderInvestments({ silent: true }),
      fetchAndRenderNetWorth({ silent: true }),
      fetchAndRenderBudget({ silent: true }),
      fetchAndRenderLeakage({ silent: true }),
      loadTriageAndRules({ silent: true })
    ]);
  } catch (err) {
    setAppStatus('error', err.message || 'Delete failed');
    if (btnEl) btnEl.disabled = false;
  }
}

// ==========================================================================
// MODAL 2: LOG INVESTMENT EVENT
// ==========================================================================
function handleInvEventHoldingChange() {
  const select = document.getElementById('invEventHoldingSelect');
  const currSelect = document.getElementById('invEventCurrencySelect');
  if (!select || !currSelect) return;
  const h = activeInvestmentsList.find(item => String(item.id) === String(select.value));
  if (h && h.currency) {
    currSelect.value = h.currency;
  }
}

async function openInvestmentEventModal(invId = null, presetType = 'contribution', presetAmount = null) {
  const modal = document.getElementById('investmentEventModal');
  if (!modal) return;

  const feedbackEl = document.getElementById('invEventFeedback');
  if (feedbackEl) {
    clearTimeout(feedbackEl._hideTimer);
    feedbackEl.textContent = '';
    feedbackEl.classList.remove('visible', 'error');
  }

  if (!activeInvestmentsList.length) {
    try {
      const res = await fetch('/api/investments?active_only=true');
      if (res.ok) {
        const data = await res.json();
        activeInvestmentsList = Array.isArray(data.investments) ? data.investments : [];
      }
    } catch (err) {
      console.warn('Could not load investments list for event modal:', err);
    }
  }

  const select = document.getElementById('invEventHoldingSelect');
  if (select) {
    if (!activeInvestmentsList.length) {
      select.innerHTML = '<option value="">No active holdings — add one first</option>';
    } else {
      select.innerHTML = activeInvestmentsList.map(h =>
        `<option value="${escapeHtml(h.id)}">${escapeHtml(h.name)} (${escapeHtml(h.currency)})</option>`
      ).join('');
      if (invId != null) {
        select.value = String(invId);
      }
    }
  }

  document.getElementById('invEventTypeSelect').value = presetType || 'contribution';
  document.getElementById('invEventDateInput').value = getTodayIsoDate();
  document.getElementById('invEventAmountInput').value = (presetAmount != null && Number(presetAmount) > 0) ? String(presetAmount) : '';
  document.getElementById('invEventQtyDeltaInput').value = '';
  document.getElementById('invEventNoteInput').value = '';
  handleInvEventHoldingChange();

  modal.classList.add('open');
}

function closeInvestmentEventModal() {
  const modal = document.getElementById('investmentEventModal');
  if (modal) modal.classList.remove('open');
}

function handleInvestmentEventModalBackdropClick(event) {
  if (event.target && event.target.id === 'investmentEventModal') {
    closeInvestmentEventModal();
  }
}

async function handleSaveInvestmentEvent(event) {
  event.preventDefault();
  const invId = (document.getElementById('invEventHoldingSelect').value || '').trim();
  const eventType = document.getElementById('invEventTypeSelect').value || 'contribution';
  const eventDate = (document.getElementById('invEventDateInput').value || '').trim();
  const amountVal = parseFloat(document.getElementById('invEventAmountInput').value);
  const currency = document.getElementById('invEventCurrencySelect').value || 'USD';
  const qtyDeltaRaw = (document.getElementById('invEventQtyDeltaInput').value || '').trim();
  const note = (document.getElementById('invEventNoteInput').value || '').trim();
  const submitBtn = document.getElementById('saveInvestmentEventBtn');

  if (!invId || !eventDate || !Number.isFinite(amountVal) || amountVal <= 0) {
    showInlineFeedback('invEventFeedback', 'Select a holding and enter a valid date and positive amount.', true);
    return;
  }

  const payload = {
    event_date: eventDate,
    event_type: eventType,
    amount: amountVal,
    currency: currency
  };
  if (qtyDeltaRaw !== '') payload.quantity_delta = parseFloat(qtyDeltaRaw);
  if (note) payload.note = note;

  submitBtn.disabled = true;
  setAppStatus('loading', 'Recording investment event...');

  try {
    const res = await fetch(`/api/investments/${encodeURIComponent(invId)}/events`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to record investment event.');
    }

    setAppStatus('success', 'Investment event recorded');
    closeInvestmentEventModal();
    await Promise.all([
      fetchAndRenderInvestments({ silent: true }),
      fetchAndRenderNetWorth({ silent: true }),
      fetchAndRenderBudget({ silent: true }),
      fetchAndRenderLeakage({ silent: true })
    ]);
  } catch (err) {
    showInlineFeedback('invEventFeedback', err.message || 'Could not record event.', true);
    setAppStatus('error', 'Event save failed');
  } finally {
    submitBtn.disabled = false;
  }
}

async function deleteInvestmentEventItem(eventId, btnEl) {
  if (btnEl) btnEl.disabled = true;
  setAppStatus('loading', 'Deleting investment event...');

  try {
    const res = await fetch(`/api/investments/events/${eventId}`, { method: 'DELETE' });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to delete event.');
    }
    setAppStatus('success', 'Event deleted');
    await Promise.all([
      fetchAndRenderInvestments({ silent: true }),
      fetchAndRenderNetWorth({ silent: true }),
      fetchAndRenderBudget({ silent: true }),
      fetchAndRenderLeakage({ silent: true })
    ]);
  } catch (err) {
    setAppStatus('error', err.message || 'Delete failed');
    if (btnEl) btnEl.disabled = false;
  }
}

// ==========================================================================
// MODAL 3: 60-SECOND BATCH MONTHLY VALUATION CHECK-IN
// ==========================================================================
async function openInvestmentCheckinModal() {
  const modal = document.getElementById('investmentCheckinModal');
  if (!modal) return;

  const feedbackEl = document.getElementById('invCheckinFeedback');
  if (feedbackEl) {
    clearTimeout(feedbackEl._hideTimer);
    feedbackEl.textContent = '';
    feedbackEl.classList.remove('visible', 'error');
  }

  document.getElementById('invCheckinDateInput').value = getTodayIsoDate();

  let holdings = activeInvestmentsList;
  try {
    const res = await fetch('/api/investments?active_only=true');
    if (res.ok) {
      const data = await res.json();
      holdings = Array.isArray(data.investments) ? data.investments : [];
      activeInvestmentsList = holdings;
    }
  } catch (err) {
    console.warn('Could not refresh holdings for check-in modal:', err);
  }

  const container = document.getElementById('invCheckinRowsContainer');
  if (container) {
    if (!holdings.length) {
      container.innerHTML = '<div class="budget-empty-note">No active holdings yet. Add a holding first to run a monthly valuation check-in.</div>';
    } else {
      container.innerHTML = holdings.map(h => `
        <div class="inv-checkin-row" data-investment-id="${escapeHtml(h.id)}">
          <div>
            <div style="font-size: 12px; font-weight: 700; color: var(--color-primary);">${escapeHtml(h.name)}</div>
            <div style="font-size: 10px; color: var(--color-text-secondary);">${escapeHtml(formatVehicleLabel(h.vehicle_type))} · ${escapeHtml(h.currency)}</div>
          </div>
          <input class="form-input inv-checkin-val-input" type="number" step="0.01" min="0" value="${escapeHtml(h.current_value != null ? String(h.current_value) : '')}" placeholder="Current value (${escapeHtml(h.currency)})" aria-label="Current value for ${escapeHtml(h.name)}" />
          <input class="form-input inv-checkin-note-input" type="text" placeholder="Optional note (e.g. Dec close)" aria-label="Note for ${escapeHtml(h.name)}" />
        </div>`).join('');
    }
  }

  modal.classList.add('open');
}

function closeInvestmentCheckinModal() {
  const modal = document.getElementById('investmentCheckinModal');
  if (modal) modal.classList.remove('open');
}

function handleInvestmentCheckinModalBackdropClick(event) {
  if (event.target && event.target.id === 'investmentCheckinModal') {
    closeInvestmentCheckinModal();
  }
}

async function handleSaveInvestmentCheckin(event) {
  event.preventDefault();
  const asOfDate = (document.getElementById('invCheckinDateInput').value || '').trim();
  const submitBtn = document.getElementById('saveInvestmentCheckinBtn');
  const rows = Array.from(document.querySelectorAll('#invCheckinRowsContainer .inv-checkin-row'));

  if (!asOfDate) {
    showInlineFeedback('invCheckinFeedback', 'As-of date is required.', true);
    return;
  }

  const valuations = [];
  for (const row of rows) {
    const invId = parseInt(row.dataset.investmentId, 10);
    const valRaw = (row.querySelector('.inv-checkin-val-input').value || '').trim();
    if (valRaw === '') continue;
    const valNum = parseFloat(valRaw);
    if (!Number.isFinite(valNum) || valNum < 0) {
      showInlineFeedback('invCheckinFeedback', 'All entered valuations must be non-negative numbers.', true);
      return;
    }
    const noteVal = (row.querySelector('.inv-checkin-note-input').value || '').trim();
    const item = { investment_id: invId, current_value: valNum };
    if (noteVal) item.note = noteVal;
    valuations.push(item);
  }

  if (!valuations.length) {
    showInlineFeedback('invCheckinFeedback', 'Enter at least one holding valuation to save.', true);
    return;
  }

  submitBtn.disabled = true;
  setAppStatus('loading', 'Applying monthly valuations...');

  try {
    const res = await fetch('/api/investments/checkin', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ as_of_date: asOfDate, valuations: valuations })
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Valuation check-in failed.');
    }

    setAppStatus('success', `Updated ${valuations.length} holding valuations`);
    closeInvestmentCheckinModal();
    await Promise.all([
      fetchAndRenderInvestments({ silent: true }),
      fetchAndRenderNetWorth({ silent: true })
    ]);
  } catch (err) {
    showInlineFeedback('invCheckinFeedback', err.message || 'Check-in failed.', true);
    setAppStatus('error', 'Check-in failed');
  } finally {
    submitBtn.disabled = false;
  }
}
