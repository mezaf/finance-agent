# INT-008: Investments & Two-Tier Wealth Portfolio

- **Status**: `in_progress` (reopened for `c3`; cycle 1 remains `verified`)
- **Phase**: Phase 5 — Full Wealth & Ongoing Investments
- **Depends On**: `INT-001`, `INT-002`, `INT-003`, `INT-004`, `INT-005`, `INT-006`
- **Invariants**: `INV-01`, `INV-04`, `INV-05`, `INV-06`, `INV-07`, `INV-08`, `INV-09`, `INV-10`, `INV-11`
- **Owner Roles**: `db-architect`, `analytics-specialist`, `backend-api-engineer`, `ui-ux-expert`
- **Verifier**: `qa-verifier`

---

## User Outcome
Track ongoing investments and long-term wealth across **Stocks/ETFs/CEDEARs**, **Bonds/ONs/Treasuries**, **Offshore Retirement Plans**, and **House / Real Estate** (linked to active mortgages) with manual local valuations, a **Two-Tier Net Worth** view (`Total Wealth` vs. `Liquid & Marketable Only`), and **20% Savings & Invest** budget integration confirmed via Triage.

---

## Behavioral Contract

### 1. Storage (`db-architect`, `SCHEMA_VERSION = 8`)
- Preserve `accounts.asset_class IN ('liquid', 'investment', 'liability')` unchanged (real estate is modeled in `investments`, never `accounts`).
- Create `investments` covering `vehicle_type IN ('stock', 'bond', 'retirement', 'real_estate', 'fund_deposit')`, `liquidity_tier IN ('market_liquid', 'long_term_locked', 'illiquid_equity')`, `jurisdiction IN ('onshore', 'offshore')`, native `currency IN ('ARS', 'USD')`, `ticker`, `custodian`, `quantity`, `cost_basis`, `current_value`, bond fields (`coupon_rate_pct`, `coupon_frequency`, `maturity_date`, `next_payout_date`), ongoing/retirement fields (`recurring_target_amount`, `recurring_frequency`, `unlock_date`, `annual_fee_pct`), and optional `linked_debt_id` FK → `debts(id)`.
- Create `investment_events` ledger (`event_type IN ('contribution', 'withdrawal', 'dividend_coupon', 'valuation', 'capex', 'fee')`) with optional unique `linked_transaction_id` FK → `transactions(id)` for idempotent Triage-confirmed funding reconciliation.
- Provide atomic CRUD, `record_investment_event`, `link_transaction_to_investment`, `batch_checkin_investment_valuations`, and event reversal on delete.

### 2. Analytics (`analytics-specialist`)
- **`get_investment_portfolio_summary(conn, month, convert_to, scope)`**:
  - Separate **Net Contributed Cost Basis** from **Unrealized P&L + Realized Coupons/Dividends** (`INV-04`).
  - Support native `ARS` / `USD` breakdown plus on-the-fly manual MEP FX conversion (`INV-01`).
  - Compute **Home Equity Bridge** for `real_estate` holdings linked to `INT-004` `debts` (including UVA-indexed loans): `net_equity = current_value − linked_debt`, `equity_pct`, and `ltv_pct`.
  - Track recurring monthly DCA / retirement plans (`funded_this_month`, `ytd_contributions`, `streak_months`, `annual_fee_pct` drag).
  - Return breakdowns by `vehicle_type`, `liquidity_tier`, `jurisdiction`, and `currency`.
- **Two-Tier Net Worth (`get_net_worth(..., scope='total'|'liquid')`)**:
  - `scope='total'`: Liquid Cash + Marketable Investments + Locked Retirement + Real Estate minus All Debt (avoiding double-counting when an `investments` row links `account_id`).
  - `scope='liquid'`: Liquid Cash + Marketable Investments minus Non-Mortgage Debt (excluding `retirement`, `real_estate`, and debts linked to an active `real_estate` holding).
  - Use latest `'valuation'` event on or before `cutoff_date` (`INV-07`).
