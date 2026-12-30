// js/triage.js — Uncategorized transaction triage, category rules & local semantic search

// ==========================================================================
// UNCATEGORIZED TRIAGE & CATEGORY RULES MANAGER (INT-001)
// ==========================================================================

function buildCategoryOptionsMarkup(selectedCategory, budgetOnly = false) {
  const grouped = {};
  Object.entries(categoryToMacroMap).forEach(([cat, macro]) => {
    if (budgetOnly && macro === OUTSIDE_BUDGET_GROUP) return;
    const groupName = macro || 'Other';
    if (!grouped[groupName]) grouped[groupName] = [];
    grouped[groupName].push(cat);
  });

  const preferredOrder = [
    '70% Needs/Fixed Pays',
    '20% Savings & Invest',
    '10% Leisure & Others'
  ];
  const groupKeys = Object.keys(grouped).sort((a, b) => {
    const idxA = preferredOrder.indexOf(a);
    const idxB = preferredOrder.indexOf(b);
    if (idxA !== -1 && idxB !== -1) return idxA - idxB;
    if (idxA !== -1) return -1;
    if (idxB !== -1) return 1;
    return a.localeCompare(b);
  });

  return groupKeys.map(groupName => {
    const options = grouped[groupName]
      .slice()
      .sort((a, b) => a.localeCompare(b))
      .map(cat => {
        const selectedAttr = (cat === selectedCategory) ? ' selected' : '';
        return `<option value="${escapeHtml(cat)}"${selectedAttr}>${escapeHtml(cat)} (${escapeHtml(groupName)})</option>`;
      })
      .join('');
    return `<optgroup label="${escapeHtml(groupName)}">${options}</optgroup>`;
  }).join('');
}

function buildFlowTypeOptionsMarkup(selectedFlowType, includeAuto = false) {
  const parts = [];
  if (includeAuto) {
    const autoSelected = (!selectedFlowType) ? ' selected' : '';
    parts.push(`<option value=""${autoSelected}>Auto</option>`);
  }
  const ordered = ['expense', 'income', 'refund', 'transfer', 'investment_move'];
  const flowList = [...new Set([...ordered.filter(f => availableFlowTypes.includes(f)), ...availableFlowTypes])];
  flowList.forEach(ft => {
    const selectedAttr = (ft === selectedFlowType) ? ' selected' : '';
    parts.push(`<option value="${escapeHtml(ft)}"${selectedAttr}>${escapeHtml(formatFlowTypeLabel(ft))}</option>`);
  });
  return parts.join('');
}

function updateTriageBadge(count) {
  const safeCount = Number.isFinite(count) ? Math.max(0, count) : 0;
  const badge = document.getElementById('triageCountBadge');
  const queueCount = document.getElementById('triageQueueCount');
  const kpiTriageValue = document.getElementById('kpiTriageValue');
  const kpiTriageSub = document.getElementById('kpiTriageSub');
  if (badge) {
    badge.textContent = String(safeCount);
    badge.classList.toggle('zero', safeCount === 0);
  }
  if (queueCount) {
    queueCount.textContent = `${safeCount} ${safeCount === 1 ? 'item' : 'items'}`;
  }
  if (kpiTriageValue) {
    kpiTriageValue.textContent = String(safeCount);
    kpiTriageValue.classList.toggle('positive', safeCount === 0);
  }
  if (kpiTriageSub) {
    kpiTriageSub.textContent = safeCount === 0
      ? 'All caught up — nothing to review'
      : 'Click to triage & save rules';
  }
}

function triageRows(group) {
  return uncategorizedTransactions.filter(tx => (tx.triage_group || 'spending') === group);
}

function setTriageGroup(group) {
  activeTriageGroup = group === 'other' ? 'other' : 'spending';
  renderTriageList();
}

function renderTriageGroupControls() {
  const spending = triageRows('spending');
  const other = triageRows('other');
  updateTriageBadge(spending.length);
  [['triageSpendingBtn', 'spending', 'Spending', spending], ['triageOtherBtn', 'other', 'Transfers & Other', other]]
    .forEach(([id, group, label, rows]) => {
      const btn = document.getElementById(id);
      if (!btn) return;
      btn.textContent = `${label} (${rows.length})`;
      btn.classList.toggle('active', activeTriageGroup === group);
      btn.setAttribute('aria-pressed', String(activeTriageGroup === group));
    });

  // Hidden rows still affect the totals, so say by how much
  const note = document.getElementById('triageOtherNote');
  if (!note) return;
  const totals = {};
  other.filter(tx => tx.flow_type !== 'investment_move' && !tx.excluded_from_budget).forEach(tx => {
    const curr = (tx.currency || 'ARS').toUpperCase();
    totals[curr] = totals[curr] || { out: 0, in: 0 };
    totals[curr][tx.flow_type === 'income' ? 'in' : 'out'] += tx.flow_type === 'income' ? tx.amount : -tx.amount;
  });
  const describe = key => Object.keys(totals).sort().filter(curr => Math.abs(totals[curr][key]) >= 0.005)
    .map(curr => `${curr} ${formatRateNumber(totals[curr][key])}`).join(' + ');
  const parts = [
    describe('out') && `${describe('out')} still counts as spending`,
    describe('in') && `${describe('in')} still counts as income`
  ].filter(Boolean);
  note.style.display = parts.length ? 'block' : 'none';
  note.textContent = `In Transfers & Other, ${parts.join(' and ')}. Use the Transfer category for money that should not count.`;
}

function handleTriageCategoryChange(txnId, category) {
  const flowSelect = document.getElementById(`triage-flow-${txnId}`);
  const tx = uncategorizedTransactions.find(item => Number(item.id) === Number(txnId));
  if (!flowSelect || !tx) return;
  if (category === 'Transfer') flowSelect.value = 'transfer';
  else if (category === 'Salary') flowSelect.value = tx.amount > 0 ? 'income' : 'expense';
  else if (flowSelect.value === 'transfer') {
    flowSelect.value = tx.flow_type !== 'transfer' ? tx.flow_type : (tx.amount > 0 ? 'income' : 'expense');
  }
}

