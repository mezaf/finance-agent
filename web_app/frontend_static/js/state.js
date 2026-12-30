// js/state.js — Shared Financial Trust palette, state & formatting utilities

// ==========================================================================
// FIXED CATEGORY COLOR PALETTE (Strict Financial Trust Rules)
// ==========================================================================
const CATEGORY_COLORS = {
  // 70% Needs / Fixed Pays (Blue Family)
  "Supermarket": "var(--chart-navy)",
  "Utilities": "var(--chart-blue)",
  "Insurance": "var(--chart-sky)",
  "House Loan": "var(--chart-navy-active)",
  "Housing/Rent": "var(--chart-periwinkle)",
  "Health": "var(--chart-cyan)",
  "Taxes/Fees": "var(--chart-ice)",
  
  // 20% Savings & Invest (Green Family)
  "Savings": "var(--chart-green)",
  "Investment": "var(--chart-sage)",
  "Retirement & Life Insurance": "var(--chart-jade)",
  "Car Plan": "var(--chart-mint)",

  // 10% Leisure & Others (Warm Neutral Family)
  "Leisure": "var(--chart-amber)",
  "Streaming": "var(--chart-gold)",
  "Food Delivery": "var(--chart-tan)",
  "Other/Uncategorized": "var(--chart-stone)",

  // Outside Budget
  "Salary": "var(--chart-green)",
  "Transfer": "var(--chart-slate)"
};

const MACRO_GROUP_COLORS = {
  "70% Needs/Fixed Pays": "var(--chart-navy)",
  "20% Savings & Invest": "var(--chart-green)",
  "10% Leisure & Others": "var(--chart-amber)"
};

// Plotly cannot read CSS variables, so give it the color each one has in the current theme.
function themedColors(value) {
  if (Array.isArray(value)) return value.map(themedColors);
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, themedColors(item)]));
  }
  const name = typeof value === 'string' && /^var\((--[a-z-]+)\)$/.exec(value);
  return name ? getComputedStyle(document.documentElement).getPropertyValue(name[1]).trim() : value;
}

// State Variables
let rawDataset = {};
let activeMonthFilter = null;
let activeMacroFilter = null;
let activeConvertTo = null; // null (native ARS+USD) | 'USD' | 'ARS'
let activeAccountScope = 'all'; // 'all' | 'tdc'
let activeView = 'home';
let isPanelOpen = false;
let lastUploadedFileId = null;
let chatHistory = [];
const CHAT_HISTORY_STORAGE_KEY = 'finance_agent_chat_history';
const MAX_CHAT_HISTORY_TURNS = 20;
let statusResetTimer = null;

// Manual FX & UVA Rates State (INT-002)
let fxRatesList = [];
let latestFxRate = null;
let uvaRatesList = [];
let latestUvaRate = null;
let activeRatesModalTab = 'fx';

// Cash Flow, Budget Targets & Manual Entries State (INT-003)
let budgetOverview = null;
let budgetTargetsList = [];
let budgetMacroGroupList = [
  "70% Needs/Fixed Pays",
  "20% Savings & Invest",
  "10% Leisure & Others"
];
let manualTransactionsList = [];

// Debt & UVA Loan Monitor State (INT-004)
let debtSummaryData = null;
let activeDebtPaymentsLoan = null;
let activeDebtPaymentsList = [];

// Net Worth & Balance Check-In State (INT-005)
let netWorthData = null;
let recentSnapshotsList = [];

// Investments & Two-Tier Wealth Portfolio State (INT-008)
let netWorthScope = 'total'; // 'total' | 'liquid'
let investmentsSummary = null;
let investmentsFilter = 'all'; // 'all' | 'stock' | 'bond' | 'retirement' | 'real_estate'
let activeInvestmentsList = [];
let investmentsModalVehicleType = 'stock';

// Money Leakage & Local Semantic Search State (INT-006)
let leakageData = null;
let activeLeakageSignalFilter = 'all';
let showAcknowledgedLeakage = false;

// Triage & Rules State (INT-001)
let uncategorizedTransactions = []; // every movement waiting for review, both lists
let activeTriageGroup = 'spending'; // 'spending' | 'other'
const MAX_TRIAGE_ROWS = 100;
const OUTSIDE_BUDGET_GROUP = 'Outside Budget';
let categoryRules = [];
let categoryToMacroMap = {
  "Supermarket": "70% Needs/Fixed Pays",
  "Utilities": "70% Needs/Fixed Pays",
  "Insurance": "70% Needs/Fixed Pays",
  "Housing/Rent": "70% Needs/Fixed Pays",
  "Health": "70% Needs/Fixed Pays",
  "Taxes/Fees": "70% Needs/Fixed Pays",
  "Savings": "20% Savings & Invest",
  "Investment": "20% Savings & Invest",
  "House Loan": "70% Needs/Fixed Pays",
  "Retirement & Life Insurance": "20% Savings & Invest",
  "Car Plan": "20% Savings & Invest",
  "Leisure": "10% Leisure & Others",
  "Streaming": "10% Leisure & Others",
  "Food Delivery": "10% Leisure & Others",
  "Other/Uncategorized": "10% Leisure & Others",
  "Salary": OUTSIDE_BUDGET_GROUP,
  "Transfer": OUTSIDE_BUDGET_GROUP
};
let availableFlowTypes = ["expense", "income", "refund", "transfer", "investment_move"];