- **20% Budget Integration (`get_budget_status`)**:
  - Credit `flow_type = 'investment_move'` outflows (confirmed via Triage) and standalone unlinked `investment_events` (`event_type = 'contribution'`, `linked_transaction_id IS NULL`) toward **`20% Savings & Invest`** without double-counting linked events or inflating consumption expenses in `get_cash_flow_summary`.
- **Leakage Signals (`get_money_leakage`)**:
  - Add `investment_fee_drag` (`annual_fee_pct > 1.25%`) and `bond_maturity_upcoming` (bond maturing within `0..60` days).

### 3. API & UI (`backend-api-engineer`, `ui-ux-expert`)
- Expose `/api/investments` CRUD, `GET /api/investments/summary`, `/api/investments/events` & `POST /api/investments/<id>/events`, `POST /api/investments/checkin`, `scope=total|liquid` on `GET /api/net_worth`, and optional `investment_id` linking on `PATCH /api/transactions/<id>` (defaulting to `flow_type='investment_move'`, `category='Investment'`, `macro_group='20% Savings & Invest'`).
- Add a dedicated **5th primary tab: `Investments`** (`js/investments.js`) with Two-Tier Net Worth toggle (synced with `Debt & Net Worth`), 4 vehicle views, 60-second batch valuation check-in modal, event logging modal, vehicle-adaptive holding modal, and Triage **Link Investment (20%)** dropdown.

---

## Non-Goals (Cycle 1)
- No automated broker statement PDF/CSV import yet (deferred to `INT-008 c2`).
- No paid market price feeds or live web scraping (`INV-09`).

---

## Verification Criteria (`tests/intent_evals/`)
1. Holdings across `stock` (USD + ARS CEDEAR), `bond` (USD ON + ARS LECAP), `retirement` (offshore USD), and `real_estate` (USD House) compute exact `cost_basis`, `current_value`, `unrealized_pnl`, `realized_yield`, `estimated_annual_passive_income`, and jurisdiction/liquidity splits in native and FX-converted views (`INV-01`, `INV-04`).
2. House (`185,000 USD`) linked to a UVA mortgage (`100,000 UVA @ 1,200 = 100,000 USD` at `MEP 1,200`) computes `net_equity == 85,000 USD`; `scope=total` includes House + Retirement + Mortgage, while `scope=liquid` excludes all three (`INV-07`).
3. Confirming a `-500 USD` bank debit in Triage with `investment_id` sets `manual_override=1`, `flow_type='investment_move'`, `macro_group='20% Savings & Invest'`, updates holding `cost_basis`/`current_value` idempotently (`INV-06`), credits `+500 USD` to `20% Savings & Invest` exactly once, and leaves `Net Monthly Expenses == 0`.
4. Atomic batch check-in (`POST /api/investments/checkin`), `investment_fee_drag` & `bond_maturity_upcoming` leakage signals, `v7 -> v8` migration, and all `INT-008` endpoints run 100% offline with `GEMINI_API_KEY` unset (`INV-09`).

---

## Cycle 2 — Broker Statement Import

- **Cycle status**: not started. Importing holdings from a broker statement was left out of cycle 1. The Balanz account statement loads its money movements (`INT-001`), not its holdings.

---

## Cycle 3 — House and Mortgage in One Place

- **Cycle status**: `in_progress` (requested by the user; implemented; pending independent verification)
- **Invariants**: `INV-01`, `INV-05`, `INV-09`
- **Owner Roles**: `ui-ux-expert`

### Problem
A mortgage could only be entered in another tab, and the house form did not say so. The user could not find how to enter the debt and link it to the house.

### Contract
1. **Add House** opens the holding form for a house, with only the fields a house needs.
2. **Add mortgage** in that form opens the loan form on top. The saved mortgage is selected, and the data already typed for the house is kept.
3. The loan form asks for the **total owed today**. The original amount is optional and defaults to it.
4. For UVA loans the form says that amounts are in UVA, not pesos.
5. A house without a mortgage shows a button to link one.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `008-c3-1` | A new house, and a new mortgage added from its form | Both are saved and linked; net equity is value minus debt |
| `008-c3-2` | A loan with only the total owed today | It is saved with that amount |
| `008-c3-3` | A house stored without a mortgage | It can be linked from its card |
