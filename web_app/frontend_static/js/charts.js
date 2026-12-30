// js/charts.js — Plotly.js charts, currency/FX/UVA rates & 20/70/10 budgeting

// Fetch live SQL chart data from /api/charts
async function fetchAndRenderLiveCharts(
  month = activeMonthFilter,
  macroGroup = activeMacroFilter,
  convertTo = activeConvertTo,
  accountScope = activeAccountScope
) {
  activeMonthFilter = month;
  activeMacroFilter = macroGroup;
  activeConvertTo = convertTo || null;
  activeAccountScope = (accountScope === 'tdc') ? 'tdc' : 'all';
  updateFilterUI();
  updateCurrencyToggleUI();
  updateAccountScopeUI();
  setAppStatus('loading', 'Loading charts...');

  let url = "/api/charts";
  const params = new URLSearchParams();
  if (month) params.append("month", month);
  if (macroGroup) params.append("macro_group", macroGroup);
  if (activeConvertTo) params.append("convert_to", activeConvertTo);
  if (activeAccountScope) params.append("account_scope", activeAccountScope);
  if (params.toString()) url += "?" + params.toString();

  try {
    const res = await fetch(url);
    if (res.ok) {
      const liveData = await res.json();
      rawDataset.mode = liveData.mode || "native";
      rawDataset.currency = liveData.currency || null;
      rawDataset.fx_applied = liveData.fx_applied || null;
      rawDataset.fx_missing = Boolean(liveData.fx_missing);
      if (liveData.monthly_expenses) rawDataset.monthly_expenses = liveData.monthly_expenses;
      if (liveData.macro_groups) rawDataset.macro_groups = liveData.macro_groups;
      if (liveData.category_sunburst) rawDataset.category_sunburst = liveData.category_sunburst;
      if (liveData.installments) rawDataset.installments = liveData.installments;
      setAppStatus('success', rawDataset.fx_missing ? 'Add FX rate to convert' : 'Charts updated');
    } else {
      setAppStatus('error', 'Failed to load charts');
    }
  } catch (e) {
    console.warn("Could not fetch live API charts, falling back to local state:", e);
    setAppStatus('idle', 'Offline mode');
  }

  updateRatesHeaderIndicator();
  renderAllCharts();
}

// ==========================================================================
// CHART RENDERING ENGINE (Plotly.js)
// ==========================================================================
let plotlyRetryCount = 0;

function renderAllCharts() {
  if (typeof Plotly === 'undefined') {
    if (plotlyRetryCount < 10) {
      plotlyRetryCount++;
      console.warn(`Plotly library not ready yet (attempt ${plotlyRetryCount}/10). Retrying in 300ms...`);
      setTimeout(renderAllCharts, 300);
      return;
    } else {
      console.error("Plotly library failed to load from CDNs.");
      return;
    }
  }

  renderMonthlyExpensesChart();
  renderMacroGroupsChart();
  renderCategorySunburstChart();
  renderInstallmentsChart();
  updateFilterUI();
}

function getOrderedCurrenciesFromMap(byCurrency) {
  if (!byCurrency || typeof byCurrency !== 'object') return [];
  const nonEmpty = Object.keys(byCurrency).filter(curr => {
    const bucket = byCurrency[curr];
    if (Array.isArray(bucket)) return bucket.length > 0;
    if (bucket && Array.isArray(bucket.ids)) return bucket.ids.length > 0;
    return false;
  });
  const preferred = ['ARS', 'USD'];
  return nonEmpty.sort((a, b) => {
    const idxA = preferred.indexOf(a);
    const idxB = preferred.indexOf(b);
    if (idxA !== -1 && idxB !== -1) return idxA - idxB;
    if (idxA !== -1) return -1;
    if (idxB !== -1) return 1;
    return a.localeCompare(b);
  });
}

// Slices are light in dark mode, so their labels must be dark (Plotly's own choice is hard to read).
function sliceStyle(type) {
  if (document.documentElement.dataset.theme !== 'dark') return {};
  const font = { color: 'var(--color-bg)' };
  // In a sunburst, a slice that fills the whole circle takes the outside font
  return type === 'sunburst'
    ? { insidetextfont: font, outsidetextfont: font, leaf: { opacity: 1 } }
    : { insidetextfont: font };
}

function buildSunburstColors(ids, parents) {
  return ids.map((id, index) => {
    const parent = parents[index];
    const catName = (parent === "") ? id : parent;
    return CATEGORY_COLORS[catName] || CATEGORY_COLORS[id] || "var(--chart-stone)";
  });
}

