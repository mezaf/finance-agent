// js/leakage.js — Proactive Money Leakage Radar & acknowledgment flow

// ==========================================================================
// PROACTIVE MONEY LEAKAGE RADAR & LOCAL SEMANTIC SEARCH (INT-006)
// ==========================================================================
const LEAKAGE_SIGNAL_LABELS = {
  uva_drag: 'UVA Drag',
  active_subscription: 'Subscription',
  price_creep: 'Price Creep',
  duplicate_charge: 'Duplicate Charge',
  fees_fx_tax: 'Fees & FX Tax',
  uncategorized_blind_spot: 'Uncategorized',
  gastos_hormiga: 'Gastos Hormiga',
  investment_fee_drag: 'Fee Drag',
  bond_maturity_upcoming: 'Bond Maturity'
};

const LEAKAGE_STATUS_LABELS = {
  dismissed: 'Dismissed',
  expected: 'Expected',
  resolved: 'Resolved'
};

function formatLeakageSignalLabel(signalType) {
  return LEAKAGE_SIGNAL_LABELS[signalType] || String(signalType || 'Signal').replace(/_/g, ' ');
}

function renderByCurrencyStackHtml(byCurrencyObj, convertedTotal, convertedCurrency, isConvertedMode) {
  if (isConvertedMode && convertedCurrency && convertedTotal != null && Number.isFinite(Number(convertedTotal))) {
    return `<div class="kpi-value">${escapeHtml(formatCurrencyScalar(convertedTotal, convertedCurrency))}</div>`;
  }
  const map = (byCurrencyObj && typeof byCurrencyObj === 'object') ? byCurrencyObj : {};
  const keys = Object.keys(map).filter(k => Number(map[k]) > 0).sort((a, b) => {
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
    return `<div class="${cls}">${escapeHtml(formatCurrencyScalar(map[curr], curr))}</div>`;
  }).join('');
}

function updateLeakageTabBadge(count) {
  const safeCount = Number.isFinite(count) ? Math.max(0, count) : 0;
  const badge = document.getElementById('leakageTabBadge');
  if (badge) {
    badge.textContent = String(safeCount);
    badge.classList.toggle('zero', safeCount === 0);
  }
}

function setLeakageSignalFilter(signalType) {
  activeLeakageSignalFilter = signalType || 'all';
  const buttons = document.querySelectorAll('#leakageFilterStrip .leak-filter-btn');
  buttons.forEach(btn => {
    btn.classList.toggle('active', btn.dataset.signal === activeLeakageSignalFilter);
  });
  renderLeakageAlertsGrid();
}

function handleToggleShowAcknowledged() {
  const cb = document.getElementById('toggleShowAcknowledged');
  showAcknowledgedLeakage = Boolean(cb && cb.checked);
  fetchAndRenderLeakage();
}

async function fetchAndRenderLeakage(options = {}) {
  const silent = Boolean(options.silent);
  if (!silent) {
    setAppStatus('loading', 'Scanning money leakage...');
  }

  const params = new URLSearchParams();
  if (activeConvertTo) params.append('convert_to', activeConvertTo);
  params.append('include_acknowledged', showAcknowledgedLeakage ? 'true' : 'false');
  const url = `/api/leakage?${params.toString()}`;

  try {
    const res = await fetch(url);
    if (res.ok) {
      leakageData = await res.json();
      renderLeakageView();
      if (!silent) {
        setAppStatus('idle', 'Ready');
      }
    } else if (!silent) {
      setAppStatus('error', 'Failed to load leakage signals');
    }
  } catch (err) {
    console.warn('Could not fetch /api/leakage:', err);
    renderLeakageView();
    if (!silent) {
      setAppStatus('error', 'Leakage load failed');
    }
  }
}

