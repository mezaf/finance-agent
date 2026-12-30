# Finance Agent — Personal Finance Automation System

A local-first, free-first personal finance system for Argentina built with **Intent-Driven Development (IDD)** and strict **Segregation of Duties**.

It is designed around seven outcomes:
1. **Load Financial Data** — ingest Argentine bank statements (BBVA, Galicia, BNA, Santander), wallets (Cencopay), and the Balanz account statement via PDF upload, local folder, or Google Drive, plus manual income/debt/balance entries. See [where statements are read](#where-statements-are-read).
2. **Establish a 20/70/10 Budget** — track Needs/Fixed Pays (70%), Savings & Invest (20%), and Leisure & Others (10%) against real monthly income across checking/savings accounts and credit cards.
3. **Understand Net Worth** — see it in two scopes: **Total** (cash, marketable investments, retirement, and real estate, minus all debt) and **Liquid** (cash and marketable investments, minus debt not linked to a house). The exact definition is in [`intent/domain.md`](intent/domain.md). Values are in native `ARS` / `USD` with an on-the-fly UI FX conversion toggle powered by manual `fx_rates`.
4. **Understand Debt** — combine credit card balances, active installment plans (`cuotas`), and manually aggregated loans, including **UVA-indexed loan** (`interest + UVA indexation`) monitoring.
5. **Reduce Money Leakage** — proactively detect UVA drag, active subscriptions, price creep, bank/FX fees, duplicates, uncategorized spend, *gastos hormiga*, and high fund fees, with a reminder of bonds about to mature, backed by free [local semantic search](#local-search).
6. **Close Each Month** — add up card statements and the house loan, enter the income used to pay them, and confirm what was paid.
7. **Track Projects** — register what a project costs, from its PDFs, and what is already paid.

## What the Dashboard Does

| Tab | Use it to |
|---|---|
| **Overview** | Close a month by hand: card statements due, house loan, the income you enter, what is paid, base expenses, and project costs. |
| **Budget** | Follow 20/70/10 against real movements. Card purchases count in the month their statement closes. |
| **Money Leakage** | Review subscriptions, price creep, fees, duplicates, and bonds about to mature. |
| **Investments** | Track holdings, the house and its mortgage, and retirement plans. |
| **Debt & Net Worth** | See card balances, installments, loans, and Net Worth over time. |
| **Projects** | Register what a project costs, from its PDFs, and mark each expense as paid. |
| **Transactions & Triage** | Search movements, classify them, and resolve duplicates. |

## Where Statements Are Read

| File | Where it is read |
|---|---|
| BBVA and Galicia **account** statements, the Balanz account statement, project PDFs | On your computer. |
| Credit card statements, BNA, Santander, Cencopay, and any account layout the local readers do not recognize | **The whole PDF is sent to Google Gemini** to extract its movements. |

Sending needs `GEMINI_API_KEY`; Google's terms and pricing for that key apply. Totals and calculations are always computed locally, and so are search and chat.

## Local Search

Search and category suggestions compare the meaning of texts on your computer, with one of two encoders:

| Encoder | When it is used |
|---|---|
| Built-in word lists (`local_semantic_hash`) | When MiniLM is not on this computer, or with `FINANCE_EMBEDDING_BACKEND=local_hash`. Nothing to install. |
| `all-MiniLM-L6-v2` | When it is already on this computer. The app never downloads it by itself. |

To download MiniLM once (free) and use it, stop the web app, run this, and start the app again:

```bash
python main.py download-model
```

The built-in encoder knows Spanish and Argentine merchants, and MiniLM is trained mostly on English, so MiniLM is not always better. Search shows which one is in use. After a change of encoder, stored vectors are rebuilt the next time they are needed. To do it beforehand:

```bash
python main.py refresh-search
```

---

## Intent-Driven Architecture & Governance

All product definitions, domain laws, and role boundaries live under one source of truth:
- **North Star & Intent Registry**: [`INTENT.md`](INTENT.md)
- **Agent Rules & Ownership Matrix**: [`AGENTS.md`](AGENTS.md)
- **Domain Glossary**: [`intent/domain.md`](intent/domain.md)
- **Hard Invariants (`INV-01` – `INV-11`)**: [`intent/invariants.md`](intent/invariants.md)
- **Role Definitions**: [`intent/roles/`](intent/roles/) (`project-manager`, `db-architect`, `intake-engineer`, `analytics-specialist`, `backend-api-engineer`, `ui-ux-expert`, `qa-verifier`)
- **Capability Intents**: [`intent/intents/`](intent/intents/) (`INT-001` – `INT-009`)

---

## Module Map

| Package / Folder | Owner Role | Responsibility |
|---|---|---|
| `intent/`, `INTENT.md`, `AGENTS.md` | `project-manager` | Single source of truth for goals, definitions, invariants, role boundaries, and intent status. |
| `db/` | `db-architect` | SQLite + `sqlite-vec` schema, versioned migrations, atomic persistence, and CRUD helpers. |
| `data_load/`, `main.py` | `intake-engineer` | Strictly sequential 5-step PDF intake (`Task 0 → 4`), bank specs, transfer detection, categorization, and local embeddings. |
| `data_analysis/` | `analytics-specialist` | Read-only deterministic SQL aggregations, FX/UVA calculations, budgeting, month closing, debt/net worth, project costs, money leakage signals, and local semantic search/chat. |
| `web_app/*.py` | `backend-api-engineer` | Flask REST API, upload & intake job lifecycle, validation, and secure server defaults. |
| `web_app/frontend_static/` | `ui-ux-expert` | Interactive Plotly.js dashboard UI, Financial Trust design system, FX toggle, and assistant panel. |
| `tests/` | `qa-verifier` | Independent unit tests and `tests/intent_evals/` verifying `INV-01..11` and `INT-001..009`. |

---

## Setup & Running

### 1. Environment Setup
```bash
pip install -r requirements.txt
```

Create a `.env` file in the project root:
```env
GEMINI_API_KEY=your_gemini_api_key_here
DATA_SOURCE=local
```

### 2. Run the Web Dashboard
```bash
python web_app/app.py
```

The app has no login: **do not publish it on the internet**. It answers only on this computer, and refuses requests from other websites. To open it by another name, for example over a private network, list the name in `.env`:

```env
ALLOWED_HOSTS=my-computer.example.net
```

The **Auto / ☀ / ☾** control at the top sets the colors. Auto is dark from 19:00 to 07:00.

### 3. Batch CLI Statement Intake
Place statement PDFs in `local_input/` and run:
```bash
python main.py load
```

### 4. Run Tests
```bash
python -m unittest discover -s tests -v
```