function handleTriageFlowChange(txnId, flowType) {
  const catSelect = document.getElementById(`triage-cat-${txnId}`);
  if (!catSelect) return;
  if (flowType === 'transfer') catSelect.value = 'Transfer';
  else if (catSelect.value === 'Transfer') catSelect.value = 'Other/Uncategorized';
}

async function loadTriageAndRules(options = {}) {
  const silent = Boolean(options.silent);
  if (!silent) {
    setAppStatus('loading', 'Loading triage & rules...');
  }

  try {
    const [txRes, rulesRes, invRes] = await Promise.all([
      fetch('/api/transactions?uncategorized=true&limit=500'),
      fetch('/api/category_rules'),
      fetch('/api/investments?active_only=true')
    ]);

    if (rulesRes.ok) {
      const rulesPayload = await rulesRes.json();
      if (rulesPayload && typeof rulesPayload.categories === 'object' && rulesPayload.categories) {
        categoryToMacroMap = rulesPayload.categories;
      }
      if (Array.isArray(rulesPayload.flow_types) && rulesPayload.flow_types.length > 0) {
        availableFlowTypes = rulesPayload.flow_types;
      }
      categoryRules = Array.isArray(rulesPayload.rules) ? rulesPayload.rules : [];
    }

    if (txRes.ok) {
      const txPayload = await txRes.json();
      uncategorizedTransactions = Array.isArray(txPayload) ? txPayload : [];
    }

    if (invRes && invRes.ok) {
      const invPayload = await invRes.json();
      activeInvestmentsList = Array.isArray(invPayload.investments) ? invPayload.investments : [];
    }

    populateRuleFormSelects();
    renderTriageList();
    renderRulesTable();

    if (!silent) {
      setAppStatus('idle', 'Ready');
    }
  } catch (err) {
    console.warn('Could not fetch triage or category rules:', err);
    populateRuleFormSelects();
    renderTriageList();
    renderRulesTable();
    if (!silent) {
      setAppStatus('error', 'Failed to load triage data');
    }
  }
}

function populateRuleFormSelects() {
  const catSelect = document.getElementById('ruleCategorySelect');
  const flowSelect = document.getElementById('ruleFlowTypeSelect');
  if (catSelect) {
    const prevCat = catSelect.value;
    const defaultCat = (prevCat && categoryToMacroMap[prevCat])
      ? prevCat
      : (Object.keys(categoryToMacroMap).find(c => c !== 'Other/Uncategorized') || 'Supermarket');
    catSelect.innerHTML = buildCategoryOptionsMarkup(defaultCat);
  }
  if (flowSelect) {
    const prevFlow = flowSelect.value;
    flowSelect.innerHTML = buildFlowTypeOptionsMarkup(prevFlow, true);
  }
}

function renderTriageList() {
  const container = document.getElementById('triageList');
  if (!container) return;

  renderTriageGroupControls();
  const rows = triageRows(activeTriageGroup);
  if (!rows.length) {
    container.innerHTML = `
      <div class="triage-empty-state">
        <div class="triage-empty-icon" aria-hidden="true">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
            <polyline points="20 6 9 17 4 12"></polyline>
          </svg>
        </div>
        <div class="triage-empty-title">Nothing to review!</div>
        <div class="triage-empty-sub">${activeTriageGroup === 'spending' ? 'All your spending has a category.' : 'There are no transfers or other movements waiting for review.'}</div>
      </div>`;
    return;
  }

  container.innerHTML = rows.slice(0, MAX_TRIAGE_ROWS).map(tx => {
    const txId = Number(tx.id);
    const merchant = (tx.normalized_merchant || tx.description || 'Unknown merchant').trim();
    const rawDesc = (tx.description || '').trim();
    const bankLabel = [tx.bank, tx.account_type].filter(Boolean).join(' · ').toUpperCase() || 'ACCOUNT';
    const amtInfo = formatNativeAmount(tx.amount, tx.currency);
    const pdfLinkMarkup = tx.file_name
      ? `<a class="triage-pdf-link" href="/api/source_pdf?name=${encodeURIComponent(tx.file_name)}" target="_blank" rel="noopener" title="Open source statement PDF">${escapeHtml(tx.file_name)}</a>`
      : '';
    const currentCategory = tx.category || 'Other/Uncategorized';
    const currentFlow = tx.flow_type || 'expense';
    const currentNotes = tx.notes || '';
    const txCurr = (tx.currency || 'ARS').toUpperCase();
    const matchingHoldings = (activeInvestmentsList || []).filter(
      h => String(h.currency || '').toUpperCase() === txCurr
    );
    const invOptions = '<option value="">None — regular entry</option>' + matchingHoldings.map(h =>
      `<option value="${escapeHtml(h.id)}">${escapeHtml(h.name)} (${escapeHtml(h.currency)})</option>`
    ).join('');

    return `
      <article class="triage-row" data-txn-id="${escapeHtml(txId)}">
        <div class="triage-row-top">
          <div class="triage-tx-info">
            <div class="triage-meta-strip">
              <span class="triage-date">${escapeHtml(tx.date || '—')}</span>
              <span class="triage-bank-pill">${escapeHtml(bankLabel)}</span>
              ${pdfLinkMarkup}
              ${tx.transfer_candidate ? '<span class="rule-pill flow-transfer" title="More than one movement could match. Choose Transfer if this is between your own accounts.">Possible own transfer</span>' : ''}
              ${tx.flow_type === 'investment_move' ? '<span class="rule-pill flow-transfer" title="Not counted as spending or income. Save to confirm, or link it to one of your investments.">Investment move: confirm or link</span>' : ''}
            </div>
            <div class="triage-merchant">${escapeHtml(merchant)}</div>
            <div class="triage-raw-desc" title="Original statement description">${escapeHtml(rawDesc)}</div>
            ${tx.counterparty_id ? `<div class="triage-raw-desc" title="Save + Rule applies to every transfer with this tax ID">${tx.amount < 0 ? 'To' : 'From'} tax ID ${escapeHtml(tx.counterparty_id)}</div>` : ''}
          </div>
          <div class="triage-amount-box">
            <div class="triage-amount${amtInfo.isCredit ? ' credit' : ''}">
              <span class="triage-currency-tag">${escapeHtml(amtInfo.currency)}</span>${escapeHtml(amtInfo.formatted)}
            </div>
          </div>
        </div>
        <div class="triage-row-controls triage-row-controls-5col">
          <div class="field-group">
            <label class="field-label" for="triage-cat-${escapeHtml(txId)}">Category</label>
            <select id="triage-cat-${escapeHtml(txId)}" class="form-select triage-category" onchange="handleTriageCategoryChange(${txId}, this.value)">
              ${buildCategoryOptionsMarkup(currentCategory)}
            </select>
          </div>
          <div class="field-group">
            <label class="field-label" for="triage-flow-${escapeHtml(txId)}">Flow Type</label>
            <select id="triage-flow-${escapeHtml(txId)}" class="form-select triage-flow-type" onchange="handleTriageFlowChange(${txId}, this.value)">
              ${buildFlowTypeOptionsMarkup(currentFlow, false)}
            </select>
          </div>
          <div class="field-group">
            <label class="field-label" for="triage-inv-${escapeHtml(txId)}">Link Investment (20%)</label>
            <select id="triage-inv-${escapeHtml(txId)}" class="form-select triage-investment-link" onchange="handleTriageInvestmentSelect(${txId}, this.value)">
              ${invOptions}
            </select>
          </div>
          <div class="field-group">
            <label class="field-label" for="triage-notes-${escapeHtml(txId)}">Notes (optional)</label>
            <input id="triage-notes-${escapeHtml(txId)}" class="form-input triage-notes" type="text" value="${escapeHtml(currentNotes)}" placeholder="Add context or audit note..." />
          </div>
          <div class="triage-row-actions">
            <button type="button" class="btn-secondary triage-save-btn" onclick="saveTriageTransaction(${txId}, false)">Save</button>
            <button type="button" class="btn-primary triage-save-rule-btn" onclick="saveTriageTransaction(${txId}, true)">Save + Rule</button>
          </div>
        </div>
        <div id="triage-error-${escapeHtml(txId)}" class="triage-row-error" role="alert"></div>
      </article>`;
  }).join('') + (rows.length > MAX_TRIAGE_ROWS
    ? `<div class="budget-empty-note">Showing the latest ${MAX_TRIAGE_ROWS} of ${rows.length}. The rest appear as you review these.</div>`
    : '');
}

