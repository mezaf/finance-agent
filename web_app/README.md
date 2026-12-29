# Finance Agent Web App

This folder contains the Flask backend and static frontend (`web_app/frontend_static/`) for the Finance Agent project.

## Running the application

From the project root:

```bash
pip install -r web_app/requirements.txt
export FLASK_APP=web_app/app.py
flask run
```

Flask serves `web_app/frontend_static/index.html` directly at `/` — no separate Node.js or React build step is required. The static dashboard communicates with the Flask backend via `/api/*` endpoints.

## Modular Static Frontend (`web_app/frontend_static/`)

The frontend uses vanilla HTML/CSS/JS and pinned Plotly.js (`2.35.2`) served directly by Flask with zero build chain:

- `index.html` — 7-tab dashboard layout (**Overview**, **Budget**, **Money Leakage**, **Investments**, **Debt & Net Worth**, **Projects**, **Transactions & Triage**), modals, and collapsible Finance Assistant drawer.
- `styles.css` — Financial Trust design system (Deep Navy `#1B3A5C`, Muted Teal `#3E7C74`, Soft Off-White `#F7F8FA`, fixed category hues, responsive breakpoints).
- `js/state.js` — Shared state, color palettes, escaping, and currency/date formatting utilities.
- `js/home.js` — The monthly Overview (income, card bills, house loan, checklist, closing, base expenses) and the Projects tab (INT-009).
- `js/charts.js` — `Plotly.react` dashboard charts with single-bound click listeners, FX/UVA rates modal, Cash Flow KPIs, 20/70/10 budget progress, targets, and manual entries.
- `js/leakage.js` — Proactive Money Leakage Radar KPIs, signal filters, alert cards, acknowledgments, and stopped subscriptions.
- `js/debt_networth.js` — Net Worth equation strip, `Plotly.react` timeline, asset accounts registry, 2-minute monthly Balance Check-In, UVA loan monitor, active installment ledger, and cost of debt breakdown.
- `js/triage.js` — Uncategorized transaction triage queue, category rules manager, and local `sqlite-vec` semantic search, showing the encoder in use.
- `js/assistant.js` — Multi-turn session-persisted chat (`history`), drag-and-drop PDF upload, async intake job polling (`/api/jobs/<job_id>`), and clickable source PDF citations.
- `js/investments.js` — Investments tab (INT-008): portfolio KPIs, allocation/jurisdiction bars, recurring plans, stock/bond/retirement/house views, events ledger, holding/event/60s check-in modals, and the Two-Tier net worth scope toggle (`setNetWorthScope`, `total|liquid`).
- `js/app.js` — 7-tab view router, global modal `Escape` handlers, and `DOMContentLoaded` bootstrap.

## Notes

- Uploaded PDFs are stored in `uploaded_pdfs` (configurable via `UPLOAD_FOLDER`).
- Processed uploads are moved to `uploaded_pdfs/processed`.
- The backend reuses the existing statement ingestion, categorization, and analysis modules.

## Governance

All changes to this web application follow the project's Intent-Driven Development (IDD) workflow and role ownership rules defined in the root [`INTENT.md`](../INTENT.md) and [`AGENTS.md`](../AGENTS.md).
