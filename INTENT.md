# Finance Agent — Intent North Star

**Finance Agent** is a local-first, free-first personal finance system for Argentina designed around seven user outcomes:
1. **Load Financial Data** — reliably ingest Argentine bank statements (checking/savings + credit cards), digital wallets, and manual entries without losing or duplicating records.
2. **Establish & Track a Budget** — anchor the **20/70/10** budget (`70% Needs/Fixed Pays`, `20% Savings & Invest`, `10% Leisure & Others`) to real monthly income across both bank accounts and credit cards.
3. **Understand Net Worth & Ongoing Investments** — measure **Two-Tier Net Worth** (`Total Wealth` incl. Real Estate & Offshore Retirement vs. `Liquid & Marketable Only`) and ongoing investments (stocks/CEDEARs, bonds/ONs, offshore retirement, house) over time in native currencies (`ARS` / `USD`) with an on-the-fly UI FX conversion toggle.
4. **Understand Debt** — track credit card balances, active installment plans (`cuotas`), and manually aggregated loans — with first-class **UVA-indexed loan** monitoring (`TNA + UVA indexation`).
5. **Reduce Money Leakage** — proactively surface hidden subscriptions, price creep, UVA/interest drain, bank/card fees, USD-on-ARS FX tax perceptions, duplicate charges, uncategorized spend, annualized *gastos hormiga*, and high fund fees, with a reminder of bonds about to mature, backed by free local semantic search (`sqlite-vec`).
6. **Close Each Month** — know what has to be paid, with which income, and what is left, confirmed by hand.
7. **Track Projects** — know what a project costs, from its PDFs, and what is already paid.

---

## Single Source of Truth

This repository follows **Intent-Driven Development (IDD)** with strict **Segregation of Duties**:
- **Domain Glossary**: [`intent/domain.md`](intent/domain.md)
- **System Invariants**: [`intent/invariants.md`](intent/invariants.md)
- **Agent Roles & Boundaries**: [`AGENTS.md`](AGENTS.md) and [`intent/roles/`](intent/roles/)
- **Capability Intents**: [`intent/intents/`](intent/intents/)

No code change is valid unless it maps to an approved intent in `intent/intents/` and preserves every invariant in `intent/invariants.md`.

---

## Active Intent Registry

| ID | Title | Phase | Owner Role(s) | Status |
|---|---|---|---|---|
| [`INT-001`](intent/intents/INT-001-intake-transfers-and-rules.md) | Intake, Same-Bank TDC Transfers, Merchant Normalization & Editable Rules | Phase 1 | `db-architect`, `intake-engineer`, `backend-api-engineer`, `ui-ux-expert` | `in_progress` (`c4` to `c8`) |
| [`INT-002`](intent/intents/INT-002-multicurrency-fx-and-accuracy.md) | Multi-Currency Native Storage, Manual FX Toggle & Accounting Accuracy | Phase 1 | `db-architect`, `analytics-specialist`, `backend-api-engineer`, `ui-ux-expert` | `verified` |
| [`INT-003`](intent/intents/INT-003-cashflow-and-budgeting.md) | Unified Cash Flow & 20/70/10 Budgeting | Phase 2 | `db-architect`, `analytics-specialist`, `backend-api-engineer`, `ui-ux-expert` | `in_progress` (`c2`, `c6` to `c10`) |
| [`INT-004`](intent/intents/INT-004-debt-installments-and-uva-monitoring.md) | Debt Aggregation, Active Installment Ledger & UVA Loan Monitoring | Phase 3 | `db-architect`, `analytics-specialist`, `backend-api-engineer`, `ui-ux-expert` | `in_progress` (`c2` to `c4`) |
| [`INT-005`](intent/intents/INT-005-net-worth-and-savings.md) | Net Worth & Savings Rate | Phase 3 | `db-architect`, `analytics-specialist`, `backend-api-engineer`, `ui-ux-expert` | `in_progress` (`c2`, `c3`) |
| [`INT-006`](intent/intents/INT-006-money-leakage-and-semantic-search.md) | Proactive Money Leakage Detection & Local Semantic Search (`sqlite-vec`) | Phase 4 | `db-architect`, `intake-engineer`, `analytics-specialist`, `backend-api-engineer`, `ui-ux-expert` | `in_progress` (`c2`) |
| [`INT-007`](intent/intents/INT-007-dashboard-ux-and-workspace-hygiene.md) | Modular Dashboard UX, Multi-Turn Chat & Workspace Hygiene | Phase 4 | `backend-api-engineer`, `ui-ux-expert`, `qa-verifier` | `in_progress` (`c2` to `c5`) |
| [`INT-008`](intent/intents/INT-008-investments-and-wealth-portfolio.md) | Investments & Two-Tier Wealth Portfolio (House, Bonds, Stocks, Offshore Retirement) | Phase 5 | `db-architect`, `analytics-specialist`, `backend-api-engineer`, `ui-ux-expert` | `in_progress` (`c3`) |
| [`INT-009`](intent/intents/INT-009-project-costs.md) | Project Costs from PDFs | Phase 3 | `db-architect`, `intake-engineer`, `analytics-specialist`, `backend-api-engineer`, `ui-ux-expert` | `in_progress` (`c2`) |

> Status lifecycle: `proposed` → `approved` → `in_progress` → `verified` (only `qa-verifier` evidence can promote an intent to `verified`).

---

## Reliability Cycle — Order & Release Gate

New capabilities, including `INT-008 c2`, wait until this cycle is `verified`. The cycles that the user asked for directly went ahead of it; they are also pending verification.

1. `INT-001 c4` — no lost movements; own transfers and card payments recognized across files.
2. `INT-003 c2` — investments separated from spending and income.
3. `INT-004 c2`, then `INT-005 c2` — correct debt and Net Worth on every date.
4. `INT-007 c2` — the assistant answers from those corrected numbers.

**Release gate**: besides the automated criteria, one real month covering at least two banks and one credit card must match totals the user calculated by hand, within `0.01` per currency: income, expenses, savings, card debt, and Net Worth. The check runs locally. Real statements and personal data are never committed; only the pass/fail result is recorded.