function renderLeakageView() {
  const summary = (leakageData && leakageData.summary) || {};
  const activeCount = Number(summary.active_count || 0);
  const ackCount = Number(summary.acknowledged_count || 0);
  const sevCounts = summary.counts_by_severity || {};
  const isConverted = Boolean(leakageData && leakageData.mode === 'converted' && leakageData.currency);

  updateLeakageTabBadge(activeCount);

  const activeCountEl = document.getElementById('leakageKpiActiveCount');
  const activeSubEl = document.getElementById('leakageKpiActiveSub');
  const monthlyEl = document.getElementById('leakageKpiMonthly');
  const monthlySubEl = document.getElementById('leakageKpiMonthlySub');
  const annualizedEl = document.getElementById('leakageKpiAnnualized');
  const annualizedSubEl = document.getElementById('leakageKpiAnnualizedSub');
  const ackCountEl = document.getElementById('leakageKpiAckCount');

  if (activeCountEl) activeCountEl.textContent = String(activeCount);
  if (activeSubEl) {
    activeSubEl.textContent = `${sevCounts.high || 0} high · ${sevCounts.medium || 0} medium · ${sevCounts.low || 0} low`;
  }
  if (monthlyEl) {
    monthlyEl.innerHTML = renderByCurrencyStackHtml(
      summary.monthly_by_currency,
      summary.monthly_total,
      summary.currency,
      isConverted
    );
  }
  if (monthlySubEl) {
    monthlySubEl.textContent = isConverted && leakageData.fx_applied
      ? `Unified ${summary.currency} at MEP $${formatRateNumber(leakageData.fx_applied.rate)}`
      : 'Native per-currency active leakage';
  }
  if (annualizedEl) {
    annualizedEl.innerHTML = renderByCurrencyStackHtml(
      summary.annualized_by_currency,
      summary.annualized_total,
      summary.currency,
      isConverted
    );
  }
  if (annualizedSubEl) {
    annualizedSubEl.textContent = isConverted ? `12-month projected burn (${summary.currency})` : '12-month projected burn (native)';
  }
  if (ackCountEl) ackCountEl.textContent = String(ackCount);

  renderLeakageAlertsGrid();
  renderStoppedSubscriptions();
  renderAcknowledgedLeakageList();
}