// 1. Monthly Expenses Column Chart (Dual-Currency Native vs. Unified Converted)
function renderMonthlyExpensesChart() {
  const chartObj = rawDataset.monthly_expenses || {};
  const mode = chartObj.mode || rawDataset.mode || 'native';
  const byCurrency = chartObj.by_currency || {};
  const activeCurrencies = getOrderedCurrenciesFromMap(byCurrency);

  let traces = [];
  let layout = {};

  if (mode === 'native' && activeCurrencies.length > 1) {
    const arsRows = byCurrency.ARS || [];
    const usdRows = byCurrency.USD || [];
    const monthSet = new Set([
      ...arsRows.map(d => d.month),
      ...usdRows.map(d => d.month)
    ]);
    const allMonths = Array.from(monthSet).sort();

    const arsMap = Object.fromEntries(arsRows.map(d => [d.month, d.total]));
    const usdMap = Object.fromEntries(usdRows.map(d => [d.month, d.total]));

    const arsColors = allMonths.map(m => (m === activeMonthFilter ? 'var(--chart-navy-active)' : 'var(--chart-navy)'));
    const usdColors = allMonths.map(m => (m === activeMonthFilter ? 'var(--chart-teal-active)' : 'var(--chart-teal)'));

    traces = [
      {
        x: allMonths,
        y: allMonths.map(m => (arsMap[m] != null ? arsMap[m] : null)),
        name: 'ARS',
        type: 'bar',
        yaxis: 'y',
        offsetgroup: 'ARS',
        marker: { color: arsColors, cornerradius: 4 },
        hovertemplate: '<b>%{x} (ARS)</b><br>ARS %{y:,.2f}<extra></extra>'
      },
      {
        x: allMonths,
        y: allMonths.map(m => (usdMap[m] != null ? usdMap[m] : null)),
        name: 'USD',
        type: 'bar',
        yaxis: 'y2',
        offsetgroup: 'USD',
        marker: { color: usdColors, cornerradius: 4 },
        hovertemplate: '<b>%{x} (USD)</b><br>USD %{y:,.2f}<extra></extra>'
      }
    ];

    layout = {
      barmode: 'group',
      margin: { l: 72, r: 72, t: 24, b: 35 },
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
    const expensesData = chartObj.data || [];
    const xMonths = expensesData.map(d => d.month);
    const yTotals = expensesData.map(d => d.total);
    const curr = chartObj.currency || activeCurrencies[0] || (expensesData[0] && expensesData[0].currency) || 'ARS';
    const barBaseColor = (curr === 'USD' && mode === 'native') ? 'var(--chart-teal)' : 'var(--chart-navy)';
    const barActiveColor = (curr === 'USD' && mode === 'native') ? 'var(--chart-teal-active)' : 'var(--chart-navy-active)';
    const colors = xMonths.map(m => (m === activeMonthFilter ? barActiveColor : barBaseColor));

    traces = [
      {
        x: xMonths,
        y: yTotals,
        name: curr,
        type: 'bar',
        marker: { color: colors, cornerradius: 4 },
        hovertemplate: `<b>%{x}</b><br>${curr} %{y:,.2f}<extra></extra>`
      }
    ];

    layout = {
      margin: { l: 72, r: 15, t: 12, b: 35 },
      paper_bgcolor: 'rgba(0,0,0,0)',
      plot_bgcolor: 'rgba(0,0,0,0)',
      font: { family: 'Inter', size: 11, color: 'var(--color-text-primary)' },
      xaxis: { type: 'category', gridcolor: 'var(--color-border)' },
      yaxis: { gridcolor: 'var(--color-border)', tickprefix: `${curr} ` }
    };
  }

  Plotly.react('monthlyExpensesChart', themedColors(traces), themedColors(layout), { displayModeBar: false, responsive: true });

  const monthlyChartEl = document.getElementById('monthlyExpensesChart');
  if (monthlyChartEl && !monthlyChartEl.dataset.plotlyClickBound) {
    monthlyChartEl.dataset.plotlyClickBound = '1';
    monthlyChartEl.on('plotly_click', data => {
    if (data.points && data.points[0]) {
      const clickedMonth = data.points[0].x;
      const newMonth = (activeMonthFilter === clickedMonth) ? null : clickedMonth;
      fetchAndRenderLiveCharts(newMonth, activeMacroFilter, activeConvertTo, activeAccountScope);
      fetchAndRenderBudget({ silent: true });
    }
    });
  }
}

// 2. Macro Groups Pie Chart (Side-by-Side ARS/USD Donuts in Native Mode)
function renderMacroGroupsChart() {
  const chartObj = rawDataset.macro_groups || {};
  const mode = chartObj.mode || rawDataset.mode || 'native';
  const byCurrency = chartObj.by_currency || {};
  const hasBothNative = mode === 'native' && Array.isArray(byCurrency.ARS) && byCurrency.ARS.length > 0 && Array.isArray(byCurrency.USD) && byCurrency.USD.length > 0;

  let traces = [];
  let annotations = [];

  if (hasBothNative) {
    const arsRows = byCurrency.ARS;
    const usdRows = byCurrency.USD;

    traces = [
      {
        name: 'ARS',
        labels: arsRows.map(d => d.macro_group),
        values: arsRows.map(d => d.total),
        type: 'pie',
        ...sliceStyle('pie'),
        hole: 0.48,
        domain: { x: [0, 0.46] },
        marker: { colors: arsRows.map(d => MACRO_GROUP_COLORS[d.macro_group] || 'var(--chart-stone)') },
        textinfo: 'percent',
        hovertemplate: '<b>%{label} (ARS)</b><br>ARS %{value:,.2f} (%{percent})<extra></extra>'
      },
      {
        name: 'USD',
        labels: usdRows.map(d => d.macro_group),
        values: usdRows.map(d => d.total),
        type: 'pie',
        ...sliceStyle('pie'),
        hole: 0.48,
        domain: { x: [0.54, 1.0] },
        marker: { colors: usdRows.map(d => MACRO_GROUP_COLORS[d.macro_group] || 'var(--chart-stone)') },
        textinfo: 'percent',
        hovertemplate: '<b>%{label} (USD)</b><br>USD %{value:,.2f} (%{percent})<extra></extra>'
      }
    ];

    annotations = [
      {
        text: '<b>ARS</b>',
        x: 0.23,
        y: 0.5,
        xanchor: 'center',
        yanchor: 'middle',
        showarrow: false,
        font: { size: 12, color: 'var(--chart-navy)', family: 'Inter' }
      },
      {
        text: '<b>USD</b>',
        x: 0.77,
        y: 0.5,
        xanchor: 'center',
        yanchor: 'middle',
        showarrow: false,
        font: { size: 12, color: 'var(--chart-teal)', family: 'Inter' }
      }
    ];
  } else {
    const activeCurrencies = getOrderedCurrenciesFromMap(byCurrency);
    const macroData = chartObj.data || [];
    const curr = chartObj.currency || activeCurrencies[0] || (macroData[0] && macroData[0].currency) || 'ARS';
    const labels = macroData.map(d => d.macro_group);
    const values = macroData.map(d => d.total);
    const colors = labels.map(l => MACRO_GROUP_COLORS[l] || 'var(--chart-stone)');

    traces = [
      {
        name: curr,
        labels: labels,
        values: values,
        type: 'pie',
        ...sliceStyle('pie'),
        hole: 0.48,
        marker: { colors: colors },
        textinfo: 'percent',
        hovertemplate: `<b>%{label}</b><br>${curr} %{value:,.2f} (%{percent})<extra></extra>`
      }
    ];

    if (labels.length > 0) {
      annotations = [
        {
          text: `<b>${curr}</b>`,
          x: 0.5,
          y: 0.5,
          xanchor: 'center',
          yanchor: 'middle',
          showarrow: false,
          font: { size: 12, color: 'var(--chart-navy)', family: 'Inter' }
        }
      ];
    }
  }

  const layout = {
    margin: { l: 15, r: 15, t: 10, b: 14 },
    paper_bgcolor: 'rgba(0,0,0,0)',
    plot_bgcolor: 'rgba(0,0,0,0)',
    font: { family: 'Inter', size: 11, color: 'var(--color-text-primary)' },
    showlegend: true,
    legend: { orientation: 'h', y: -0.1 },
    annotations: annotations
  };

  Plotly.react('macroGroupsChart', themedColors(traces), themedColors(layout), { displayModeBar: false, responsive: true });

  const macroChartEl = document.getElementById('macroGroupsChart');
  if (macroChartEl && !macroChartEl.dataset.plotlyClickBound) {
    macroChartEl.dataset.plotlyClickBound = '1';
    macroChartEl.on('plotly_click', data => {
    if (data.points && data.points[0]) {
      const clickedMacro = data.points[0].label;
      const newMacro = (activeMacroFilter === clickedMacro) ? null : clickedMacro;
      fetchAndRenderLiveCharts(activeMonthFilter, newMacro, activeConvertTo, activeAccountScope);
    }
    });
  }
}

// 3. Category Sunburst Chart (Side-by-Side ARS & USD Subplots in Native Mode)
function renderCategorySunburstChart() {
  const chartObj = rawDataset.category_sunburst || {};
  const mode = chartObj.mode || rawDataset.mode || 'native';
  const byCurrency = chartObj.by_currency || {};
  const hasBothNative = mode === 'native'
    && byCurrency.ARS && Array.isArray(byCurrency.ARS.ids) && byCurrency.ARS.ids.length > 0
    && byCurrency.USD && Array.isArray(byCurrency.USD.ids) && byCurrency.USD.ids.length > 0;

  let traces = [];
  let annotations = [];

  if (hasBothNative) {
    const arsSun = byCurrency.ARS;
    const usdSun = byCurrency.USD;

    traces = [
      {
        type: 'sunburst',
        ...sliceStyle('sunburst'),
        name: 'ARS',
        domain: { x: [0, 0.48], y: [0, 0.9] },
        ids: [...arsSun.ids],
        labels: [...arsSun.labels],
        parents: [...arsSun.parents],
        values: [...arsSun.values],
        branchvalues: 'total',
        marker: { colors: buildSunburstColors(arsSun.ids, arsSun.parents) },
        hovertemplate: '<b>%{label} (ARS)</b><br>ARS %{value:,.2f}<extra></extra>'
      },
      {
        type: 'sunburst',
        ...sliceStyle('sunburst'),
        name: 'USD',
        domain: { x: [0.52, 1.0], y: [0, 0.9] },
        ids: [...usdSun.ids],
        labels: [...usdSun.labels],
        parents: [...usdSun.parents],
        values: [...usdSun.values],
        branchvalues: 'total',
        marker: { colors: buildSunburstColors(usdSun.ids, usdSun.parents) },
        hovertemplate: '<b>%{label} (USD)</b><br>USD %{value:,.2f}<extra></extra>'
      }
    ];

    annotations = [
      {
        text: '<b>ARS</b>',
        x: 0.24,
        y: 1.0,
        xanchor: 'center',
        yanchor: 'top',
        showarrow: false,
        font: { size: 11, color: 'var(--chart-navy)', family: 'Inter' }
      },
      {
        text: '<b>USD</b>',
        x: 0.76,
        y: 1.0,
        xanchor: 'center',
        yanchor: 'top',
        showarrow: false,
        font: { size: 11, color: 'var(--chart-teal)', family: 'Inter' }
      }
    ];
  } else {
    const activeCurrencies = getOrderedCurrenciesFromMap(byCurrency);
    const curr = chartObj.currency || activeCurrencies[0] || 'ARS';
    const sunburstObj = (mode === 'native' && activeCurrencies.length === 1 && byCurrency[activeCurrencies[0]])
      ? byCurrency[activeCurrencies[0]]
      : (chartObj.data || { ids: [], labels: [], parents: [], values: [] });

    const ids = [...(sunburstObj.ids || [])];
    const labels = [...(sunburstObj.labels || [])];
    const parents = [...(sunburstObj.parents || [])];
    const values = [...(sunburstObj.values || [])];

    traces = [
      {
        type: 'sunburst',
        ...sliceStyle('sunburst'),
        ids: ids,
        labels: labels,
        parents: parents,
        values: values,
        branchvalues: 'total',
        marker: { colors: buildSunburstColors(ids, parents) },
        hovertemplate: `<b>%{label}</b><br>${curr} %{value:,.2f}<extra></extra>`
      }
    ];
  }

  const layout = {
    margin: { l: 10, r: 10, t: hasBothNative ? 22 : 10, b: 10 },
    paper_bgcolor: 'rgba(0,0,0,0)',
    plot_bgcolor: 'rgba(0,0,0,0)',
    font: { family: 'Inter', size: 11, color: 'var(--color-text-primary)' },
    annotations: annotations
  };

  Plotly.react('categorySunburstChart', themedColors(traces), themedColors(layout), { displayModeBar: false, responsive: true });
}

// 4. Installments Over Time Stacked Column Chart (Dual-Currency Native vs. Unified Converted)
function renderInstallmentsChart() {
  const chartObj = rawDataset.installments || {};
  const mode = chartObj.mode || rawDataset.mode || 'native';
  const byCurrency = chartObj.by_currency || {};
  const hasBothNative = mode === 'native'
    && Array.isArray(byCurrency.ARS) && byCurrency.ARS.length > 0
    && Array.isArray(byCurrency.USD) && byCurrency.USD.length > 0;

  let traces = [];
  let layout = {};

  if (hasBothNative) {
    const arsRows = byCurrency.ARS;
    const usdRows = byCurrency.USD;
    const allMonths = Array.from(new Set([
      ...arsRows.map(d => d.month),
      ...usdRows.map(d => d.month)
    ])).sort();

    const mapSeries = (rows, type) => {
      const lookup = Object.fromEntries(rows.filter(d => d.type === type).map(d => [d.month, d.amount]));
      return allMonths.map(m => (lookup[m] != null ? lookup[m] : 0));
    };

    const arsBilled = mapSeries(arsRows, 'billed');
    const arsUpcoming = mapSeries(arsRows, 'upcoming');
    const usdBilled = mapSeries(usdRows, 'billed');
    const usdUpcoming = mapSeries(usdRows, 'upcoming');

    traces = [
      {
        x: allMonths,
        y: arsBilled,
        name: 'ARS Billed',
        type: 'bar',
        yaxis: 'y',
        offsetgroup: 'ARS',
        marker: { color: 'var(--chart-navy)', cornerradius: 3 },
        hovertemplate: '<b>%{x} (ARS Billed)</b><br>ARS %{y:,.2f}<extra></extra>'
      },
      {
        x: allMonths,
        y: arsUpcoming,
        base: arsBilled,
        name: 'ARS Upcoming',
        type: 'bar',
        yaxis: 'y',
        offsetgroup: 'ARS',
        marker: { color: 'var(--chart-amber)', cornerradius: 3 },
        hovertemplate: '<b>%{x} (ARS Upcoming)</b><br>ARS %{y:,.2f}<extra></extra>'
      },
      {
        x: allMonths,
        y: usdBilled,
        name: 'USD Billed',
        type: 'bar',
        yaxis: 'y2',
        offsetgroup: 'USD',
        marker: { color: 'var(--chart-teal)', cornerradius: 3 },
        hovertemplate: '<b>%{x} (USD Billed)</b><br>USD %{y:,.2f}<extra></extra>'
      },
      {
        x: allMonths,
        y: usdUpcoming,
        base: usdBilled,
        name: 'USD Upcoming',
        type: 'bar',
        yaxis: 'y2',
        offsetgroup: 'USD',
        marker: { color: 'var(--chart-gold)', cornerradius: 3 },
        hovertemplate: '<b>%{x} (USD Upcoming)</b><br>USD %{y:,.2f}<extra></extra>'
      }
    ];

    layout = {
      barmode: 'group',
      margin: { l: 72, r: 72, t: 24, b: 35 },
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
      legend: { orientation: 'h', x: 0, y: 1.18 }
    };
  } else {
    const activeCurrencies = getOrderedCurrenciesFromMap(byCurrency);
    const instData = chartObj.data || [];
    const curr = chartObj.currency || activeCurrencies[0] || (instData[0] && instData[0].currency) || 'ARS';

    const billedMonths = instData.filter(d => d.type === 'billed').map(d => d.month);
    const billedAmounts = instData.filter(d => d.type === 'billed').map(d => d.amount);

    const upcomingMonths = instData.filter(d => d.type === 'upcoming').map(d => d.month);
    const upcomingAmounts = instData.filter(d => d.type === 'upcoming').map(d => d.amount);

    traces = [
      {
        x: billedMonths,
        y: billedAmounts,
        name: `Historical Billed (${curr})`,
        type: 'bar',
        marker: { color: 'var(--chart-navy)', cornerradius: 4 },
        hovertemplate: `<b>%{x} (Billed)</b><br>${curr} %{y:,.2f}<extra></extra>`
      },
      {
        x: upcomingMonths,
        y: upcomingAmounts,
        name: `Projected Upcoming (${curr})`,
        type: 'bar',
        marker: { color: 'var(--chart-amber)', cornerradius: 4 },
        hovertemplate: `<b>%{x} (Upcoming)</b><br>${curr} %{y:,.2f}<extra></extra>`
      }
    ];

    layout = {
      barmode: 'stack',
      margin: { l: 72, r: 15, t: 16, b: 35 },
      paper_bgcolor: 'rgba(0,0,0,0)',
      plot_bgcolor: 'rgba(0,0,0,0)',
      font: { family: 'Inter', size: 11, color: 'var(--color-text-primary)' },
      xaxis: { type: 'category', gridcolor: 'var(--color-border)' },
      yaxis: { gridcolor: 'var(--color-border)', tickprefix: `${curr} ` },
      legend: { orientation: 'h', x: 0, y: 1.15 }
    };
  }

  Plotly.react('installmentsChart', themedColors(traces), themedColors(layout), { displayModeBar: false, responsive: true });
}

function redrawChartsForTheme() {
  if (typeof Plotly === 'undefined') return;
  [
    ['monthlyExpensesChart', renderMonthlyExpensesChart],
    ['macroGroupsChart', renderMacroGroupsChart],
    ['categorySunburstChart', renderCategorySunburstChart],
    ['installmentsChart', renderInstallmentsChart],
    ['netWorthTimelineChart', renderNetWorthTimelineChart]
  ].forEach(([id, render]) => {
    if (document.getElementById(id)?.data) render();
  });
  resizeDashboardCharts();
}

function updateThemeUI() {
  document.querySelectorAll('[data-theme-mode]').forEach(btn => {
    const isActive = btn.dataset.themeMode === themeMode;
    btn.classList.toggle('active', isActive);
    btn.setAttribute('aria-pressed', isActive ? 'true' : 'false');
  });
}

function refreshTheme() {
  if (applyTheme()) redrawChartsForTheme();
}

function setThemeMode(mode) {
  themeMode = mode;
  try {
    localStorage.setItem(THEME_STORAGE_KEY, mode);
  } catch (_) {
    // Storage is blocked: the choice lasts until the page is closed.
  }
  updateThemeUI();
  refreshTheme();
}

function resizeDashboardCharts() {
  if (typeof Plotly === 'undefined') return;
  if (activeView === 'dashboard') {
    ['monthlyExpensesChart', 'macroGroupsChart', 'categorySunburstChart', 'installmentsChart'].forEach(id => {
      const el = document.getElementById(id);
      if (el && el.data) {
        Plotly.Plots.resize(id);
      }
    });
  } else if (activeView === 'debt') {
    const nwEl = document.getElementById('netWorthTimelineChart');
    if (nwEl && nwEl.data) {
      Plotly.Plots.resize('netWorthTimelineChart');
    }
  }
}

function applyChartsPayload(charts) {
  if (!charts || typeof charts !== 'object') return;
  if (activeMonthFilter || activeMacroFilter || activeConvertTo || activeAccountScope !== 'all') {
    fetchAndRenderLiveCharts(activeMonthFilter, activeMacroFilter, activeConvertTo, activeAccountScope);
    return;
  }
  rawDataset.mode = charts.mode || 'native';
  rawDataset.currency = charts.currency || null;
  rawDataset.fx_applied = charts.fx_applied || null;
  rawDataset.fx_missing = Boolean(charts.fx_missing);
  if (charts.monthly_expenses) rawDataset.monthly_expenses = charts.monthly_expenses;
  if (charts.macro_groups) rawDataset.macro_groups = charts.macro_groups;
  if (charts.category_sunburst) rawDataset.category_sunburst = charts.category_sunburst;
  if (charts.installments) rawDataset.installments = charts.installments;
  updateRatesHeaderIndicator();
  renderAllCharts();
}

function updateFilterUI() {
  const filterPill = document.getElementById('filterPill');
  const filterPillText = document.getElementById('filterPillText');
  const resetBtn = document.getElementById('resetFiltersBtn');

  if (activeView !== 'dashboard') {
    filterPill.style.display = 'none';
    resetBtn.style.display = 'none';
    return;
  }

  let activeFilters = [];
  if (activeMonthFilter) activeFilters.push(`Month: ${activeMonthFilter}`);
  if (activeMacroFilter) activeFilters.push(`Group: ${activeMacroFilter}`);

  if (activeFilters.length > 0) {
    filterPillText.textContent = activeFilters.join(' | ');
    filterPill.style.display = 'flex';
    resetBtn.style.display = 'inline-block';
  } else {
    filterPill.style.display = 'none';
    resetBtn.style.display = 'none';
  }
}

function resetFilters() {
  fetchAndRenderLiveCharts(null, null, activeConvertTo, activeAccountScope);
  fetchAndRenderBudget({ silent: true });
}

// ==========================================================================
// CURRENCY TOGGLE & MANUAL FX / UVA RATES MODAL (INT-002)
// ==========================================================================

function resetRateDateInputsToToday() {
  const today = getTodayIsoDate();
  const fxDate = document.getElementById('fxDateInput');
  const uvaDate = document.getElementById('uvaDateInput');
  if (fxDate && !fxDate.value) fxDate.value = today;
  if (uvaDate && !uvaDate.value) uvaDate.value = today;
}

function updateCurrencyToggleUI() {
  const nativeBtn = document.getElementById('currToggleNative');
  const usdBtn = document.getElementById('currToggleUSD');
  const arsBtn = document.getElementById('currToggleARS');
  const mapping = [
    [nativeBtn, activeConvertTo === null],
    [usdBtn, activeConvertTo === 'USD'],
    [arsBtn, activeConvertTo === 'ARS']
  ];
  mapping.forEach(([btn, isActive]) => {
    if (!btn) return;
    btn.classList.toggle('active', isActive);
    btn.setAttribute('aria-pressed', isActive ? 'true' : 'false');
  });
}

function setCurrencyMode(convertTo) {
  const normalized = (convertTo === 'USD' || convertTo === 'ARS') ? convertTo : null;
  if (activeConvertTo === normalized) return;
  activeConvertTo = normalized;
  updateCurrencyToggleUI();
  fetchAndRenderLiveCharts(activeMonthFilter, activeMacroFilter, activeConvertTo, activeAccountScope);
  fetchAndRenderBudget({ silent: true });
  fetchAndRenderLeakage({ silent: true });
  if (activeView === 'investments' || investmentsSummary) {
    fetchAndRenderInvestments({ silent: true });
  }
  if (activeView === 'debt' || debtSummaryData || netWorthData) {
    fetchAndRenderDebt({ silent: true });
    fetchAndRenderNetWorth({ silent: true });
  }
}

function updateRatesHeaderIndicator() {
  const triggerBtn = document.getElementById('ratesModalTriggerBtn');
  const textEl = document.getElementById('ratesIndicatorText');
  if (!triggerBtn || !textEl) return;

  triggerBtn.classList.remove('converted', 'warning');

  if (rawDataset.fx_missing) {
    triggerBtn.classList.add('warning');
    textEl.textContent = 'Add FX Rate';
    triggerBtn.title = 'No manual FX rate saved yet — click to add one';
    return;
  }

  if (rawDataset.mode === 'converted' && rawDataset.fx_applied && rawDataset.fx_applied.rate) {
    const rateStr = formatRateNumber(rawDataset.fx_applied.rate);
    const dateStr = rawDataset.fx_applied.as_of_date || '';
    triggerBtn.classList.add('converted');
    textEl.textContent = dateStr ? `MEP $${rateStr} · ${dateStr}` : `MEP $${rateStr}`;
    triggerBtn.title = `Converting to ${rawDataset.currency || ''} at MEP $${rateStr} (${dateStr}) — click to manage rates`;
    return;
  }

  if (latestFxRate && latestFxRate.ars_per_usd_mep != null) {
    const rateStr = formatRateNumber(latestFxRate.ars_per_usd_mep);
    textEl.textContent = `Rates (MEP $${rateStr})`;
    triggerBtn.title = `Latest manual FX rate: MEP $${rateStr} (${latestFxRate.as_of_date || ''}) — click to manage FX & UVA rates`;
    return;
  }

  textEl.textContent = 'FX / UVA Rates';
  triggerBtn.title = 'Manage manual FX & UVA rates';
}

function openRatesModal(tab = 'fx') {
  const modal = document.getElementById('ratesModal');
  if (!modal) return;
  resetRateDateInputsToToday();
  switchRatesModalTab(tab === 'uva' ? 'uva' : 'fx');
  modal.classList.add('open');
  loadRatesData();
}

function closeRatesModal() {
  const modal = document.getElementById('ratesModal');
  if (!modal) return;
  modal.classList.remove('open');
  if (activeView === 'home') fetchAndRenderHome();
}

function handleRatesModalBackdropClick(event) {
  if (event.target && event.target.id === 'ratesModal') {
    closeRatesModal();
  }
}

function switchRatesModalTab(tab) {
  activeRatesModalTab = (tab === 'uva') ? 'uva' : 'fx';
  const fxBtn = document.getElementById('ratesTabFxBtn');
  const uvaBtn = document.getElementById('ratesTabUvaBtn');
  const fxPanel = document.getElementById('fxRatesPanel');
  const uvaPanel = document.getElementById('uvaRatesPanel');

  if (activeRatesModalTab === 'uva') {
    if (fxBtn) { fxBtn.classList.remove('active'); fxBtn.setAttribute('aria-selected', 'false'); }
    if (uvaBtn) { uvaBtn.classList.add('active'); uvaBtn.setAttribute('aria-selected', 'true'); }
    if (fxPanel) fxPanel.style.display = 'none';
    if (uvaPanel) uvaPanel.style.display = 'block';
  } else {
    if (uvaBtn) { uvaBtn.classList.remove('active'); uvaBtn.setAttribute('aria-selected', 'false'); }
    if (fxBtn) { fxBtn.classList.add('active'); fxBtn.setAttribute('aria-selected', 'true'); }
    if (uvaPanel) uvaPanel.style.display = 'none';
    if (fxPanel) fxPanel.style.display = 'block';
  }
}

async function loadRatesData(options = {}) {
  const silent = Boolean(options.silent);
  try {
    const [fxRes, uvaRes] = await Promise.all([
      fetch('/api/fx_rates'),
      fetch('/api/uva_rates')
    ]);

    if (fxRes.ok) {
      const fxData = await fxRes.json();
      fxRatesList = Array.isArray(fxData.rates) ? fxData.rates : [];
      latestFxRate = fxData.latest || null;
    }

    if (uvaRes.ok) {
      const uvaData = await uvaRes.json();
      uvaRatesList = Array.isArray(uvaData.rates) ? uvaData.rates : [];
      latestUvaRate = uvaData.latest || null;
    }

    updateRatesHeaderIndicator();
    renderFxRatesTable();
    renderUvaRatesTable();
  } catch (err) {
    console.warn('Could not fetch FX/UVA rates:', err);
    renderFxRatesTable();
    renderUvaRatesTable();
    if (!silent) {
      showInlineFeedback('fxRateFeedback', 'Could not load rates.', true);
    }
  }
}

function renderFxRatesTable() {
  const tbody = document.getElementById('fxRatesTableBody');
  if (!tbody) return;

  if (!fxRatesList.length) {
    tbody.innerHTML = `
      <tr>
        <td colspan="5" style="text-align: center; color: var(--color-text-secondary); padding: 16px;">
          No manual FX rates saved yet. Enter a MEP rate above to enable unified USD / ARS views.
        </td>
      </tr>`;
    return;
  }

  tbody.innerHTML = fxRatesList.map(rate => {
    const asOf = rate.as_of_date || '';
    const mepDisplay = `ARS ${formatRateNumber(rate.ars_per_usd_mep)}`;
    const officialDisplay = rate.ars_per_usd_official != null
      ? `ARS ${formatRateNumber(rate.ars_per_usd_official)}`
      : '—';
    const noteDisplay = rate.note || '—';

    return `
      <tr>
        <td style="font-variant-numeric: tabular-nums; font-weight: 600;">${escapeHtml(asOf)}</td>
        <td style="font-variant-numeric: tabular-nums; font-weight: 700; color: var(--color-primary);">${escapeHtml(mepDisplay)}</td>
        <td style="font-variant-numeric: tabular-nums; color: var(--color-text-secondary);">${escapeHtml(officialDisplay)}</td>
        <td style="color: var(--color-text-secondary);">${escapeHtml(noteDisplay)}</td>
        <td>
          <button type="button" class="btn-danger-ghost" data-rate-date="${escapeHtml(asOf)}" onclick="deleteFxRate(this.dataset.rateDate, this)">Delete</button>
        </td>
      </tr>`;
  }).join('');
}

function renderUvaRatesTable() {
  const tbody = document.getElementById('uvaRatesTableBody');
  if (!tbody) return;

  if (!uvaRatesList.length) {
    tbody.innerHTML = `
      <tr>
        <td colspan="4" style="text-align: center; color: var(--color-text-secondary); padding: 16px;">
          No manual UVA values saved yet. Add BCRA UVA index snapshots above.
        </td>
      </tr>`;
    return;
  }

  tbody.innerHTML = uvaRatesList.map(rate => {
    const asOf = rate.as_of_date || '';
    const uvaDisplay = `ARS ${formatRateNumber(rate.ars_per_uva)}`;
    const noteDisplay = rate.note || '—';

    return `
      <tr>
        <td style="font-variant-numeric: tabular-nums; font-weight: 600;">${escapeHtml(asOf)}</td>
        <td style="font-variant-numeric: tabular-nums; font-weight: 700; color: var(--color-secondary);">${escapeHtml(uvaDisplay)}</td>
        <td style="color: var(--color-text-secondary);">${escapeHtml(noteDisplay)}</td>
        <td>
          <button type="button" class="btn-danger-ghost" data-rate-date="${escapeHtml(asOf)}" onclick="deleteUvaRate(this.dataset.rateDate, this)">Delete</button>
        </td>
      </tr>`;
  }).join('');
}

async function handleSaveFxRate(event) {
  event.preventDefault();
  const dateInput = document.getElementById('fxDateInput');
  const mepInput = document.getElementById('fxMepInput');
  const officialInput = document.getElementById('fxOfficialInput');
  const noteInput = document.getElementById('fxNoteInput');
  const submitBtn = document.getElementById('saveFxRateBtn');

  const asOfDate = (dateInput.value || '').trim();
  const mepVal = parseFloat(mepInput.value);
  const officialRaw = (officialInput.value || '').trim();
  const note = (noteInput.value || '').trim();

  if (!asOfDate || !Number.isFinite(mepVal) || mepVal <= 0) {
    showInlineFeedback('fxRateFeedback', 'Valid date and positive MEP rate are required.', true);
    return;
  }

  const payload = {
    as_of_date: asOfDate,
    ars_per_usd_mep: mepVal
  };
  if (officialRaw !== '') {
    const officialVal = parseFloat(officialRaw);
    if (!Number.isFinite(officialVal) || officialVal <= 0) {
      showInlineFeedback('fxRateFeedback', 'Official rate must be a positive number.', true);
      return;
    }
    payload.ars_per_usd_official = officialVal;
  }
  if (note) {
    payload.note = note;
  }

  submitBtn.disabled = true;
  setAppStatus('loading', 'Saving FX rate...');

  try {
    const res = await fetch('/api/fx_rates', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to save FX rate.');
    }

    latestFxRate = data.latest || null;
    mepInput.value = '';
    officialInput.value = '';
    noteInput.value = '';

    showInlineFeedback('fxRateFeedback', `Saved MEP rate for ${asOfDate}`, false);
    setAppStatus('success', 'FX rate saved');
    await loadRatesData({ silent: true });
    if (activeConvertTo) {
      await Promise.all([
        fetchAndRenderLiveCharts(activeMonthFilter, activeMacroFilter, activeConvertTo, activeAccountScope),
        fetchAndRenderBudget({ silent: true })
      ]);
    }
    if (activeView === 'debt' || debtSummaryData || netWorthData) {
      await Promise.all([
        fetchAndRenderDebt({ silent: true }),
        fetchAndRenderNetWorth({ silent: true })
      ]);
    }
    await fetchAndRenderLeakage({ silent: true });
    if (activeView === 'investments' || investmentsSummary) {
      await fetchAndRenderInvestments({ silent: true });
    }
  } catch (err) {
    showInlineFeedback('fxRateFeedback', err.message || 'Could not save FX rate.', true);
    setAppStatus('error', 'FX save failed');
  } finally {
    submitBtn.disabled = false;
  }
}

async function deleteFxRate(asOfDate, btnEl) {
  if (!asOfDate) return;
  if (btnEl) btnEl.disabled = true;
  setAppStatus('loading', 'Deleting FX rate...');

  try {
    const res = await fetch(`/api/fx_rates/${encodeURIComponent(asOfDate)}`, {
      method: 'DELETE'
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to delete FX rate.');
    }

    latestFxRate = data.latest || null;
    showInlineFeedback('fxRateFeedback', `Deleted FX rate for ${asOfDate}`, false);
    setAppStatus('success', 'FX rate deleted');
    await loadRatesData({ silent: true });
    if (activeConvertTo) {
      await Promise.all([
        fetchAndRenderLiveCharts(activeMonthFilter, activeMacroFilter, activeConvertTo, activeAccountScope),
        fetchAndRenderBudget({ silent: true })
      ]);
    }
    if (activeView === 'debt' || debtSummaryData || netWorthData) {
      await Promise.all([
        fetchAndRenderDebt({ silent: true }),
        fetchAndRenderNetWorth({ silent: true })
      ]);
    }
    await fetchAndRenderLeakage({ silent: true });
    if (activeView === 'investments' || investmentsSummary) {
      await fetchAndRenderInvestments({ silent: true });
    }
  } catch (err) {
    showInlineFeedback('fxRateFeedback', err.message || 'Delete failed.', true);
    setAppStatus('error', 'Delete failed');
    if (btnEl) btnEl.disabled = false;
  }
}

async function handleSaveUvaRate(event) {
  event.preventDefault();
  const dateInput = document.getElementById('uvaDateInput');
  const uvaInput = document.getElementById('uvaValueInput');
  const noteInput = document.getElementById('uvaNoteInput');
  const submitBtn = document.getElementById('saveUvaRateBtn');

  const asOfDate = (dateInput.value || '').trim();
  const uvaVal = parseFloat(uvaInput.value);
  const note = (noteInput.value || '').trim();

  if (!asOfDate || !Number.isFinite(uvaVal) || uvaVal <= 0) {
    showInlineFeedback('uvaRateFeedback', 'Valid date and positive UVA value are required.', true);
    return;
  }

  const payload = {
    as_of_date: asOfDate,
    ars_per_uva: uvaVal
  };
  if (note) {
    payload.note = note;
  }

  submitBtn.disabled = true;
  setAppStatus('loading', 'Saving UVA rate...');

  try {
    const res = await fetch('/api/uva_rates', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to save UVA rate.');
    }

    latestUvaRate = data.latest || null;
    uvaInput.value = '';
    noteInput.value = '';

    showInlineFeedback('uvaRateFeedback', `Saved UVA rate for ${asOfDate}`, false);
    setAppStatus('success', 'UVA rate saved');
    await loadRatesData({ silent: true });
    if (activeView === 'debt' || debtSummaryData || netWorthData) {
      await Promise.all([
        fetchAndRenderDebt({ silent: true }),
        fetchAndRenderNetWorth({ silent: true })
      ]);
    }
    await fetchAndRenderLeakage({ silent: true });
    if (activeView === 'investments' || investmentsSummary) {
      await fetchAndRenderInvestments({ silent: true });
    }
  } catch (err) {
    showInlineFeedback('uvaRateFeedback', err.message || 'Could not save UVA rate.', true);
    setAppStatus('error', 'UVA save failed');
  } finally {
    submitBtn.disabled = false;
  }
}

async function deleteUvaRate(asOfDate, btnEl) {
  if (!asOfDate) return;
  if (btnEl) btnEl.disabled = true;
  setAppStatus('loading', 'Deleting UVA rate...');

  try {
    const res = await fetch(`/api/uva_rates/${encodeURIComponent(asOfDate)}`, {
      method: 'DELETE'
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to delete UVA rate.');
    }

    latestUvaRate = data.latest || null;
    showInlineFeedback('uvaRateFeedback', `Deleted UVA rate for ${asOfDate}`, false);
    setAppStatus('success', 'UVA rate deleted');
    await loadRatesData({ silent: true });
    if (activeView === 'debt' || debtSummaryData || netWorthData) {
      await Promise.all([
        fetchAndRenderDebt({ silent: true }),
        fetchAndRenderNetWorth({ silent: true })
      ]);
    }
    await fetchAndRenderLeakage({ silent: true });
    if (activeView === 'investments' || investmentsSummary) {
      await fetchAndRenderInvestments({ silent: true });
    }
  } catch (err) {
    showInlineFeedback('uvaRateFeedback', err.message || 'Delete failed.', true);
    setAppStatus('error', 'Delete failed');
    if (btnEl) btnEl.disabled = false;
  }
}

// ==========================================================================
// CASH FLOW KPI STRIP, 20/70/10 BUDGET, TARGETS & MANUAL ENTRIES (INT-003)
// ==========================================================================
const BURN_STATUS_LABELS = {
  on_track: 'On Track',
  watch: 'Watch',
  over_budget: 'Over Budget',
  behind: 'Behind',
  no_target: 'No Target'
};

function formatBurnStatusLabel(status) {
  return BURN_STATUS_LABELS[status] || 'No Target';
}

function formatTargetSourceLabel(source) {
  if (source === 'explicit') return 'Custom target';
  if (source === 'income_20_70_10') return '20/70/10 of income';
  return 'No target set';
}

function updateAccountScopeUI() {
  const allBtn = document.getElementById('scopeAllBtn');
  const tdcBtn = document.getElementById('scopeTdcBtn');
  if (allBtn) {
    const isAll = activeAccountScope === 'all';
    allBtn.classList.toggle('active', isAll);
    allBtn.setAttribute('aria-pressed', isAll ? 'true' : 'false');
  }
  if (tdcBtn) {
    const isTdc = activeAccountScope === 'tdc';
    tdcBtn.classList.toggle('active', isTdc);
    tdcBtn.setAttribute('aria-pressed', isTdc ? 'true' : 'false');
  }
}

function setAccountScope(scope) {
  const normalized = (scope === 'tdc') ? 'tdc' : 'all';
  if (activeAccountScope === normalized) return;
  activeAccountScope = normalized;
  updateAccountScopeUI();
  fetchAndRenderLiveCharts(activeMonthFilter, activeMacroFilter, activeConvertTo, activeAccountScope);
}

async function fetchAndRenderBudget(options = {}) {
  const silent = Boolean(options.silent);
  let url = '/api/budget';
  const params = new URLSearchParams();
  if (activeMonthFilter) params.append('month', activeMonthFilter);
  if (activeConvertTo) params.append('convert_to', activeConvertTo);
  if (params.toString()) url += '?' + params.toString();

  try {
    const res = await fetch(url);
    if (res.ok) {
      budgetOverview = await res.json();
      renderCashFlowKpis();
      renderBudgetProgressSection();
    } else if (!silent) {
      setAppStatus('error', 'Failed to load budget');
    }
  } catch (err) {
    console.warn('Could not fetch /api/budget:', err);
    renderCashFlowKpis();
    renderBudgetProgressSection();
  }
}

function renderCashFlowKpis() {
  const incomeEl = document.getElementById('kpiIncomeValue');
  const incomeSubEl = document.getElementById('kpiIncomeSub');
  const expensesEl = document.getElementById('kpiExpensesValue');
  const expensesSubEl = document.getElementById('kpiExpensesSub');
  const savingsEl = document.getElementById('kpiSavingsValue');
  const savingsSubEl = document.getElementById('kpiSavingsSub');
  if (!incomeEl || !expensesEl || !savingsEl) return;

  if (!budgetOverview || !budgetOverview.cash_flow) {
    incomeEl.innerHTML = '<div class="kpi-value">ARS 0.00</div>';
    expensesEl.innerHTML = '<div class="kpi-value">ARS 0.00</div>';
    savingsEl.innerHTML = '<div class="kpi-value">—</div>';
    return;
  }

  const monthLabel = budgetOverview.month || 'Current Month';
  const cf = budgetOverview.cash_flow || {};
  const totals = cf.totals || {};
  const byCurrency = totals.by_currency || {};
  const isConverted = budgetOverview.mode === 'converted' && budgetOverview.currency;

  if (isConverted) {
    const curr = budgetOverview.currency;
    const inc = Number(totals.income || 0);
    const exp = Number(totals.expenses || 0);
    const net = Number(totals.net_savings || 0);
    const rate = totals.savings_rate;
    const rateStr = (rate != null && Number.isFinite(Number(rate))) ? `${Number(rate).toFixed(1)}%` : '—';
    const sign = net > 0 ? '+' : '';
    const netClass = net > 0 ? ' positive' : (net < 0 ? ' negative' : '');

    incomeEl.innerHTML = `<div class="kpi-value">${escapeHtml(formatCurrencyScalar(inc, curr))}</div>`;
    if (incomeSubEl) incomeSubEl.textContent = `${monthLabel} · Unified ${curr}`;

    expensesEl.innerHTML = `<div class="kpi-value">${escapeHtml(formatCurrencyScalar(exp, curr))}</div>`;
    if (expensesSubEl) expensesSubEl.textContent = `${monthLabel} · Refunds netted · Transfers, retirement and car plan excluded`;

    savingsEl.innerHTML = `
      <div class="kpi-value${netClass}">${escapeHtml(rateStr)}</div>
      <div class="kpi-value secondary-line${netClass}">${escapeHtml(sign + formatCurrencyScalar(net, curr))}</div>`;
    if (savingsSubEl) savingsSubEl.textContent = `${monthLabel} · Net savings rate (${curr})`;
    return;
  }

  const currencies = Object.keys(byCurrency).sort((a, b) => {
    const pref = ['ARS', 'USD'];
    const iA = pref.indexOf(a);
    const iB = pref.indexOf(b);
    if (iA !== -1 && iB !== -1) return iA - iB;
    if (iA !== -1) return -1;
    if (iB !== -1) return 1;
    return a.localeCompare(b);
  });

  if (!currencies.length) {
    incomeEl.innerHTML = '<div class="kpi-value">ARS 0.00</div>';
    if (incomeSubEl) incomeSubEl.textContent = `${monthLabel} · No recorded income yet`;
    expensesEl.innerHTML = '<div class="kpi-value">ARS 0.00</div>';
    if (expensesSubEl) expensesSubEl.textContent = `${monthLabel} · Refunds netted · Transfers, retirement and car plan excluded`;
    savingsEl.innerHTML = '<div class="kpi-value">—</div>';
    if (savingsSubEl) savingsSubEl.textContent = `${monthLabel} · Add income or statements to track rate`;
    return;
  }

  incomeEl.innerHTML = currencies.map((curr, idx) => {
    const cls = idx === 0 ? 'kpi-value' : 'kpi-value secondary-line';
    return `<div class="${cls}">${escapeHtml(formatCurrencyScalar(byCurrency[curr].income || 0, curr))}</div>`;
  }).join('');
  if (incomeSubEl) incomeSubEl.textContent = `${monthLabel} · Native ${currencies.join(' + ')}`;

  expensesEl.innerHTML = currencies.map((curr, idx) => {
    const cls = idx === 0 ? 'kpi-value' : 'kpi-value secondary-line';
    return `<div class="${cls}">${escapeHtml(formatCurrencyScalar(byCurrency[curr].expenses || 0, curr))}</div>`;
  }).join('');
  if (expensesSubEl) expensesSubEl.textContent = `${monthLabel} · Refunds netted · Transfers, retirement and car plan excluded`;

  savingsEl.innerHTML = currencies.map((curr, idx) => {
    const entry = byCurrency[curr] || {};
    const net = Number(entry.net_savings || 0);
    const rate = entry.savings_rate;
    const rateStr = (rate != null && Number.isFinite(Number(rate))) ? `${Number(rate).toFixed(1)}%` : '—';
    const sign = net > 0 ? '+' : '';
    const netClass = net > 0 ? ' positive' : (net < 0 ? ' negative' : '');
    const lineCls = idx === 0 ? `kpi-value${netClass}` : `kpi-value secondary-line${netClass}`;
    return `<div class="${lineCls}">${escapeHtml(`${curr}: ${rateStr} (${sign}${formatCurrencyScalar(net, curr)})`)}</div>`;
  }).join('');
  if (savingsSubEl) savingsSubEl.textContent = `${monthLabel} · Per-currency net savings & rate`;
}

function renderBudgetProgressSection() {
  const monthPill = document.getElementById('budgetMonthPill');
  const elapsedBadge = document.getElementById('budgetElapsedBadge');
  const macroContainer = document.getElementById('macroBudgetBars');
  const categoryContainer = document.getElementById('categoryBudgetGrid');
  const categoryCountEl = document.getElementById('categoryBudgetCount');
  if (!macroContainer || !categoryContainer) return;

  if (!budgetOverview) {
    if (monthPill) monthPill.textContent = '—';
    if (elapsedBadge) elapsedBadge.textContent = '0% of month elapsed';
    macroContainer.innerHTML = '<div class="budget-empty-note">No budget data available yet. Upload a statement or add a manual entry to begin.</div>';
    categoryContainer.innerHTML = '<div class="budget-empty-note" style="grid-column: 1 / -1;">No category activity yet.</div>';
    if (categoryCountEl) categoryCountEl.textContent = '0';
    return;
  }

  const monthLabel = budgetOverview.month || '—';
  const elapsedPct = Number.isFinite(Number(budgetOverview.elapsed_pct)) ? Number(budgetOverview.elapsed_pct) : 0;
  const clampedElapsed = Math.max(0, Math.min(100, elapsedPct));

  if (monthPill) monthPill.textContent = monthLabel;
  if (elapsedBadge) elapsedBadge.textContent = `${elapsedPct}% of month elapsed`;

  const macroItems = Array.isArray(budgetOverview.macro_groups) ? budgetOverview.macro_groups : [];
  if (!macroItems.length) {
    macroContainer.innerHTML = '<div class="budget-empty-note">No 20/70/10 budget activity recorded for this month yet. Add manual income or set a custom budget target above.</div>';
  } else {
    const groupedByCurr = {};
    macroItems.forEach(item => {
      const curr = (item.currency || 'ARS').toUpperCase();
      if (!groupedByCurr[curr]) groupedByCurr[curr] = [];
      groupedByCurr[curr].push(item);
    });
    const currKeys = Object.keys(groupedByCurr).sort((a, b) => {
      const pref = ['ARS', 'USD'];
      const iA = pref.indexOf(a);
      const iB = pref.indexOf(b);
      if (iA !== -1 && iB !== -1) return iA - iB;
      if (iA !== -1) return -1;
      if (iB !== -1) return 1;
      return a.localeCompare(b);
    });
    const showCurrencyHeaders = currKeys.length > 1;

    macroContainer.innerHTML = currKeys.map(curr => {
      const cardsMarkup = groupedByCurr[curr].map(item => {
        const status = item.burn_status || 'no_target';
        const statusLabel = formatBurnStatusLabel(status);
        const dotColor = MACRO_GROUP_COLORS[item.macro_group] || 'var(--chart-stone)';
        const pctUsed = (item.pct_used != null && Number.isFinite(Number(item.pct_used))) ? Number(item.pct_used) : null;
        const fillWidth = pctUsed != null ? Math.max(0, Math.min(100, pctUsed)) : 0;
        const hasTarget = item.target != null && Number.isFinite(Number(item.target));
        const remaining = (item.remaining != null && Number.isFinite(Number(item.remaining))) ? Number(item.remaining) : null;
        const remainingText = remaining == null
          ? 'Set income or custom target'
          : (remaining < 0
              ? `Over by ${formatCurrencyScalar(Math.abs(remaining), curr)}`
              : `${formatCurrencyScalar(remaining, curr)} remaining`);
        const remainingCls = remaining == null ? '' : (remaining < 0 ? ' over' : ' ok');
        const pctLabel = pctUsed != null ? `${pctUsed.toFixed(1)}% used` : '—';
        const sourceLabel = formatTargetSourceLabel(item.target_source);

        return `
          <article class="budget-item-card">
            <div class="budget-item-head">
              <div>
                <div class="budget-item-name">
                  <span class="cat-dot" style="background-color: ${escapeHtml(dotColor)}; margin-right: 0;"></span>
                  <span>${escapeHtml(item.macro_group)}</span>
                </div>
                <div class="budget-item-sub">${escapeHtml(sourceLabel)} · ${escapeHtml(curr)}</div>
              </div>
              <span class="burn-badge ${escapeHtml(status)}">${escapeHtml(statusLabel)}</span>
            </div>
            <div class="budget-bar-track" title="${escapeHtml(pctLabel)}">
              <div class="budget-bar-fill ${escapeHtml(status)}" style="width: ${fillWidth}%;"></div>
              ${hasTarget ? `<div class="budget-pace-marker" style="left: ${clampedElapsed}%;" title="${escapeHtml(elapsedPct + '% of month elapsed')}"></div>` : ''}
            </div>
            <div class="budget-figures">
              <span class="budget-actual-val">${escapeHtml(formatCurrencyScalar(item.actual || 0, curr))}</span>
              <span class="budget-target-val">${hasTarget ? 'of ' + escapeHtml(formatCurrencyScalar(item.target, curr)) : 'No target'}</span>
            </div>
            <div class="budget-meta-footer">
              <span class="budget-remaining${remainingCls}">${escapeHtml(remainingText)}</span>
              <span>${escapeHtml(pctLabel)}</span>
            </div>
          </article>`;
      }).join('');

      return `
        <div class="budget-currency-block">
          ${showCurrencyHeaders ? `<div class="budget-currency-heading">${escapeHtml(curr)} Budget</div>` : ''}
          <div class="macro-budget-grid">${cardsMarkup}</div>
        </div>`;
    }).join('');
  }

  const categoryItems = Array.isArray(budgetOverview.categories) ? budgetOverview.categories : [];
  if (categoryCountEl) categoryCountEl.textContent = String(categoryItems.length);
  if (!categoryItems.length) {
    categoryContainer.innerHTML = '<div class="budget-empty-note" style="grid-column: 1 / -1;">No category spending or targets for this month yet.</div>';
  } else {
    categoryContainer.innerHTML = categoryItems.map(item => {
      const curr = (item.currency || 'ARS').toUpperCase();
      const status = item.burn_status || 'no_target';
      const statusLabel = formatBurnStatusLabel(status);
      const dotColor = CATEGORY_COLORS[item.category] || 'var(--chart-stone)';
      const hasTarget = item.target != null && Number.isFinite(Number(item.target));
      const pctUsed = (item.pct_used != null && Number.isFinite(Number(item.pct_used))) ? Number(item.pct_used) : null;
      const fillWidth = pctUsed != null ? Math.max(0, Math.min(100, pctUsed)) : (item.actual > 0 ? 100 : 0);
      const remaining = (item.remaining != null && Number.isFinite(Number(item.remaining))) ? Number(item.remaining) : null;
      const remainingText = !hasTarget
        ? 'No explicit cap'
        : (remaining < 0
            ? `Over by ${formatCurrencyScalar(Math.abs(remaining), curr)}`
            : `${formatCurrencyScalar(remaining, curr)} left`);
      const remainingCls = !hasTarget ? '' : (remaining < 0 ? ' over' : ' ok');
      const pctLabel = pctUsed != null ? `${pctUsed.toFixed(0)}%` : 'Actual';

      return `
        <article class="budget-item-card">
          <div class="budget-item-head">
            <div>
              <div class="budget-item-name">
                <span class="cat-dot" style="background-color: ${escapeHtml(dotColor)}; margin-right: 0;"></span>
                <span>${escapeHtml(item.category)}</span>
              </div>
              <div class="budget-item-sub">${escapeHtml(item.macro_group || '')} · ${escapeHtml(curr)}</div>
            </div>
            <span class="burn-badge ${escapeHtml(status)}">${escapeHtml(statusLabel)}</span>
          </div>
          <div class="budget-bar-track">
            <div class="budget-bar-fill ${escapeHtml(status)}" style="width: ${fillWidth}%;"></div>
            ${hasTarget ? `<div class="budget-pace-marker" style="left: ${clampedElapsed}%;"></div>` : ''}
          </div>
          <div class="budget-figures">
            <span class="budget-actual-val">${escapeHtml(formatCurrencyScalar(item.actual || 0, curr))}</span>
            <span class="budget-target-val">${hasTarget ? 'of ' + escapeHtml(formatCurrencyScalar(item.target, curr)) : 'Unbounded'}</span>
          </div>
          <div class="budget-meta-footer">
            <span class="budget-remaining${remainingCls}">${escapeHtml(remainingText)}</span>
            <span>${escapeHtml(pctLabel)}</span>
          </div>
        </article>`;
    }).join('');
  }
}

// ---- Budget Targets Modal ----
function openBudgetTargetModal() {
  const modal = document.getElementById('budgetTargetModal');
  if (!modal) return;
  populateBudgetTargetMonthOptions();
  populateBudgetScopeNames();
  modal.classList.add('open');
  loadBudgetTargetsList();
}

function closeBudgetTargetModal() {
  const modal = document.getElementById('budgetTargetModal');
  if (modal) modal.classList.remove('open');
}

function handleBudgetTargetModalBackdropClick(event) {
  if (event.target && event.target.id === 'budgetTargetModal') {
    closeBudgetTargetModal();
  }
}

function populateBudgetTargetMonthOptions() {
  const monthSelect = document.getElementById('budgetTargetMonthSelect');
  if (!monthSelect) return;
  const prevVal = monthSelect.value;
  const activeM = activeMonthFilter || (budgetOverview && budgetOverview.month) || getTodayIsoDate().slice(0, 7);
  const todayM = getTodayIsoDate().slice(0, 7);
  const options = [`<option value="default">Default (All Months)</option>`];
  if (activeM) {
    options.push(`<option value="${escapeHtml(activeM)}">${escapeHtml(activeM)} (Active Month)</option>`);
  }
  if (todayM && todayM !== activeM) {
    options.push(`<option value="${escapeHtml(todayM)}">${escapeHtml(todayM)} (Current Month)</option>`);
  }
  monthSelect.innerHTML = options.join('');
  if (prevVal && Array.from(monthSelect.options).some(o => o.value === prevVal)) {
    monthSelect.value = prevVal;
  }
}

function populateBudgetScopeNames() {
  const typeSelect = document.getElementById('budgetScopeTypeSelect');
  const nameSelect = document.getElementById('budgetScopeNameSelect');
  if (!typeSelect || !nameSelect) return;

  const scopeType = typeSelect.value || 'category';
  if (scopeType === 'macro_group') {
    nameSelect.innerHTML = budgetMacroGroupList.map(mg =>
      `<option value="${escapeHtml(mg)}">${escapeHtml(mg)}</option>`
    ).join('');
  } else {
    const defaultCat = Object.keys(categoryToMacroMap).find(c => c !== 'Other/Uncategorized') || 'Supermarket';
    nameSelect.innerHTML = buildCategoryOptionsMarkup(defaultCat, true);
  }
}

async function loadBudgetTargetsList() {
  try {
    const res = await fetch('/api/budget_targets');
    if (res.ok) {
      const data = await res.json();
      budgetTargetsList = Array.isArray(data.targets) ? data.targets : [];
      if (data.categories && typeof data.categories === 'object') {
        categoryToMacroMap = data.categories;
      }
      if (Array.isArray(data.macro_groups) && data.macro_groups.length > 0) {
        budgetMacroGroupList = data.macro_groups;
      }
      populateBudgetScopeNames();
      renderBudgetTargetsTable();
    }
  } catch (err) {
    console.warn('Could not fetch /api/budget_targets:', err);
    renderBudgetTargetsTable();
  }
}

function renderBudgetTargetsTable() {
  const tbody = document.getElementById('budgetTargetsTableBody');
  if (!tbody) return;

  if (!budgetTargetsList.length) {
    tbody.innerHTML = `
      <tr>
        <td colspan="5" style="text-align: center; color: var(--color-text-secondary); padding: 16px;">
          No custom budget targets yet. By default, 20/70/10 targets derive from your monthly Net Income.
        </td>
      </tr>`;
    return;
  }

  tbody.innerHTML = budgetTargetsList.map(t => {
    const id = parseInt(t.id, 10);
    const scopeLabel = t.scope_type === 'macro_group' ? 'Macro Group' : 'Category';
    const monthText = t.month === 'default' ? 'Default' : (t.month || 'Default');
    return `
      <tr>
        <td style="font-variant-numeric: tabular-nums; font-weight: 600;">${escapeHtml(monthText)}</td>
        <td><span class="rule-pill">${escapeHtml(scopeLabel)}</span></td>
        <td style="font-weight: 600;">${escapeHtml(t.scope_name)}</td>
        <td style="font-variant-numeric: tabular-nums; font-weight: 700; color: var(--color-primary);">${escapeHtml(formatCurrencyScalar(t.target_amount, t.currency))}</td>
        <td>
          <button type="button" class="btn-danger-ghost" onclick="deleteBudgetTarget(${id}, this)">Delete</button>
        </td>
      </tr>`;
  }).join('');
}

async function handleSaveBudgetTarget(event) {
  event.preventDefault();
  const scopeType = document.getElementById('budgetScopeTypeSelect').value;
  const scopeName = document.getElementById('budgetScopeNameSelect').value;
  const amountInput = document.getElementById('budgetTargetAmountInput');
  const currency = document.getElementById('budgetTargetCurrencySelect').value || 'ARS';
  const month = document.getElementById('budgetTargetMonthSelect').value || 'default';
  const submitBtn = document.getElementById('saveBudgetTargetBtn');

  const amount = parseFloat(amountInput.value);
  if (!scopeName || !Number.isFinite(amount) || amount <= 0) {
    showInlineFeedback('budgetTargetFeedback', 'Choose a target and enter a positive amount.', true);
    return;
  }

  submitBtn.disabled = true;
  setAppStatus('loading', 'Saving budget target...');

  try {
    const res = await fetch('/api/budget_targets', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        scope_type: scopeType,
        scope_name: scopeName,
        target_amount: amount,
        currency: currency,
        month: month
      })
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to save budget target.');
    }

    amountInput.value = '';
    if (Array.isArray(data.targets)) {
      budgetTargetsList = data.targets;
      renderBudgetTargetsTable();
    } else {
      await loadBudgetTargetsList();
    }
    showInlineFeedback('budgetTargetFeedback', `Saved ${scopeName} target (${currency})`, false);
    setAppStatus('success', 'Budget target saved');
    await fetchAndRenderBudget({ silent: true });
  } catch (err) {
    showInlineFeedback('budgetTargetFeedback', err.message || 'Could not save budget target.', true);
    setAppStatus('error', 'Target save failed');
  } finally {
    submitBtn.disabled = false;
  }
}

async function deleteBudgetTarget(targetId, btnEl) {
  if (btnEl) btnEl.disabled = true;
  setAppStatus('loading', 'Deleting budget target...');

  try {
    const res = await fetch(`/api/budget_targets/${targetId}`, { method: 'DELETE' });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to delete budget target.');
    }

    showInlineFeedback('budgetTargetFeedback', 'Target deleted', false);
    setAppStatus('success', 'Budget target deleted');
    await Promise.all([
      loadBudgetTargetsList(),
      fetchAndRenderBudget({ silent: true })
    ]);
  } catch (err) {
    showInlineFeedback('budgetTargetFeedback', err.message || 'Delete failed.', true);
    setAppStatus('error', 'Delete failed');
    if (btnEl) btnEl.disabled = false;
  }
}

