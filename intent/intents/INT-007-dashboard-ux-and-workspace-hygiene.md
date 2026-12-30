# INT-007: Modular Dashboard UX, Multi-Turn Chat & Workspace Hygiene

- **Status**: `in_progress` (reopened for `c2` to `c5`; earlier cycles remain `verified`)
- **Phase**: Phase 4 — UX Polish & Operational Hardening
- **Depends On**: `INT-001` through `INT-006`
- **Invariants**: `INV-04`, `INV-05`, `INV-09`, `INV-10`
- **Owner Roles**: `backend-api-engineer`, `ui-ux-expert`, `qa-verifier`
- **Verifier**: `qa-verifier`

---

## User Outcome
Use a fast, clean, responsive, modular dashboard covering Overview/Budget, Money Leakage, Debt & Net Worth, and Transactions/Triage — paired with a reliable multi-turn local financial assistant and hardened Flask backend.

---

## Behavioral Contract

### 1. Backend Hardening & Bug Fixes (`backend-api-engineer`)
- Fix `/api/pdf/<file_id>` (`get_uploaded_pdf_info` returning `file_path`).
- Resolve `UPLOAD_FOLDER` relative to repository root; enforce server-side PDF MIME/extension check and `MAX_CONTENT_LENGTH`.
- Run PDF intake asynchronously in a background thread/job store (`GET /api/jobs/<job_id>`) so multi-page statements never block or time out Flask workers.
- Pass full conversation `history` from `/api/chat` to `data_analysis`; remove unused `get_chat_response` dead code.
- Drive Flask `debug`, `host`, and `port` from environment variables (safe defaults: `host="127.0.0.1"`, `debug=False`).

### 2. Modular Frontend & Chat Fixes (`ui-ux-expert`)
- Split the monolithic `web_app/frontend_static/index.html` into clean, maintainable static assets (`index.html`, `styles.css`, and modular JS files) using the Financial Trust palette.
- Organize views into 4 clear tabs: **Overview & Budget**, **Money Leakage**, **Debt & Net Worth**, and **Transactions & Triage**.
- Fix chat client bugs: persist and send `history` to `/api/chat`, and clear `lastUploadedFileId` immediately after processing completes.
- Use `Plotly.react` and single-bound event listeners to prevent listener churn during cross-filtering.

### 3. QA Verification (`qa-verifier`)
- Maintain full automated regression coverage across unit tests (`tests/unit/`) and intent evaluations (`tests/intent_evals/`).

---

## Verification Criteria (`tests/intent_evals/`)
1. Multi-turn chat follow-up (`"How much did I spend on leisure in July?"` → `"What about August?"`) carries context end-to-end through `/api/chat` and cites source statements.
2. Sending `"yes"` in chat after a PDF finishes processing does **not** attempt to re-process an already-moved file.
3. `/api/pdf/<file_id>` serves the uploaded PDF without `KeyError`.
4. Non-PDF upload to `/api/upload` is rejected server-side with HTTP `400`.

---

## Cycle 2 — The Assistant Answers the Question Asked

- **Cycle status**: `in_progress` (implemented; pending independent verification)
- **Depends On**: `INT-003 c2`, `INT-004 c2`, `INT-005 c2`
- **Invariants**: `INV-01`, `INV-02`, `INV-04`, `INV-05`, `INV-09`
- **Owner Roles**: `analytics-specialist`, `backend-api-engineer`, `ui-ux-expert`

### Problem
The assistant reads credit cards only. When it does not recognize a category or topic, it can answer with the total card spend instead.

### Contract
1. **Topics**: spending, income, savings, budget, debt, and Net Worth, in Spanish and English. The reply uses the language of the question.
2. **One source of numbers**: answers reuse the dashboard's analytics functions, so both always agree.
3. **Scope**: spending covers all accounts by default. The user can limit it to cards, one bank, or one account type. Every answer states its scope, period, and currency.
4. **Categories**: all categories in `domain.md` are recognized.
5. **No substitution**: if a category, topic, or filter is not understood, or the topic cannot apply it, the assistant says so and returns no total. Amounts are answered in their original currency only.
6. **Fallback route**: `/api/analysis_query` nets refunds and never adds ARS to USD.
7. **No Gemini dependency**: every answer works without `GEMINI_API_KEY`, and no financial data is sent to an LLM from chat.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `007-c2-1` | Only Steam charges exist; "¿Cuánto gasté en supermercado en julio 2026?" | Replies in Spanish that there is no supermarket spend; no Steam amount is shown |
| `007-c2-2` | Supermarket spend of `50,000` by card and `30,000` from checking | Replies `80,000 ARS`; "solo con tarjeta" gives `50,000 ARS` |
| `007-c2-3` | "¿Cuánto debo en total?" | Matches `get_debt_summary` |
| `007-c2-4` | "¿Cuál es mi patrimonio neto?" / "What is my net worth?" | Both match `get_net_worth`, each in its own language |
| `007-c2-5` | "¿Cuánto me queda del presupuesto?" | Matches `get_budget_status` for the stated month |
| `007-c2-6` | "¿Cuánto gasté en xyz?" | Says `xyz` was not recognized and gives no total |
| `007-c2-7` | Steam `-100,000 ARS`, `-100 USD`, and a `+50,000 ARS` refund, through `/api/analysis_query` | `50,000 ARS` and `100 USD`; never `100,100` or `150,100` |
| `007-c2-8` | Gemini is configured but its client raises if called | Every question above still succeeds |