function renderLeakageEvidenceHtml(alert) {
  const ev = (alert && alert.evidence && typeof alert.evidence === 'object') ? alert.evidence : {};
  const type = alert.signal_type || '';
  const curr = alert.currency || 'ARS';
  const bits = [];

  if (type === 'price_creep') {
    if (ev.baseline_avg != null && ev.latest_amount != null) {
      bits.push(`Baseline avg: <b>${escapeHtml(formatCurrencyScalar(ev.baseline_avg, curr))}</b> &rarr; Latest: <b>${escapeHtml(formatCurrencyScalar(ev.latest_amount, curr))}</b>`);
    }
    if (ev.pct_increase != null) {
      bits.push(`Increase: <b>+${escapeHtml(Number(ev.pct_increase).toFixed(1))}%</b>`);
    }
    if (ev.latest_month) {
      bits.push(`Latest month: <b>${escapeHtml(ev.latest_month)}</b>`);
    }
  } else if (type === 'duplicate_charge') {
    if (Array.isArray(ev.dates) && ev.dates.length) {
      bits.push(`Dates: <b>${escapeHtml(ev.dates.join(', '))}</b>`);
    }
    if (ev.occurrence_count != null) {
      bits.push(`Charges: <b>${escapeHtml(ev.occurrence_count)}&times;</b>`);
    }
    if (ev.hours_apart != null) {
      bits.push(`Gap: <b>${escapeHtml(ev.hours_apart)}h apart</b>`);
    }
  } else if (type === 'uva_drag') {
    if (ev.uva_growth_pct != null) bits.push(`UVA: <b>${escapeHtml(formatSignedPct(ev.uva_growth_pct))}</b>`);
    if (ev.mep_growth_pct != null) bits.push(`MEP: <b>${escapeHtml(formatSignedPct(ev.mep_growth_pct))}</b>`);
    if (ev.real_usd_change != null) bits.push(`Real USD drag: <b>${escapeHtml(formatSignedCurrency(ev.real_usd_change, 'USD'))}</b>`);
  } else if (type === 'active_subscription') {
    if (ev.months_active != null) bits.push(`Active: <b>${escapeHtml(ev.months_active)} months</b>`);
    if (ev.latest_month) bits.push(`Latest: <b>${escapeHtml(ev.latest_month)}</b>`);
  } else if (type === 'gastos_hormiga') {
    if (ev.charge_count != null) bits.push(`Frequency: <b>${escapeHtml(ev.charge_count)} charges</b>`);
    if (ev.avg_ticket != null) bits.push(`Avg ticket: <b>${escapeHtml(formatCurrencyScalar(ev.avg_ticket, curr))}</b>`);
  } else if (type === 'fees_fx_tax') {
    if (ev.charge_count != null) bits.push(`Line items: <b>${escapeHtml(ev.charge_count)}</b>`);
    if (Array.isArray(ev.fee_types) && ev.fee_types.length) {
      bits.push(`Types: <b>${escapeHtml(ev.fee_types.join(', '))}</b>`);
    }
  } else if (type === 'uncategorized_blind_spot') {
    if (ev.transaction_count != null) bits.push(`Uncategorized items: <b>${escapeHtml(ev.transaction_count)}</b>`);
    const suggestions = Array.isArray(ev.suggestions) ? ev.suggestions : [];
    if (suggestions.length) {
      const sugList = suggestions.slice(0, 3).map(s => {
        const cat = s.suggested_category || s.category || '';
        const merch = s.merchant || s.normalized_merchant || '';
        return merch && cat ? `${merch} &rarr; ${cat}` : (cat || merch);
      }).filter(Boolean);
      if (sugList.length) {
        bits.push(`Local suggestions: ${sugList.map(x => `<b>${escapeHtml(x)}</b>`).join(' · ')}`);
      }
    }
  } else if (type === 'investment_fee_drag') {
    if (ev.annual_fee_pct != null) bits.push(`Annual Fee: <b>${escapeHtml(Number(ev.annual_fee_pct).toFixed(2))}%/yr</b>`);
    if (ev.current_value != null) bits.push(`Balance: <b>${escapeHtml(formatCurrencyScalar(ev.current_value, curr))}</b>`);
  } else if (type === 'bond_maturity_upcoming') {
    if (ev.maturity_date) bits.push(`Maturity: <b>${escapeHtml(ev.maturity_date)}</b>`);
    if (ev.days_to_maturity != null) bits.push(`In <b>${escapeHtml(ev.days_to_maturity)} days</b>`);
    if (ev.coupon_rate_pct != null) bits.push(`Coupon: <b>${escapeHtml(Number(ev.coupon_rate_pct).toFixed(2))}%</b>`);
  }

  if (!bits.length) return '';
  return `<div class="leakage-evidence-box">${bits.join(' &nbsp;·&nbsp; ')}</div>`;
}