const FLOW_TYPE_LABELS = {
  expense: "Expense",
  income: "Income",
  refund: "Refund",
  transfer: "Transfer",
  investment_move: "Investment Move"
};

// ==========================================================================
// GLOBAL STATUS MANAGEMENT
// ==========================================================================
function setAppStatus(state, text) {
  const el = document.getElementById('globalStatus');
  const textEl = document.getElementById('globalStatusText');
  el.className = 'global-status ' + state;
  textEl.textContent = text;

  // Auto-revert success/error back to idle after 4s
  if (statusResetTimer) clearTimeout(statusResetTimer);
  if (state === 'success' || state === 'error') {
    statusResetTimer = setTimeout(() => setAppStatus('idle', 'Ready'), 4000);
  }
}

function formatFlowTypeLabel(flowType) {
  if (!flowType) return 'Auto';
  return FLOW_TYPE_LABELS[flowType] || flowType.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase());
}

function formatNativeAmount(amount, currency) {
  const num = Number(amount);
  const safeNum = Number.isFinite(num) ? num : 0;
  const cur = (currency || 'ARS').toUpperCase();
  const formatted = safeNum.toLocaleString(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2
  });
  return { currency: cur, formatted, isCredit: safeNum > 0 };
}

function showInlineFeedback(elementId, message, isError = false) {
  const el = document.getElementById(elementId);
  if (!el) return;
  el.textContent = message;
  el.classList.toggle('error', Boolean(isError));
  el.classList.add('visible');
  clearTimeout(el._hideTimer);
  el._hideTimer = setTimeout(() => {
    el.classList.remove('visible');
  }, 5000);
}

function formatRateNumber(val) {
  const num = Number(val);
  if (!Number.isFinite(num)) return '—';
  const hasDecimals = Math.abs(num - Math.round(num)) > 0.001;
  return num.toLocaleString(undefined, {
    minimumFractionDigits: hasDecimals ? 2 : 0,
    maximumFractionDigits: 2
  });
}

function getTodayIsoDate() {
  const now = new Date();
  const yyyy = now.getFullYear();
  const mm = String(now.getMonth() + 1).padStart(2, '0');
  const dd = String(now.getDate()).padStart(2, '0');
  return `${yyyy}-${mm}-${dd}`;
}

function formatCurrencyScalar(amount, currency) {
  const num = Number(amount);
  const safeNum = Number.isFinite(num) ? num : 0;
  const cur = (currency || 'ARS').toUpperCase();
  const formatted = safeNum.toLocaleString(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2
  });
  return `${cur} ${formatted}`;
}

function formatSignedPct(val) {
  const num = Number(val);
  if (!Number.isFinite(num)) return '—';
  const sign = num > 0 ? '+' : '';
  return `${sign}${num.toFixed(2)}%`;
}

function formatSignedCurrency(val, currency) {
  const num = Number(val);
  if (!Number.isFinite(num)) return '—';
  const sign = num > 0 ? '+' : (num < 0 ? '-' : '');
  return `${sign}${formatCurrencyScalar(Math.abs(num), currency)}`;
}

function formatSignedCurrencyClean(amount, currency) {
  const num = Number(amount);
  const safeNum = Number.isFinite(num) ? num : 0;
  const cur = (currency || 'ARS').toUpperCase();
  const absFormatted = Math.abs(safeNum).toLocaleString(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2
  });
  if (safeNum < 0) return `-${cur} ${absFormatted}`;
  return `${cur} ${absFormatted}`;
}

function isPdfSourceName(src) {
  const s = String(src || '').trim().toLowerCase();
  if (!s || s === 'manual' || s === 'manual_debt' || s === 'manual_entry') return false;
  return s.endsWith('.pdf');
}

function renderSourceCitationMarkup(sourceFiles) {
  const files = Array.isArray(sourceFiles) ? [...new Set(sourceFiles.filter(Boolean))] : [];
  if (!files.length) return '<span style="color: var(--color-text-secondary);">No source cited</span>';
  return files.slice(0, 6).map(src => {
    if (isPdfSourceName(src)) {
      return `<a class="triage-pdf-link" href="/api/source_pdf?name=${encodeURIComponent(src)}" target="_blank" rel="noopener" title="Open source statement PDF">${escapeHtml(src)}</a>`;
    }
    return `<span class="rule-pill">${escapeHtml(src)}</span>`;
  }).join(' ');
}

function escapeHtml(value) {
  return (value == null ? '' : String(value))
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}
