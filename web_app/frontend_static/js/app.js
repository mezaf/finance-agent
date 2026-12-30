// js/app.js — Primary 7-tab view router, global modal Escape bindings & page bootstrap (INT-007 & INT-008)

function switchView(view) {
  if (view === 'home' || view === 'triage' || view === 'debt' || view === 'leakage' || view === 'investments' || view === 'projects') {
    activeView = view;
  } else {
    activeView = 'dashboard';
  }

  const dashboardEl = document.getElementById('dashboardView');
  const leakageEl = document.getElementById('leakageView');
  const investmentsEl = document.getElementById('investmentsView');
  const debtEl = document.getElementById('debtView');
  const triageEl = document.getElementById('triageView');
  const dashBtn = document.getElementById('navDashboardBtn');
  const leakageBtn = document.getElementById('navLeakageBtn');
  const investmentsBtn = document.getElementById('navInvestmentsBtn');
  const debtBtn = document.getElementById('navDebtBtn');
  const triageBtn = document.getElementById('navTriageBtn');

  // The month overview is always in pesos, at each month's own rate
  const currencyToggle = document.querySelector('.currency-controls .currency-toggle');
  if (currencyToggle) currencyToggle.style.display = activeView === 'home' || activeView === 'projects' ? 'none' : '';

  const panels = [
    [document.getElementById('homeView'), document.getElementById('navHomeBtn'), activeView === 'home', 'flex'],
    [dashboardEl, dashBtn, activeView === 'dashboard', 'grid'],
    [leakageEl, leakageBtn, activeView === 'leakage', 'flex'],
    [investmentsEl, investmentsBtn, activeView === 'investments', 'flex'],
    [debtEl, debtBtn, activeView === 'debt', 'flex'],
    [document.getElementById('projectsView'), document.getElementById('navProjectsBtn'), activeView === 'projects', 'flex'],
    [triageEl, triageBtn, activeView === 'triage', 'flex']
  ];

  panels.forEach(([el, btn, isActive, displayMode]) => {
    if (el) el.style.display = isActive ? displayMode : 'none';
    if (btn) {
      btn.classList.toggle('active', isActive);
      btn.setAttribute('aria-selected', isActive ? 'true' : 'false');
    }
  });

  if (activeView === 'home') {
    fetchAndRenderHome();
  } else if (activeView === 'triage') {
    loadTriageAndRules();
    loadOwnTransferSettings();
  } else if (activeView === 'leakage') {
    fetchAndRenderLeakage();
  } else if (activeView === 'investments') {
    fetchAndRenderInvestments();
  } else if (activeView === 'projects') {
    fetchAndRenderProjects();
  } else if (activeView === 'debt') {
    fetchAndRenderNetWorth();
    fetchAndRenderDebt({ silent: true });
    setTimeout(resizeDashboardCharts, 60);
  } else {
    setTimeout(resizeDashboardCharts, 50);
  }
  updateFilterUI();
}

function refreshAllViewsAfterIntake(chartsPayload = null) {
  if (chartsPayload) {
    applyChartsPayload(chartsPayload);
  }
  if (activeView === 'home') fetchAndRenderHome();
  fetchAndRenderLiveCharts();
  fetchAndRenderBudget({ silent: true });
  fetchAndRenderLeakage({ silent: true });
  loadTriageAndRules({ silent: true });
  if (activeView === 'investments' || investmentsSummary) {
    fetchAndRenderInvestments({ silent: true });
  }
  if (activeView === 'debt' || debtSummaryData || netWorthData) {
    fetchAndRenderDebt({ silent: true });
    fetchAndRenderNetWorth({ silent: true });
  }
}

document.addEventListener('DOMContentLoaded', () => {
  try {
    const rawJsonEl = document.getElementById('initial-data');
    if (rawJsonEl) {
      rawDataset = JSON.parse(rawJsonEl.textContent);
    }
  } catch (e) {
    console.error('Failed to parse initial JSON dataset:', e);
  }

  resetRateDateInputsToToday();
  restoreChatMessagesUI();

  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape') return;

    const modalClosers = [
      ['ratesModal', closeRatesModal],
      ['budgetTargetModal', closeBudgetTargetModal],
      ['manualEntryModal', closeManualEntryModal],
      ['debtModal', closeDebtModal],
      ['debtPaymentModal', closeDebtPaymentModal],
      ['accountModal', closeAccountModal],
      ['checkinModal', closeCheckinModal],
      ['ruleConflictModal', closeRuleConflictModal],
      ['investmentModal', closeInvestmentModal],
      ['investmentEventModal', closeInvestmentEventModal],
      ['investmentCheckinModal', closeInvestmentCheckinModal]
    ];

    modalClosers.forEach(([id, closeFn]) => {
      const modal = document.getElementById(id);
      if (modal && modal.classList.contains('open')) {
        closeFn();
      }
    });
  });

  // Fetch live data from backend SQL queries, budget overview, leakage count, triage badge count, and manual rates
  setAppStatus('loading', 'Loading charts...');
  updateCurrencyToggleUI();
  updateAccountScopeUI();
  updateNetWorthScopeUI();
  switchView('home');
  fetchAndRenderLiveCharts();
  fetchAndRenderBudget({ silent: true });
  fetchAndRenderLeakage({ silent: true });
  loadTriageAndRules({ silent: true });
  loadRatesData({ silent: true });
  setupDragAndDrop();

  // In Auto, change at the right hour even if the page stays open or the computer was asleep
  updateThemeUI();
  setInterval(refreshTheme, 60 * 1000);
  document.addEventListener('visibilitychange', refreshTheme);
});