function renderLeakageAlertsGrid() {
  const container = document.getElementById('leakageCardsContainer');
  if (!container) return;

  const allAlerts = (leakageData && Array.isArray(leakageData.alerts)) ? leakageData.alerts : [];
  const filtered = activeLeakageSignalFilter === 'all'
    ? allAlerts
    : allAlerts.filter(a => a.signal_type === activeLeakageSignalFilter);

  if (!filtered.length) {
    const emptyText = allAlerts.length === 0
      ? 'No active money leakage alerts detected right now.'
      : `No active alerts match the "${formatLeakageSignalLabel(activeLeakageSignalFilter)}" filter.`;
    container.innerHTML = `<div class="budget-empty-note" style="grid-column: 1 / -1;">${escapeHtml(emptyText)}</div>`;
    return;
  }

  container.innerHTML = filtered.map(alert => {
    const sev = String(alert.severity || 'low').toLowerCase();
    const type = alert.signal_type || '';
    const fp = alert.fingerprint || '';
    const curr = alert.currency || 'ARS';
    const showConv = alert.converted_currency && alert.converted_monthly_impact != null && alert.converted_currency !== curr;
    const evidenceMarkup = renderLeakageEvidenceHtml(alert);
    const triageShortcut = type === 'uncategorized_blind_spot'
      ? `<button type="button" class="btn-xs" onclick="switchView('triage')">Open Triage &rarr;</button>`
      : '';

    return `
      <article class="leakage-card sev-${escapeHtml(sev)}">
        <div class="leakage-card-head">
          <div class="leakage-badges">
            <span class="severity-pill ${escapeHtml(sev)}">${escapeHtml(sev.toUpperCase())}</span>
            <span class="rule-pill">${escapeHtml(formatLeakageSignalLabel(type))}</span>
          </div>
          ${triageShortcut}
        </div>

        <div>
          <div class="leakage-title">${escapeHtml(alert.title || 'Leakage Signal')}</div>
          <div class="leakage-summary" style="margin-top: 3px;">${escapeHtml(alert.summary || '')}</div>
        </div>

        <div class="leakage-impact-box">
          <div>
            <div class="leakage-impact-label">Monthly Impact</div>
            <div class="leakage-impact-val">${escapeHtml(formatCurrencyScalar(alert.monthly_impact || 0, curr))}</div>
            ${showConv ? `<div class="leakage-impact-conv">≈ ${escapeHtml(formatCurrencyScalar(alert.converted_monthly_impact, alert.converted_currency))}/mo</div>` : ''}
          </div>
          <div>
            <div class="leakage-impact-label">Annualized (12m)</div>
            <div class="leakage-impact-val">${escapeHtml(formatCurrencyScalar(alert.annualized_impact || 0, curr))}</div>
            ${showConv && alert.converted_annualized_impact != null ? `<div class="leakage-impact-conv">≈ ${escapeHtml(formatCurrencyScalar(alert.converted_annualized_impact, alert.converted_currency))}/yr</div>` : ''}
          </div>
        </div>

        ${evidenceMarkup}

        <div class="leakage-card-footer">
          <div class="leakage-sources">${renderSourceCitationMarkup(alert.source_files)}</div>
          <div class="leakage-actions">
            <button type="button" class="btn-xs" data-signal-type="${escapeHtml(type)}" data-fingerprint="${escapeHtml(fp)}" onclick="acknowledgeLeakageAlert(this.dataset.signalType, this.dataset.fingerprint, 'expected', this)">Expected</button>
            <button type="button" class="btn-xs dismiss" data-signal-type="${escapeHtml(type)}" data-fingerprint="${escapeHtml(fp)}" onclick="acknowledgeLeakageAlert(this.dataset.signalType, this.dataset.fingerprint, 'dismissed', this)">Dismiss</button>
            <button type="button" class="btn-xs resolve" data-signal-type="${escapeHtml(type)}" data-fingerprint="${escapeHtml(fp)}" onclick="acknowledgeLeakageAlert(this.dataset.signalType, this.dataset.fingerprint, 'resolved', this)">Resolved</button>
          </div>
        </div>
      </article>`;
  }).join('');
}

function renderStoppedSubscriptions() {
  const section = document.getElementById('stoppedSubscriptionsSection');
  const tbody = document.getElementById('stoppedSubscriptionsBody');
  const countPill = document.getElementById('stoppedSubsCountPill');
  if (!section || !tbody) return;

  const stopped = (leakageData && Array.isArray(leakageData.stopped_subscriptions)) ? leakageData.stopped_subscriptions : [];
  if (!stopped.length) {
    section.style.display = 'none';
    tbody.innerHTML = '';
    return;
  }

  section.style.display = 'flex';
  if (countPill) countPill.textContent = String(stopped.length);

  tbody.innerHTML = stopped.map(item => `
    <tr>
      <td style="font-weight: 700; color: var(--color-primary);">${escapeHtml(item.merchant || '—')}</td>
      <td style="font-variant-numeric: tabular-nums;">${escapeHtml(item.last_month || '—')}</td>
      <td style="font-variant-numeric: tabular-nums;">${escapeHtml(item.months_active != null ? item.months_active : '—')}</td>
      <td style="font-variant-numeric: tabular-nums; font-weight: 700;">${escapeHtml(formatCurrencyScalar(item.last_amount || 0, item.currency || 'ARS'))}</td>
      <td>${renderSourceCitationMarkup(item.source_files)}</td>
    </tr>`).join('');
}