function handleTriageInvestmentSelect(txnId, val) {
  if (!val) return;
  const catSelect = document.getElementById(`triage-cat-${txnId}`);
  const flowSelect = document.getElementById(`triage-flow-${txnId}`);
  if (catSelect) catSelect.value = 'Investment';
  if (flowSelect) flowSelect.value = 'investment_move';
}

async function saveTriageTransaction(txnId, createRule) {
  const tx = uncategorizedTransactions.find(item => Number(item.id) === Number(txnId));
  const rowEl = document.querySelector(`.triage-row[data-txn-id="${txnId}"]`);
  if (!tx || !rowEl) return;

  const catSelect = rowEl.querySelector('.triage-category');
  const flowSelect = rowEl.querySelector('.triage-flow-type');
  const invSelect = rowEl.querySelector('.triage-investment-link');
  const notesInput = rowEl.querySelector('.triage-notes');
  const errorEl = document.getElementById(`triage-error-${txnId}`);
  const buttons = rowEl.querySelectorAll('button');

  const selectedInvId = invSelect && invSelect.value ? Number(invSelect.value) : null;
  const category = catSelect ? catSelect.value : tx.category;
  const macroGroup = categoryToMacroMap[category] || tx.macro_group || '10% Leisure & Others';
  const flowType = flowSelect ? flowSelect.value : (tx.flow_type || 'expense');
  const notes = notesInput ? notesInput.value.trim() : '';

  if (errorEl) {
    errorEl.textContent = '';
    errorEl.classList.remove('visible');
  }
  buttons.forEach(btn => { btn.disabled = true; });
  setAppStatus('loading', createRule ? 'Saving override & rule...' : 'Saving override...');

  try {
    const patchBody = {
      category: category,
      macro_group: macroGroup,
      flow_type: flowType,
      notes: notes
    };
    if (selectedInvId != null && Number.isFinite(selectedInvId)) {
      patchBody.investment_id = selectedInvId;
    }

    const patchRes = await fetch(`/api/transactions/${txnId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patchBody)
    });
    const patchData = await patchRes.json();
    if (!patchRes.ok) {
      throw new Error(patchData.error || 'Failed to update transaction.');
    }

    // Immediately remove the approved transaction from the triage queue UI
    uncategorizedTransactions = uncategorizedTransactions.filter(
      item => Number(item.id) !== Number(txnId)
    );
    renderTriageList();

    let latestCharts = patchData.charts || null;

    if (createRule) {
      // BBVA words every transfer alike, so the other party's tax ID identifies it better
      const rulePattern = (tx.counterparty_id || tx.normalized_merchant || tx.description || '').trim();
      if (!rulePattern) {
        if (latestCharts) applyChartsPayload(latestCharts);
        throw new Error('Transaction saved, but cannot create rule: missing merchant or description.');
      }
      const ruleFlowType = (flowType && flowType !== 'expense') ? flowType : null;
      const rulePayload = {
        pattern: rulePattern,
        category: category,
        macro_group: macroGroup,
        match_type: tx.counterparty_id ? 'keyword' : 'merchant',
        flow_type: ruleFlowType,
        priority: 100,
        apply_to_existing: true
      };
      const ruleRes = await fetch('/api/category_rules', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(rulePayload)
      });
      const ruleData = await ruleRes.json();

      if (ruleRes.status === 409 && ruleData.code === 'RULE_CONFLICT') {
        if (latestCharts) {
          applyChartsPayload(latestCharts);
        }
        setAppStatus('idle', 'Resolve rule conflict');
        showInlineFeedback('triageApplyFeedback', 'Transaction saved; resolve rule conflict.', false);
        openRuleConflictModal({
          payload: rulePayload,
          conflicts: Array.isArray(ruleData.conflicts) ? ruleData.conflicts : [],
          source: 'triage'
        });
        await Promise.all([
          fetchAndRenderBudget({ silent: true }),
          fetchAndRenderLeakage({ silent: true })
        ]);
        return;
      }

      if (!ruleRes.ok) {
        if (latestCharts) applyChartsPayload(latestCharts);
        throw new Error(ruleData.error || 'Transaction saved, but creating rule failed.');
      }
      if (ruleData.charts) {
        latestCharts = ruleData.charts;
      }
      const appliedStats = ruleData.applied || { updated: 0, skipped_manual: 0 };
      const summaryMsg = `Saved + rule created (${appliedStats.updated || 0} updated, ${appliedStats.skipped_manual || 0} skipped manual)`;
      setAppStatus('success', 'Override & rule saved');
      showInlineFeedback('triageApplyFeedback', summaryMsg, false);
    } else {
      setAppStatus('success', 'Transaction updated');
      showInlineFeedback('triageApplyFeedback', `Saved as ${category} (${formatFlowTypeLabel(flowType)})`, false);
    }

    if (latestCharts) {
      applyChartsPayload(latestCharts);
    }
    await Promise.all([
      loadTriageAndRules({ silent: true }),
      fetchAndRenderBudget({ silent: true }),
      fetchAndRenderLeakage({ silent: true }),
      fetchAndRenderInvestments({ silent: true })
    ]);
  } catch (err) {
    if (errorEl && errorEl.isConnected) {
      errorEl.textContent = err.message || 'Could not save transaction.';
      errorEl.classList.add('visible');
    } else {
      showInlineFeedback('triageApplyFeedback', err.message || 'Could not save transaction.', true);
    }
    setAppStatus('error', 'Save failed');
    buttons.forEach(btn => { btn.disabled = false; });
  }
}

function renderRulesTable() {
  const tbody = document.getElementById('rulesTableBody');
  const countPill = document.getElementById('rulesCountPill');
  if (countPill) {
    countPill.textContent = `${categoryRules.length} ${categoryRules.length === 1 ? 'rule' : 'rules'}`;
  }
  if (!tbody) return;

  if (!categoryRules.length) {
    tbody.innerHTML = `
      <tr>
        <td colspan="7" style="text-align: center; color: var(--color-text-secondary); padding: 18px;">
          No category rules configured yet. Add one above to automate future triage.
        </td>
      </tr>`;
    return;
  }

  tbody.innerHTML = categoryRules.map(rule => {
    const ruleId = Number(rule.id);
    const matchType = (rule.match_type || 'regex').toLowerCase();
    const catColor = CATEGORY_COLORS[rule.category] || 'var(--chart-stone)';
    const flowLabel = formatFlowTypeLabel(rule.flow_type);
    const flowClass = rule.flow_type
      ? (rule.flow_type === 'transfer' ? 'rule-pill flow-transfer' : 'rule-pill')
      : 'rule-pill flow-auto';

    return `
      <tr data-rule-id="${escapeHtml(ruleId)}">
        <td style="font-variant-numeric: tabular-nums; font-weight: 600;">${escapeHtml(rule.priority)}</td>
        <td><span class="rule-pill ${escapeHtml(matchType)}">${escapeHtml(matchType)}</span></td>
        <td><code class="rule-pattern-code">${escapeHtml(rule.pattern)}</code></td>
        <td><span class="cat-dot" style="background-color: ${escapeHtml(catColor)};"></span>${escapeHtml(rule.category)}</td>
        <td style="color: var(--color-text-secondary);">${escapeHtml(rule.macro_group)}</td>
        <td><span class="${flowClass}">${escapeHtml(flowLabel)}</span></td>
        <td>
          <button type="button" class="btn-danger-ghost" onclick="deleteCategoryRule(${ruleId}, this)">Delete</button>
        </td>
      </tr>`;
  }).join('');
}

async function handleAddRuleSubmit(event) {
  event.preventDefault();
  const patternInput = document.getElementById('rulePatternInput');
  const matchTypeSelect = document.getElementById('ruleMatchTypeSelect');
  const categorySelect = document.getElementById('ruleCategorySelect');
  const flowTypeSelect = document.getElementById('ruleFlowTypeSelect');
  const priorityInput = document.getElementById('rulePriorityInput');
  const applyExistingCb = document.getElementById('ruleApplyExistingCheckbox');
  const submitBtn = document.getElementById('addRuleSubmitBtn');

  const pattern = (patternInput.value || '').trim();
  const matchType = matchTypeSelect.value || 'regex';
  const category = categorySelect.value;
  const macroGroup = categoryToMacroMap[category] || '10% Leisure & Others';
  const flowType = flowTypeSelect.value ? flowTypeSelect.value : null;
  const priorityVal = parseInt(priorityInput.value, 10);
  const priority = Number.isFinite(priorityVal) ? priorityVal : 100;
  const applyToExisting = Boolean(applyExistingCb.checked);

  if (!pattern || !category) {
    showInlineFeedback('rulesFormFeedback', 'Pattern and category are required.', true);
    return;
  }

  const rulePayload = {
    pattern: pattern,
    match_type: matchType,
    category: category,
    macro_group: macroGroup,
    flow_type: flowType,
    priority: priority,
    apply_to_existing: applyToExisting
  };

  submitBtn.disabled = true;
  setAppStatus('loading', 'Adding category rule...');

  try {
    const res = await fetch('/api/category_rules', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(rulePayload)
    });
    const data = await res.json();

    if (res.status === 409 && data.code === 'RULE_CONFLICT') {
      setAppStatus('idle', 'Resolve rule conflict');
      openRuleConflictModal({
        payload: rulePayload,
        conflicts: Array.isArray(data.conflicts) ? data.conflicts : [],
        source: 'form'
      });
      return;
    }

    if (!res.ok) {
      throw new Error(data.error || 'Failed to add category rule.');
    }

    patternInput.value = '';
    priorityInput.value = '100';
    flowTypeSelect.value = '';

    if (data.charts) {
      applyChartsPayload(data.charts);
    }

    if (data.applied) {
      const msg = `Rule added · ${data.applied.updated || 0} updated, ${data.applied.skipped_manual || 0} skipped manual`;
      showInlineFeedback('rulesFormFeedback', msg, false);
      setAppStatus('success', msg);
    } else {
      showInlineFeedback('rulesFormFeedback', 'Rule added', false);
      setAppStatus('success', 'Rule added');
    }

    await Promise.all([
      loadTriageAndRules({ silent: true }),
      fetchAndRenderBudget({ silent: true }),
      fetchAndRenderLeakage({ silent: true })
    ]);
  } catch (err) {
    showInlineFeedback('rulesFormFeedback', err.message || 'Could not add rule.', true);
    setAppStatus('error', 'Add rule failed');
  } finally {
    submitBtn.disabled = false;
  }
}

// ---- Rule Conflict Resolution Modal (INT-001 c3) ----
let pendingRuleConflict = null;

const CONFLICT_REASON_LABELS = {
  classification_conflict: 'Classification Conflict',
  duplicate: 'Duplicate Rule',
  pattern_overlap: 'Pattern Overlap'
};

function formatConflictReasonLabel(reason) {
  return CONFLICT_REASON_LABELS[reason] || String(reason || 'Rule Conflict').replace(/_/g, ' ');
}

function openRuleConflictModal(context) {
  const modal = document.getElementById('ruleConflictModal');
  const proposedBox = document.getElementById('ruleConflictProposedBox');
  const listEl = document.getElementById('ruleConflictList');
  const feedbackEl = document.getElementById('ruleConflictFeedback');
  if (!modal || !proposedBox || !listEl) return;

  pendingRuleConflict = context;
  const p = context.payload || {};
  const conflicts = Array.isArray(context.conflicts) ? context.conflicts : [];
  const pCatColor = CATEGORY_COLORS[p.category] || 'var(--chart-stone)';
  const pMatchType = (p.match_type || 'regex').toLowerCase();

  proposedBox.innerHTML = `
    <div class="conflict-rule-row">
      <div>
        <span class="rule-pill ${escapeHtml(pMatchType)}" style="margin-right: 6px;">${escapeHtml(pMatchType)}</span>
        <code class="rule-pattern-code">${escapeHtml(p.pattern || '')}</code>
      </div>
      <span style="font-size: 11px; color: var(--color-text-secondary); font-variant-numeric: tabular-nums;">Priority ${escapeHtml(p.priority != null ? p.priority : 100)}</span>
    </div>
    <div class="conflict-rule-meta">
      <span><span class="cat-dot" style="background-color: ${escapeHtml(pCatColor)};"></span><b>${escapeHtml(p.category || '')}</b></span>
      <span>· ${escapeHtml(p.macro_group || '')}</span>
      <span>· Flow: <b>${escapeHtml(formatFlowTypeLabel(p.flow_type))}</b></span>
    </div>`;

  if (!conflicts.length) {
    listEl.innerHTML = '<div class="budget-empty-note">Conflicting existing rule details unavailable.</div>';
  } else {
    listEl.innerHTML = conflicts.map(rule => {
      const rCatColor = CATEGORY_COLORS[rule.category] || 'var(--chart-stone)';
      const rMatchType = (rule.match_type || 'regex').toLowerCase();
      const reasonKey = rule.conflict_reason || 'pattern_overlap';
      const reasonLabel = formatConflictReasonLabel(reasonKey);
      return `
        <article class="conflict-item-card">
          <div class="conflict-rule-row">
            <div>
              <span class="rule-pill ${escapeHtml(rMatchType)}" style="margin-right: 6px;">${escapeHtml(rMatchType)}</span>
              <code class="rule-pattern-code">${escapeHtml(rule.pattern || '')}</code>
            </div>
            <span class="conflict-reason-pill ${escapeHtml(reasonKey)}">${escapeHtml(reasonLabel)}</span>
          </div>
          <div class="conflict-rule-meta">
            <span>Priority <b>${escapeHtml(rule.priority != null ? rule.priority : 100)}</b></span>
            <span>· <span class="cat-dot" style="background-color: ${escapeHtml(rCatColor)};"></span><b>${escapeHtml(rule.category || '')}</b></span>
            <span>· ${escapeHtml(rule.macro_group || '')}</span>
            <span>· Flow: <b>${escapeHtml(formatFlowTypeLabel(rule.flow_type))}</b></span>
          </div>
        </article>`;
    }).join('');
  }

  if (feedbackEl) {
    clearTimeout(feedbackEl._hideTimer);
    feedbackEl.textContent = '';
    feedbackEl.classList.remove('visible', 'error');
  }

  ['ruleConflictCancelBtn', 'ruleConflictKeepBothBtn', 'ruleConflictReplaceBtn'].forEach(id => {
    const btn = document.getElementById(id);
    if (btn) btn.disabled = false;
  });

  modal.classList.add('open');
}

function closeRuleConflictModal() {
  const modal = document.getElementById('ruleConflictModal');
  if (modal) modal.classList.remove('open');
  pendingRuleConflict = null;
}

function handleRuleConflictModalBackdropClick(event) {
  if (event.target && event.target.id === 'ruleConflictModal') {
    closeRuleConflictModal();
  }
}

async function resolveRuleConflict(decision) {
  if (!pendingRuleConflict || !pendingRuleConflict.payload) {
    closeRuleConflictModal();
    return;
  }
  const onConflict = decision === 'replace' ? 'replace' : 'keep_both';
  const context = pendingRuleConflict;
  const actionBtnIds = ['ruleConflictCancelBtn', 'ruleConflictKeepBothBtn', 'ruleConflictReplaceBtn'];
  actionBtnIds.forEach(id => {
    const btn = document.getElementById(id);
    if (btn) btn.disabled = true;
  });

  setAppStatus('loading', onConflict === 'replace' ? 'Replacing conflicting rule(s)...' : 'Saving rule alongside existing...');

  try {
    const res = await fetch('/api/category_rules', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ...context.payload,
        on_conflict: onConflict
      })
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to save category rule.');
    }

    closeRuleConflictModal();

    if (context.source === 'form') {
      const patternInput = document.getElementById('rulePatternInput');
      const priorityInput = document.getElementById('rulePriorityInput');
      const flowTypeSelect = document.getElementById('ruleFlowTypeSelect');
      if (patternInput) patternInput.value = '';
      if (priorityInput) priorityInput.value = '100';
      if (flowTypeSelect) flowTypeSelect.value = '';
    }

    if (data.charts) {
      applyChartsPayload(data.charts);
    }

    const actionWord = onConflict === 'replace' ? 'Rule replaced existing conflict(s)' : 'Rule added alongside existing';
    const feedbackTarget = context.source === 'triage' ? 'triageApplyFeedback' : 'rulesFormFeedback';
    const msg = data.applied
      ? `${actionWord} · ${data.applied.updated || 0} updated, ${data.applied.skipped_manual || 0} skipped manual`
      : actionWord;

    showInlineFeedback(feedbackTarget, msg, false);
    setAppStatus('success', actionWord);

    await Promise.all([
      loadTriageAndRules({ silent: true }),
      fetchAndRenderBudget({ silent: true }),
      fetchAndRenderLeakage({ silent: true })
    ]);
  } catch (err) {
    showInlineFeedback('ruleConflictFeedback', err.message || 'Could not resolve rule conflict.', true);
    setAppStatus('error', 'Conflict resolution failed');
    actionBtnIds.forEach(id => {
      const btn = document.getElementById(id);
      if (btn) btn.disabled = false;
    });
  }
}

async function applyRulesNow(uncategorizedOnly = true) {
  if (!uncategorizedOnly && !window.confirm(
    'Re-evaluate every stored transaction with the current rules? Categories and totals of past months may change. Your manual changes are kept.'
  )) return;
  const buttons = ['applyRulesNowBtn', 'reevaluateAllBtn'].map(id => document.getElementById(id)).filter(Boolean);
  buttons.forEach(btn => { btn.disabled = true; });
  setAppStatus('loading', 'Applying category rules...');

  try {
    const res = await fetch('/api/category_rules/apply', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ uncategorized_only: uncategorizedOnly })
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to apply category rules.');
    }

    const stats = data.applied || {};
    const updated = stats.updated || 0;
    const skippedManual = stats.skipped_manual || 0;
    const msg = `${updated} updated, ${skippedManual} skipped manual`;

    showInlineFeedback('triageApplyFeedback', msg, false);
    setAppStatus('success', msg);

    if (data.charts) {
      applyChartsPayload(data.charts);
    }
    await Promise.all([
      loadTriageAndRules({ silent: true }),
      fetchAndRenderBudget({ silent: true })
    ]);
  } catch (err) {
    showInlineFeedback('triageApplyFeedback', err.message || 'Apply rules failed.', true);
    setAppStatus('error', 'Apply rules failed');
  } finally {
    buttons.forEach(btn => { btn.disabled = false; });
  }
}

async function deleteCategoryRule(ruleId, btnEl) {
  if (btnEl) btnEl.disabled = true;
  setAppStatus('loading', 'Deleting rule...');

  try {
    const res = await fetch(`/api/category_rules/${ruleId}`, {
      method: 'DELETE'
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to delete rule.');
    }

    showInlineFeedback('rulesFormFeedback', 'Rule deleted', false);
    setAppStatus('success', 'Rule deleted');
    await loadTriageAndRules({ silent: true });
  } catch (err) {
    showInlineFeedback('rulesFormFeedback', err.message || 'Delete failed.', true);
    setAppStatus('error', 'Delete failed');
    if (btnEl) btnEl.disabled = false;
  }
}

// ---- Local Semantic Search in Triage View ----
function runQuickSemanticSearch(queryText) {
  const input = document.getElementById('semanticSearchInput');
  if (input) input.value = queryText;
  runSemanticSearch();
}

function clearSemanticSearch() {
  const input = document.getElementById('semanticSearchInput');
  const monthInput = document.getElementById('semanticSearchMonth');
  const currSelect = document.getElementById('semanticSearchCurrency');
  const resultsEl = document.getElementById('semanticSearchResults');
  if (input) input.value = '';
  if (monthInput) monthInput.value = '';
  if (currSelect) currSelect.value = '';
  if (resultsEl) {
    resultsEl.innerHTML = '';
    resultsEl.classList.remove('visible');
  }
}

async function runSemanticSearch() {
  const input = document.getElementById('semanticSearchInput');
  const monthInput = document.getElementById('semanticSearchMonth');
  const currSelect = document.getElementById('semanticSearchCurrency');
  const btn = document.getElementById('semanticSearchBtn');
  const resultsEl = document.getElementById('semanticSearchResults');
  if (!input || !resultsEl) return;

  const q = (input.value || '').trim();
  if (!q) {
    clearSemanticSearch();
    return;
  }

  const params = new URLSearchParams();
  params.append('q', q);
  if (monthInput && monthInput.value) params.append('month', monthInput.value);
  if (currSelect && currSelect.value) params.append('currency', currSelect.value);
  params.append('limit', '50');

  if (btn) btn.disabled = true;
  resultsEl.classList.add('visible');
  resultsEl.innerHTML = '<div class="budget-empty-note">Searching local sqlite-vec index...</div>';
  setAppStatus('loading', `Searching "${q}"...`);

  try {
    const res = await fetch(`/api/search?${params.toString()}`);
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Semantic search failed.');
    }
    renderSemanticSearchResults(data);
    setAppStatus('idle', 'Ready');
  } catch (err) {
    resultsEl.innerHTML = `<div class="budget-empty-note" style="color: var(--color-danger);">${escapeHtml(err.message || 'Search failed.')}</div>`;
    setAppStatus('error', 'Search failed');
  } finally {
    if (btn) btn.disabled = false;
  }
}

function renderSemanticSearchResults(data) {
  const resultsEl = document.getElementById('semanticSearchResults');
  if (!resultsEl) return;

  const results = Array.isArray(data.results) ? data.results : [];
  const count = Number(data.count != null ? data.count : results.length);
  const totals = data.totals || {};
  const netSpendMap = totals.net_spend_by_currency || {};
  const incomeMap = totals.total_income_by_currency || {};
  const engine = data.engine || {};
  const storeLabel = engine.vector_store === 'sqlite_vec_vec0' ? 'local sqlite-vec' : 'local vector index';
  const usesModel = engine.embedding_backend === 'sentence_transformers';
  const encoderLabel = usesModel ? 'MiniLM model' : 'built-in encoder';
  const encoderTitle = usesModel
    ? 'Texts are compared with the MiniLM model stored on this computer.'
    : 'Texts are compared with the word lists built into the app.';
  const zeroApiLabel = engine.zero_external_api_calls !== false ? '0 API calls' : 'local';

  const netSpendParts = Object.keys(netSpendMap).sort().map(curr => formatCurrencyScalar(netSpendMap[curr], curr));
  const incomeParts = Object.keys(incomeMap).filter(c => Number(incomeMap[c]) > 0).sort().map(curr => formatCurrencyScalar(incomeMap[curr], curr));
  const totalsText = netSpendParts.length
    ? `Net Spend: ${netSpendParts.join(' + ')}`
    : (incomeParts.length ? `Income: ${incomeParts.join(' + ')}` : 'Net Spend: ARS 0.00');

  const summaryBar = `
    <div class="semantic-summary-bar">
      <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
        <span class="semantic-engine-pill" title="${escapeHtml(encoderTitle)}">${escapeHtml(encoderLabel)} · ${escapeHtml(storeLabel)} · ${escapeHtml(zeroApiLabel)}</span>
        <span class="section-count-pill">${escapeHtml(count)} ${count === 1 ? 'match' : 'matches'}</span>
        <span style="font-weight: 700; color: var(--color-primary); font-variant-numeric: tabular-nums;">${escapeHtml(totalsText)}</span>
      </div>
      <div class="leakage-sources">${renderSourceCitationMarkup(data.source_files)}</div>
    </div>`;

  if (!results.length) {
    resultsEl.innerHTML = summaryBar + `<div class="budget-empty-note">No matching transactions found for "${escapeHtml(data.query || '')}".</div>`;
    return;
  }

  const rowsHtml = results.map(r => {
    const simPct = (r.similarity != null && Number.isFinite(Number(r.similarity)))
      ? `${Math.round(Math.max(0, Math.min(1, Number(r.similarity))) * 100)}%`
      : '—';
    const amtInfo = formatNativeAmount(r.amount, r.currency);
    const amtColor = amtInfo.isCredit ? 'var(--color-secondary)' : 'var(--color-primary)';
    const acctLabel = [r.bank, r.account_type].filter(Boolean).join(' · ').toUpperCase();
    const srcHtml = r.source_file ? renderSourceCitationMarkup([r.source_file]) : '—';

    return `
      <tr>
        <td style="white-space: nowrap;"><span class="sim-score-pill">${escapeHtml(simPct)}</span></td>
        <td style="font-variant-numeric: tabular-nums; white-space: nowrap;">${escapeHtml(r.date || '—')}</td>
        <td>
          <div style="font-weight: 700; color: var(--color-text-primary);">${escapeHtml(r.normalized_merchant || r.description || '')}</div>
          <div class="triage-raw-desc" style="font-size: 10px;">${escapeHtml(r.description || '')}</div>
          ${r.notes ? `<div style="font-size: 10px; color: var(--color-secondary); margin-top: 1px;">Note: ${escapeHtml(r.notes)}</div>` : ''}
        </td>
        <td>
          <span class="rule-pill">${escapeHtml(r.category || 'Other/Uncategorized')}</span>
          <div style="font-size: 10px; color: var(--color-text-secondary); margin-top: 2px;">${escapeHtml(formatFlowTypeLabel(r.flow_type))} · ${escapeHtml(acctLabel)}</div>
        </td>
        <td style="font-variant-numeric: tabular-nums; font-weight: 700; color: ${amtColor}; white-space: nowrap;">${escapeHtml(`${amtInfo.currency} ${amtInfo.formatted}`)}</td>
        <td>${srcHtml}</td>
      </tr>`;
  }).join('');

  resultsEl.innerHTML = summaryBar + `
    <div class="rules-table-wrapper">
      <table class="rules-table">
        <thead>
          <tr>
            <th>Match</th>
            <th>Date</th>
            <th>Merchant &amp; Raw Description</th>
            <th>Category &amp; Account</th>
            <th>Amount</th>
            <th>Source</th>
          </tr>
        </thead>
        <tbody>${rowsHtml}</tbody>
      </table>
    </div>`;
}

// ==========================================================================
// OWN-TRANSFER IDENTITIES & STATEMENT REPROCESSING (INT-001 c4)
// ==========================================================================
const IDENTITY_KIND_LABELS = { name: 'Name', cuit: 'CUIT/CUIL', cbu: 'CBU/CVU', alias: 'Alias' };

async function requestJson(url, options = {}) {
  const res = await fetch(url, options);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || 'Request failed.');
  return data;
}

async function loadOwnTransferSettings() {
  try {
    const [identityData, statementData] = await Promise.all([
      requestJson('/api/owner_identities'),
      requestJson('/api/statements')
    ]);
    renderOwnerIdentities(identityData.identities || []);
    renderStatements(statementData.statements || []);
    renderDuplicates(await requestJson('/api/duplicates'));
  } catch (err) {
    showInlineFeedback('ownerIdentityFeedback', err.message || 'Could not load account settings.', true);
  }
}

function renderOwnerIdentities(identities) {
  const tbody = document.getElementById('ownerIdentitiesBody');
  if (!tbody) return;
  tbody.innerHTML = identities.length
    ? identities.map(item => `
      <tr>
        <td><span class="rule-pill">${escapeHtml(IDENTITY_KIND_LABELS[item.kind] || item.kind)}</span></td>
        <td>${escapeHtml(item.value)}</td>
        <td><button type="button" class="btn-danger-ghost" onclick="deleteOwnerIdentity(${Number(item.id)}, this)">Delete</button></td>
      </tr>`).join('')
    : '<tr><td colspan="3">Nothing saved yet. Add your name or CUIT to recognize your own transfers.</td></tr>';
}

function renderStatements(statements) {
  const tbody = document.getElementById('statementsBody');
  if (!tbody) return;
  tbody.innerHTML = statements.length
    ? statements.map(item => `
      <tr>
        <td>${escapeHtml(item.file_name)}</td>
        <td>${escapeHtml(String(item.bank || '—').toUpperCase())}</td>
        <td>${escapeHtml(item.transaction_count)}</td>
        <td>${item.can_reprocess
          ? `<button type="button" class="btn-secondary" data-file-id="${escapeHtml(item.file_id)}" onclick="reprocessStatement(this)">Reprocess</button>`
          : 'PDF not available here'}</td>
      </tr>`).join('')
    : '<tr><td colspan="4">No statements loaded yet.</td></tr>';
}

function describeTransferChanges(transfers) {
  const stats = transfers || {};
  return `${stats.changed || 0} movements updated, ${stats.possible || 0} to review`;
}

async function handleOwnerIdentitySubmit(event) {
  event.preventDefault();
  const kindSelect = document.getElementById('ownerIdentityKind');
  const valueInput = document.getElementById('ownerIdentityValue');
  const submitBtn = document.getElementById('ownerIdentitySubmitBtn');
  submitBtn.disabled = true;
  try {
    const data = await requestJson('/api/owner_identities', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ kind: kindSelect.value, value: valueInput.value })
    });
    valueInput.value = '';
    showInlineFeedback('ownerIdentityFeedback', `Saved: ${describeTransferChanges(data.transfers)}`);
    refreshAllViewsAfterIntake(data.charts || null);
    await loadOwnTransferSettings();
  } catch (err) {
    showInlineFeedback('ownerIdentityFeedback', err.message, true);
  } finally {
    submitBtn.disabled = false;
  }
}

async function deleteOwnerIdentity(identityId, btnEl) {
  btnEl.disabled = true;
  try {
    const data = await requestJson(`/api/owner_identities/${identityId}`, { method: 'DELETE' });
    showInlineFeedback('ownerIdentityFeedback', `Deleted: ${describeTransferChanges(data.transfers)}`);
    refreshAllViewsAfterIntake(data.charts || null);
    await loadOwnTransferSettings();
  } catch (err) {
    btnEl.disabled = false;
    showInlineFeedback('ownerIdentityFeedback', err.message, true);
  }
}

async function reprocessStatement(btnEl) {
  btnEl.disabled = true;
  btnEl.textContent = 'Reprocessing...';
  try {
    const data = await requestJson(
      `/api/statements/${encodeURIComponent(btnEl.dataset.fileId)}/reprocess`,
      { method: 'POST' }
    );
    showInlineFeedback('statementsFeedback', data.message);
    refreshAllViewsAfterIntake(data.charts || null);
    await loadOwnTransferSettings();
  } catch (err) {
    btnEl.disabled = false;
    btnEl.textContent = 'Reprocess';
    showInlineFeedback('statementsFeedback', err.message, true);
  }
}

// ==========================================================================
// DUPLICATE CARD MOVEMENTS (INT-001 c7)
// ==========================================================================
function duplicateCells(row) {
  const amount = formatNativeAmount(row.amount, row.currency);
  const card = [row.bank, row.card_network].filter(Boolean).join(' ').toUpperCase();
  return `<td style="white-space: nowrap;">${escapeHtml(row.date)}</td><td>${escapeHtml(card)}</td><td>${escapeHtml(row.description)}</td><td style="white-space: nowrap;">${escapeHtml(amount.currency)} ${escapeHtml(amount.formatted)}</td>`;
}

function duplicateTable(title, headers, rows) {
  return `<div style="font-weight: 600; font-size: 13px; margin: 12px 0 6px;">${title}</div>
    <div class="rules-table-wrapper"><table class="rules-table">
      <thead><tr>${headers.map(h => `<th>${h}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody>
    </table></div>`;
}

function renderDuplicates(data) {
  const root = document.getElementById('duplicatesBody');
  if (!root) return;
  const base = ['Date', 'Card', 'Description', 'Amount'];
  const parts = [];
  if (data.certain.length) {
    parts.push(duplicateTable(
      `${data.certain.length} certain ${data.certain.length === 1 ? 'duplicate' : 'duplicates'}
       <button type="button" class="btn-primary" style="margin-left: 10px;" onclick="changeDuplicates(this, '/api/duplicates/clean')">Remove duplicates</button>`,
      [...base, 'Kept from', 'Removed from'],
      data.certain.map(({ keep, extra }) => `<tr>${duplicateCells(extra)}<td>${escapeHtml(keep.file_name)}</td><td>${escapeHtml(extra.file_name)}</td></tr>`)
    ));
  }
  if (data.unclear.length) {
    parts.push(duplicateTable(
      `${data.unclear.length} to review: same card, date, and amount, but not clearly the same movement`,
      [...base, 'File', 'Action'],
      data.unclear.flatMap(({ keep, extra }) => [
        `<tr>${duplicateCells(keep)}<td>${escapeHtml(keep.file_name)}</td><td rowspan="2">
          <button type="button" class="btn-secondary" onclick="changeDuplicates(this, '/api/duplicates/resolve', { action: 'remove', keep_id: ${Number(keep.id)}, extra_id: ${Number(extra.id)} })">Same: keep the first</button>
          <button type="button" class="btn-secondary" onclick="changeDuplicates(this, '/api/duplicates/resolve', { action: 'keep', keep_id: ${Number(keep.id)}, extra_id: ${Number(extra.id)} })">Different: keep both</button></td></tr>`,
        `<tr>${duplicateCells(extra)}<td>${escapeHtml(extra.file_name)}</td></tr>`
      ])
    ));
  }
  if (data.removed.length) {
    parts.push(`<details style="margin-top: 12px; font-size: 13px;"><summary>${data.removed.length} removed</summary>${duplicateTable('',
      [...base, 'Removed from', 'Kept from', 'Action'],
      data.removed.map(item => `<tr>${duplicateCells(item.transaction)}<td>${escapeHtml(item.transaction.file_name)}</td><td>${escapeHtml(item.kept_file_name || '—')}</td>
        <td><button type="button" class="btn-secondary" onclick="changeDuplicates(this, '/api/duplicates/${Number(item.id)}/restore')">Restore</button></td></tr>`)
    )}</details>`);
  }
  root.innerHTML = parts.join('') || '<div class="budget-empty-note">No duplicates found.</div>';
}

async function changeDuplicates(btnEl, url, body = {}) {
  btnEl.disabled = true;
  try {
    const data = await requestJson(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    renderDuplicates(data);
    showInlineFeedback('duplicatesFeedback', data.removed_count === undefined ? 'Saved' : `${data.removed_count} removed`);
    refreshAllViewsAfterIntake();
    await loadOwnTransferSettings();
  } catch (err) {
    btnEl.disabled = false;
    showInlineFeedback('duplicatesFeedback', err.message, true);
  }
}