// ---- Manual Income / Expense Modal ----
function openManualEntryModal() {
  const modal = document.getElementById('manualEntryModal');
  if (!modal) return;
  const dateInput = document.getElementById('manualDateInput');
  if (dateInput && !dateInput.value) {
    dateInput.value = getTodayIsoDate();
  }
  populateManualCategoryOptions();
  modal.classList.add('open');
  loadManualTransactionsList();
}

function closeManualEntryModal() {
  const modal = document.getElementById('manualEntryModal');
  if (modal) modal.classList.remove('open');
}

function handleManualEntryModalBackdropClick(event) {
  if (event.target && event.target.id === 'manualEntryModal') {
    closeManualEntryModal();
  }
}

function populateManualCategoryOptions() {
  const flowSelect = document.getElementById('manualFlowTypeSelect');
  const catSelect = document.getElementById('manualCategorySelect');
  if (!flowSelect || !catSelect) return;

  const flowType = flowSelect.value || 'income';
  if (flowType === 'income') {
    catSelect.innerHTML = `<option value="Income" selected>Income (20% Savings &amp; Invest)</option>` + buildCategoryOptionsMarkup('');
  } else {
    const prev = catSelect.value;
    if (flowType === 'transfer') {
      catSelect.innerHTML = buildCategoryOptionsMarkup('Transfer');
      return;
    }
    const defaultCat = (prev && prev !== 'Income' && categoryToMacroMap[prev] !== OUTSIDE_BUDGET_GROUP && categoryToMacroMap[prev])
      ? prev
      : (Object.keys(categoryToMacroMap).find(c => c !== 'Other/Uncategorized') || 'Supermarket');
    catSelect.innerHTML = buildCategoryOptionsMarkup(defaultCat, true);
  }
}