function renderAcknowledgedLeakageList() {
  const section = document.getElementById('acknowledgedLeakageSection');
  const container = document.getElementById('acknowledgedAlertsContainer');
  const countPill = document.getElementById('acknowledgedAlertsCountPill');
  if (!section || !container) return;

  const ackList = (leakageData && Array.isArray(leakageData.acknowledged_alerts)) ? leakageData.acknowledged_alerts : [];
  if (!showAcknowledgedLeakage) {
    section.style.display = 'none';
    return;
  }

  section.style.display = 'flex';
  if (countPill) countPill.textContent = String(ackList.length);

  if (!ackList.length) {
    container.innerHTML = '<div class="budget-empty-note">No dismissed, expected, or resolved alerts yet.</div>';
    return;
  }

  container.innerHTML = ackList.map(alert => {
    const ack = alert.acknowledgment || {};
    const statusKey = ack.status || 'dismissed';
    const statusLabel = LEAKAGE_STATUS_LABELS[statusKey] || statusKey;
    const fp = alert.fingerprint || '';
    const curr = alert.currency || 'ARS';

    return `
      <div class="standard-loan-row">
        <div>
          <div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap;">
            <span class="rule-pill merchant">${escapeHtml(statusLabel)}</span>
            <span class="rule-pill">${escapeHtml(formatLeakageSignalLabel(alert.signal_type))}</span>
            <span style="font-size: 13px; font-weight: 700; color: var(--color-primary);">${escapeHtml(alert.title || '')}</span>
          </div>
          <div style="font-size: 11px; color: var(--color-text-secondary); margin-top: 3px;">
            ${escapeHtml(alert.summary || '')}
          </div>
        </div>
        <div style="display: flex; align-items: center; gap: 12px; flex-wrap: wrap;">
          <div style="text-align: right; font-variant-numeric: tabular-nums; font-size: 12px; font-weight: 700; color: var(--color-text-secondary);">
            ${escapeHtml(formatCurrencyScalar(alert.monthly_impact || 0, curr))}/mo
          </div>
          <button type="button" class="btn-secondary" data-fingerprint="${escapeHtml(fp)}" onclick="restoreLeakageAlert(this.dataset.fingerprint, this)">Restore</button>
        </div>
      </div>`;
  }).join('');
}

async function acknowledgeLeakageAlert(signalType, fingerprint, status, btnEl) {
  if (!signalType || !fingerprint) return;
  if (btnEl) btnEl.disabled = true;
  setAppStatus('loading', 'Updating alert...');

  try {
    const res = await fetch('/api/leakage/acknowledge', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        signal_type: signalType,
        fingerprint: fingerprint,
        status: status,
        note: ''
      })
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to acknowledge alert.');
    }

    const label = LEAKAGE_STATUS_LABELS[status] || status;
    showInlineFeedback('leakageFeedbackPill', `Marked as ${label}`, false);
    setAppStatus('success', `Alert marked ${label.toLowerCase()}`);
    await fetchAndRenderLeakage({ silent: true });
  } catch (err) {
    showInlineFeedback('leakageFeedbackPill', err.message || 'Update failed.', true);
    setAppStatus('error', 'Alert update failed');
    if (btnEl) btnEl.disabled = false;
  }
}

async function restoreLeakageAlert(fingerprint, btnEl) {
  if (!fingerprint) return;
  if (btnEl) btnEl.disabled = true;
  setAppStatus('loading', 'Restoring alert...');

  try {
    const res = await fetch(`/api/leakage/acknowledge/${encodeURIComponent(fingerprint)}`, {
      method: 'DELETE'
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to restore alert.');
    }

    showInlineFeedback('leakageFeedbackPill', 'Alert restored to active radar', false);
    setAppStatus('success', 'Alert restored');
    await fetchAndRenderLeakage({ silent: true });
  } catch (err) {
    showInlineFeedback('leakageFeedbackPill', err.message || 'Restore failed.', true);
    setAppStatus('error', 'Restore failed');
    if (btnEl) btnEl.disabled = false;
  }
}
