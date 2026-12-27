# INT-005: Liquid + Investments − Debt Net Worth & Savings Rate

- **Status**: `in_progress` (reopened for `c2` and `c3`; earlier cycles remain `verified`)
- **Phase**: Phase 3 — Debt & Net Worth Visibility
- **Depends On**: `INT-002`, `INT-004`
- **Invariants**: `INV-01`, `INV-04`, `INV-07`, `INV-09`, `INV-10`
- **Owner Roles**: `db-architect`, `analytics-specialist`, `backend-api-engineer`, `ui-ux-expert`
- **Verifier**: `qa-verifier`

---

## User Outcome
Track true **Net Worth = Liquid Assets + Investments − Total Debt** over time via fast monthly balance snapshots (bank accounts, wallets, USD cash, FCI, Plazo Fijo, brokers/CEDEARs, crypto minus all debt), without illiquid asset clutter.

---

## Behavioral Contract

### 1. Storage (`db-architect`)
- Create `balance_snapshots(id, account_id FK, as_of_date, balance, currency, source)` where `source` is `'statement'` or `'manual'`.
- Ensure every `accounts` row has `asset_class IN ('liquid', 'investment', 'liability')`.

### 2. Analytics (`analytics-specialist`)
- Compute **Net Worth Snapshot & Timeline** using latest `balance_snapshots` per account on or before each month-end (`INV-07`):
  - `liquid_assets` (checking, savings, wallets, cash)
  - `investment_assets` (FCI, Plazo Fijo, broker/CEDEARs, crypto)
  - `total_debt` (from `INT-004`: card balances + remaining cuotas + manual/UVA loans)
  - `net_worth = liquid_assets + investment_assets − total_debt`
- Return native ARS & USD breakdowns side-by-side plus unified values when the UI FX toggle is enabled (`INV-01`).
- Compute month-over-month Net Worth delta and pair it with monthly Savings Rate from `INT-003`.

### 3. API & UI (`backend-api-engineer`, `ui-ux-expert`)
- Expose `GET/POST/PUT/DELETE /api/accounts`, `GET/POST/DELETE /api/balance_snapshots`, and `GET /api/net_worth?convert_to=...`.
- Provide a **Monthly Balance Check-In** UI (pre-filled with last month's accounts so updating balances takes ~2 minutes) and a Plotly.js Net Worth over time stacked area/line chart.

---

## Non-Goals
- No illiquid real-estate or vehicle valuation tracking.
- No live brokerage/crypto market price scraping (manual snapshots keep the app free and deterministic).

---

## Verification Criteria (`tests/intent_evals/`)
1. Given Liquid (`1,000 USD` + `500,000 ARS`), Investments (`3,000 USD`), and Debt (`1,000,000 ARS` including a UVA loan) at `fx = 1,000 ARS/USD`: Net Worth unified in USD equals `1,000 + 500 + 3,000 - 1,000 = 3,500 USD` (`INV-01`, `INV-04`).
2. Multiple balance snapshots for the same account within one month use only the latest snapshot on or before month-end (`INV-07`).

---

> **Phase 5 Evolution ([`INT-008`](INT-008-investments-and-wealth-portfolio.md))**: `accounts.asset_class` stays strictly `('liquid', 'investment', 'liability')`, while `INT-008` extends `get_net_worth` with `scope='total'|'liquid'` and dedicated `investments` holdings (`stock`, `bond`, `retirement`, `real_estate`, `fund_deposit`) so **Total Net Worth** includes House (linked to `debts`) & Offshore Retirement while **Liquid & Marketable Net Worth** preserves the accessible runway view.

---

## Cycle 2 — Net Worth Uses Debt as of Each Date

- **Cycle status**: `in_progress` (implemented; pending independent verification)
- **Depends On**: `INT-004 c2`
- **Invariants**: `INV-01`, `INV-04`, `INV-07`
- **Owner Roles**: `analytics-specialist`, `ui-ux-expert`

### Problem
Net Worth inherits the paid-card error. Its timeline also subtracts today's card balances and installments from every past month.

### Contract
1. Net Worth and each timeline month use card balances and installment snapshots known **as of that date**.
2. Paying a card changes cash and debt equally, so it does not change Net Worth.
3. If a past manual loan balance cannot be determined from `debt_payments`, the affected month is marked as estimated instead of being shown as exact. The same applies when a UVA loan has no UVA rate on or before that date.
4. A loan does not count before its start date.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `005-c2-1` | Cash `1,000,000` and card debt `300,000`; the card is then paid in full, leaving cash `700,000` | Net Worth is `700,000` before and after payment |
| `005-c2-2` | A card statement closing in July | It does not change June's Net Worth |
| `005-c2-3` | A new statement or payment is loaded for August | June and July timeline values do not change |
| `005-c2-4` | A loan with no payment history | Past months that include it are marked as estimated |
| `005-c2-5` | The `INT-008` home-equity scenario | `total` and `liquid` results do not regress |

## Cycle 3 — A House and Its Mortgage Count Together

- **Cycle status**: `in_progress` (requested by the user; implemented; pending independent verification)
- **Depends On**: `INT-005 c2`, `INT-008 c3`
- **Invariants**: `INV-01`, `INV-04`, `INV-07`
- **Owner Roles**: `analytics-specialist`, `ui-ux-expert`

### Problem
With a house in dollars and a UVA mortgage, the `ARS + USD` view showed a large negative amount in pesos next to the full house in dollars. Months before the house was added counted its mortgage alone.

### Contract
1. In the `ARS + USD` view, a mortgage linked to a house is valued in the currency of the house, at the latest MEP rate. The page shows the rate and its date. Without a MEP rate it stays in its own currency.
2. A linked mortgage counts from the first date its house has a value. Loans not linked to a house do not change.
3. The `USD` and `ARS` views keep their results for the current date.
4. The balance of a bank account always counts. Only a broker account (`investment`) linked to a holding is left out, because its balance is that holding.
5. In the month a mortgaged house is added, the monthly change says that it includes the house and shows no percentage.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `005-c3-1` | House USD `185,000`, mortgage `60,000` UVA at `1,800`, MEP `1,500`, cash ARS `1,000,000` | `ARS + USD` shows ARS `1,000,000` and USD `113,000`; home equity is USD `113,000` |
| `005-c3-2` | The house has a value only from the last month | Earlier months do not include the mortgage |
| `005-c3-3` | No MEP rate | The mortgage stays in pesos |
| `005-c3-4` | The month the house is added | The change is USD `113,000`, without a percentage |
| `005-c3-5` | A holding linked to a bank account with a balance | Liquid assets include the balance |