async function loadManualTransactionsList() {
  try {
    const res = await fetch('/api/manual_transactions?limit=100');
    if (res.ok) {
      const data = await res.json();
      manualTransactionsList = Array.isArray(data.transactions) ? data.transactions : [];
    }
  } catch (err) {
    console.warn('Could not fetch /api/manual_transactions:', err);
  }
  renderManualEntriesTable();
}

function renderManualEntriesTable() {
  const tbody = document.getElementById('manualEntriesTableBody');
  if (!tbody) return;

  if (!manualTransactionsList.length) {
    tbody.innerHTML = `
      <tr>
        <td colspan="6" style="text-align: center; color: var(--color-text-secondary); padding: 16px;">
          No manual income or expense entries yet. Add salary, rent, or cash spending above.
        </td>
      </tr>`;
    return;
  }

  tbody.innerHTML = manualTransactionsList.map(tx => {
    const id = parseInt(tx.id, 10);
    const amtInfo = formatNativeAmount(tx.amount, tx.currency);
    const flowText = formatFlowTypeLabel(tx.flow_type);
    const acctText = (tx.account_type || 'checking').toUpperCase();
    const amtColor = amtInfo.isCredit ? 'var(--color-secondary)' : 'var(--color-primary)';
    return `
      <tr>
        <td style="font-variant-numeric: tabular-nums; font-weight: 600; white-space: nowrap;">${escapeHtml(tx.date || '—')}</td>
        <td>
          <div style="font-weight: 600;">${escapeHtml(tx.description || '')}</div>
          ${tx.notes ? `<div style="font-size: 10px; color: var(--color-text-secondary);">${escapeHtml(tx.notes)}</div>` : ''}
        </td>
        <td><span class="rule-pill">${escapeHtml(flowText)} · ${escapeHtml(acctText)}</span></td>
        <td>${escapeHtml(tx.category || '—')}</td>
        <td style="font-variant-numeric: tabular-nums; font-weight: 700; color: ${amtColor}; white-space: nowrap;">${escapeHtml(`${amtInfo.currency} ${amtInfo.formatted}`)}</td>
        <td>
          <button type="button" class="btn-danger-ghost" onclick="deleteManualEntry(${id}, this)">Delete</button>
        </td>
      </tr>`;
  }).join('');
}