### QA Handoff
This cycle replaces the card-only scope. `qa-verifier` must update `test_chat_explains_tdc_only_scope_for_bank_account_questions` and `tests/CHAT_ACCURACY_CHECKLIST.md`.

---

## Cycle 3 — Only the App's Own Page Uses It

- **Cycle status**: `in_progress` (requested by the user; implemented; pending independent verification)
- **Invariants**: `INV-05`, `INV-09`
- **Owner Roles**: `backend-api-engineer`

### Problem
While the app runs, any website open in the same browser could send it requests, or read it by pointing its own name at this computer. A source PDF could be downloaded with a wildcard instead of its name.

### Contract
1. **Host name**: the app answers only to `localhost`, `127.0.0.1`, `FLASK_HOST`, and the names in `ALLOWED_HOSTS`.
2. **Other websites**: a request to `/api/` that the browser marks as coming from another website is refused before it does anything. Origins allowed by `CORS_ORIGINS` (by default, pages on this same computer) are accepted. Programs that are not browsers are not affected.
3. **Frames**: no page can show the app inside itself.
4. **Source PDFs** are found by exact name only.
5. This is not a login. Anyone who can reach the app on the network can use it, so it must not be published on the internet.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `007-c3-1` | A request with an unknown host name | It is refused; `localhost`, `127.0.0.1`, and names in `ALLOWED_HOSTS` work |
| `007-c3-2` | An upload or a change sent by another website | It is refused and nothing is stored |
| `007-c3-3` | The same request from the app's own page | It works |
| `007-c3-4` | A source PDF asked for as `*.pdf`, `?.pdf`, or `[a-z].pdf` | Not found; its exact name works |
| `007-c3-5` | Any response | It forbids being shown inside another page |

---

## Cycle 4 — Dark Mode at Night

- **Cycle status**: `in_progress` (requested by the user; implemented; pending independent verification)
- **Invariants**: `INV-09`
- **Owner Roles**: `ui-ux-expert`

### Problem
The dashboard is always light, which is uncomfortable at night.

### Contract
1. **Auto** (default): dark from 19:00 to 07:00 by the computer's clock, light the rest of the day. A page left open changes by itself.
2. **Light** and **Dark** ignore the hour. The choice is kept in the browser.
3. The theme is set before the page is painted, and changing it does not reload data or clear a form.
4. Every color comes from the palette in `styles.css`, which has a light and a dark value for each. In dark mode, text has a contrast of at least 4.5 and chart colors of at least 3.
5. A category keeps its hue family in both themes, and charts are redrawn when the theme changes.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `007-c4-1` | Auto at 18:59, 19:00, 06:59, and 07:00 | Light, dark, dark, light |
| `007-c4-2` | Dark chosen at noon, or Light chosen at 23:00 | The choice is respected, also after reloading |
| `007-c4-3` | The page opens at night | It does not flash white |
| `007-c4-4` | Any text or chart color in dark mode | It meets the contrast above, and no color is left without a dark value |
| `007-c4-5` | The theme changes with charts on screen | All five charts take the new colors |

---

## Cycle 5 — One List of Categories

- **Cycle status**: `in_progress` (decided by the user; implemented; pending independent verification)
- **Invariants**: `INV-04`, `INV-09`
- **Owner Roles**: `intake-engineer`, `analytics-specialist`, `ui-ux-expert`, `qa-verifier`

### Problem
Four modules kept their own list of categories. Three categories had no color, a target could appear in the wrong group, and the assistant did not recognize three categories without movements.

### Contract
1. `CATEGORY_TO_MACRO_GROUP` in `data_load/categorize.py` is the only list in Python. The page keeps a copy to start with, and a test checks that it is the same.
2. Every spending category has its own color, in both themes.
3. The assistant recognizes every spending category, in Spanish and English, with or without movements. `Salary` and `Transfer` are not spending.
4. The tests run without the Gemini library installed.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `007-c5-1` | A category is added to the list only | A test fails until the page and the assistant know it |
| `007-c5-2` | A target for `House Loan` or `Car Plan` without spending | It appears in its own group |
| `007-c5-3` | "¿Cuánto gasté en hipoteca?" with no movements | The category is recognized |