async function handleSaveManualEntry(event) {
  event.preventDefault();
  const flowType = document.getElementById('manualFlowTypeSelect').value || 'income';
  const dateVal = (document.getElementById('manualDateInput').value || '').trim();
  const descInput = document.getElementById('manualDescInput');
  const amountInput = document.getElementById('manualAmountInput');
  const currency = document.getElementById('manualCurrencySelect').value || 'ARS';
  const category = document.getElementById('manualCategorySelect').value || (flowType === 'income' ? 'Income' : 'Other/Uncategorized');
  const accountType = document.getElementById('manualAccountTypeSelect').value || 'checking';
  const notesInput = document.getElementById('manualNotesInput');
  const submitBtn = document.getElementById('saveManualEntryBtn');

  const description = (descInput.value || '').trim();
  const amount = parseFloat(amountInput.value);
  const notes = (notesInput.value || '').trim();

  if (!dateVal || !description || !Number.isFinite(amount) || amount <= 0) {
    showInlineFeedback('manualEntryFeedback', 'Date, description, and positive amount are required.', true);
    return;
  }

  const payload = {
    date: dateVal,
    description: description,
    amount: amount,
    currency: currency,
    flow_type: flowType,
    category: category,
    account_type: accountType
  };
  if (notes) payload.notes = notes;

  submitBtn.disabled = true;
  setAppStatus('loading', 'Saving manual entry...');

  try {
    const res = await fetch('/api/manual_transactions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to save manual entry.');
    }

    descInput.value = '';
    amountInput.value = '';
    notesInput.value = '';

    showInlineFeedback('manualEntryFeedback', `Saved ${formatFlowTypeLabel(flowType)} entry`, false);
    setAppStatus('success', 'Manual entry saved');
    await Promise.all([
      loadManualTransactionsList(),
      fetchAndRenderLiveCharts(activeMonthFilter, activeMacroFilter, activeConvertTo, activeAccountScope),
      fetchAndRenderBudget({ silent: true }),
      loadTriageAndRules({ silent: true })
    ]);
  } catch (err) {
    showInlineFeedback('manualEntryFeedback', err.message || 'Could not save manual entry.', true);
    setAppStatus('error', 'Save failed');
  } finally {
    submitBtn.disabled = false;
  }
}

async function deleteManualEntry(txnId, btnEl) {
  if (btnEl) btnEl.disabled = true;
  setAppStatus('loading', 'Deleting manual entry...');

  try {
    const res = await fetch(`/api/manual_transactions/${txnId}`, { method: 'DELETE' });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || 'Failed to delete manual entry.');
    }

    showInlineFeedback('manualEntryFeedback', 'Manual entry deleted', false);
    setAppStatus('success', 'Manual entry deleted');
    await Promise.all([
      loadManualTransactionsList(),
      fetchAndRenderLiveCharts(activeMonthFilter, activeMacroFilter, activeConvertTo, activeAccountScope),
      fetchAndRenderBudget({ silent: true }),
      loadTriageAndRules({ silent: true })
    ]);
  } catch (err) {
    showInlineFeedback('manualEntryFeedback', err.message || 'Delete failed.', true);
    setAppStatus('error', 'Delete failed');
    if (btnEl) btnEl.disabled = false;
  }
}
