# Canonical Financial Domain Definitions

This glossary is the single authoritative definition for financial concepts across `db/`, `data_load/`, `data_analysis/`, `web_app/`, and `tests/`.

---

## 1. Accounts & Asset Classes

| Concept | Definition |
|---|---|
| **Account** | A distinct financial container owned by the user, identified by `(bank, account_type, card_network, name)`. |
| **`account_type`** | One of: `checking`, `savings`, `wallet` (e.g., Cencopay, Mercado Pago), `tdc` (credit card), `broker` (e.g., Balanz, IOL), `cash`, `crypto`, or `loan`. Legacy statements use `account` for checking/savings until mapped to a specific `account_id`. |
| **`asset_class`** | Classification for `accounts` rows in Net Worth: `liquid` (checking, savings, wallet, cash), `investment` (FCI, Plazo Fijo, broker/CEDEARs/stocks/bonds, crypto), or `liability` (credit cards, loans). Real estate (`real_estate`) and locked retirement plans (`retirement`) are modeled inside the `investments` module (`INT-008`), keeping `accounts.asset_class` strictly `('liquid', 'investment', 'liability')`. |

---

## 2. Transactions & Cash-Flow Semantics

| Concept | Definition |
|---|---|
| **Transaction** | An immutable ledger movement (`flow`) with `date`, `close_date` (for credit cards), signed `amount`, native `currency`, raw `description`, `normalized_merchant`, and `flow_type`. |
| **`flow_type`** | Strictly one of:<br>- `expense`: Outflow that reduces Net Worth.<br>- `income`: Inflow that increases Net Worth (salary, freelance, interest, dividends). Budget income counts ARS only: dollars are not income, and the ARS that lands from a dollar sale in Balanz is income (`INT-003 c11`).<br>- `refund`: Credit offsetting an expense (bonification, chargeback, promo rebate). A card's own payment credit ("SU PAGO") is not a refund: it is a `transfer` with category `Payment` (`INT-004 c5`).<br>- `transfer`: Internal movement between owned accounts, including paying a credit card.<br>- `investment_move`: Cash moving between a liquid account and an investment holding/plan (neutral to Net Worth and excluded from consumption expenses, but credited toward `20% Savings & Invest` in budget progress). Applies to principal in both directions: contributions and redemptions. Interest, dividends, and coupons are `income`; commissions and taxes are `expense`. |
| **Sign Convention** | Outflows/charges are **negative** (`< 0`); inflows/refunds/credits are **positive** (`> 0`). Net spend over a scope is `MAX(0, -SUM(amount))` across `flow_type IN ('expense', 'refund')` where `excluded_from_budget = 0`. |
| **Budget Period (`YYYY-MM`)** | Credit card (`tdc`) movements belong to their statement `close_date` month (`YYYY-MM`), falling back to `date` if absent. Bank account, wallet, and manual cash-flow movements belong to their `date` month. |
| **Same-Bank TDC Payment Rule** | A credit card is assumed to be paid from the checking/savings account at the **same bank**. Bank-side card-payment debits and card-side `"su pago"` / `"pago tarjeta"` credits are both tagged `flow_type = 'transfer'` and `excluded_from_budget = 1`, preventing double-counting as spend or income. |
| **Owned-Account Transfer** | Any transfer between two accounts owned by the user (same-bank or cross-bank via own CUIT/CBU/CVU/name or an unambiguous opposite-sign transfer pair; equal amounts alone are not enough) is tagged `flow_type = 'transfer'` and `excluded_from_budget = 1`. |
| **Normalized Merchant** | Canonical merchant label formed by stripping installment tags (`C.03/12`, `CUOTA 03/12`), transaction/reference codes, and branch noise while preserving raw `description` unmodified for auditability. |

---

## 3. Multi-Currency, FX & UVA Rates

| Concept | Definition |
|---|---|
| **Native Currency Storage** | Transactions, balance snapshots, investments, and upcoming installments are always stored in their **original currency** (`ARS` or `USD`, plus `UVA` for UVA-indexed loan principal). **Never convert currency during ingestion.** |
| **Manual `fx_rates`** | User-maintained historical exchange rates (`as_of_date`, `ars_per_usd_mep`, optional `ars_per_usd_official`). Whenever conversion is requested and no exact date/month match exists, use the **last available rate** (`ORDER BY as_of_date DESC LIMIT 1`) and expose that rate + date to the UI. |
| **UI Dual-Currency + Toggle** | The dashboard displays **both `ARS` and `USD` together** (no forced segregation) and provides a **UI toggle button** to convert values on the fly into a unified currency using the last available manual FX rate. |
| **Manual `uva_rates`** | User-maintained UVA index values (`as_of_date`, `ars_per_uva`) used to value UVA-indexed loan principal and measure UVA indexation growth over time. |

---

## 4. Budgeting (20/70/10 Principle)

| Macro Group | Target Share | Default Categories |
|---|---|---|
| **70% Needs/Fixed Pays** | 70% of Net Income | `Supermarket`, `Utilities`, `Insurance`, `Housing/Rent`, `House Loan`, `Health`, `Taxes/Fees` |
| **20% Savings & Invest** | 20% of Net Income | `Savings`, `Investment`, `Retirement & Life Insurance`, `Car Plan` |
| **10% Leisure & Others** | 10% of Net Income | `Leisure`, `Streaming`, `Food Delivery`, `Other/Uncategorized` |

Two categories are outside the budget: `Transfer` always has `flow_type = 'transfer'`, and `Salary` is `income`.

`Retirement & Life Insurance` and `Car Plan` are savings, even when charged to a credit card. They count in the 20% group and are not part of Monthly Net Expenses (`INT-003 c10`). This table and `CATEGORY_TO_MACRO_GROUP` in `data_load/categorize.py` list the same categories.

- **Fixed Rule**: Food delivery (`Rappi`, `PedidosYa`, `UberEats`, etc.) is **always** `Food Delivery` (`10% Leisure & Others`).
- **Budget Target**: Monthly limit per Macro Group and/or Category, measured against monthly Net Income (bank inflows + manual income entries).
- **Savings & Invest Credit**: `flow_type = 'investment_move'` contributions net of redemptions (monthly floor of `0`) and standalone unlinked `investment_events` (`event_type = 'contribution'`, `linked_transaction_id IS NULL`) credit **`20% Savings & Invest`** without inflating consumption expenses (`Net Monthly Expenses`). Linked events never double-count.
- **Savings Rate**: `(Monthly Net Income − Monthly Net Expenses) / Monthly Net Income`.
- **Budget or Overview**: Budget shows how money is spent; card purchases count in their statement closing month. The Overview (section 7) decides what has to be paid in a month and what is left. Their months are not meant to match.

---

## 5. Debt, UVA Loans, Investments & Two-Tier Net Worth

| Concept | Definition |
|---|---|
| **Two-Tier Net Worth (`INT-008`)** | - **Total Net Worth (`scope='total'`)**: `Liquid Cash + Marketable Investments + Long-Term Locked Retirement + Real Estate − Total Debt`.<br>- **Liquid & Marketable Net Worth (`scope='liquid'`)**: `Liquid Cash + Marketable Investments − Non-Mortgage Debt` (excluding `retirement`, `real_estate`, and any `debts` row linked to an active `real_estate` holding). |
| **Investment Holding (`INT-008`)** | Tracked wealth holding across `vehicle_type` in `stock`, `bond`, `retirement`, `real_estate`, or `fund_deposit`, tagged by `liquidity_tier` (`market_liquid`, `long_term_locked`, `illiquid_equity`) and `jurisdiction` (`onshore` / `offshore`). Separates Net Contributed `cost_basis` from `current_value` and realized yield (`dividend_coupon`). |
| **Home Equity Bridge** | A `real_estate` holding linked via `linked_debt_id` to an active loan in `debts` (including UVA-indexed mortgages), computing `Net Home Equity = Property Value − Linked Mortgage` and `LTV %`. |
| **Balance Snapshot** | A point-in-time `stock` reading (`account_id`, `as_of_date`, `balance`, `currency`, `source: 'statement' | 'manual'`). |
| **Total Debt** | Sum of: (1) unpaid credit card balances as of the requested date (carried balance + statement net charges − payments, each payment counted once), (2) remaining unbilled credit card installment principal (`upcoming_installments`, latest snapshot per card), and (3) manually aggregated non-card loans (`debts`). A statement marked as paid in the Overview has no unpaid balance from its payment date, or from today if that is earlier. A statement loaded without its card network belongs to the bank's only named card (`INT-004 c3`). |
| **Mortgage Valuation** | Net Worth values a mortgage linked to a house in the house's currency at the MEP rate, and counts it from the date of the house (`INT-005 c3`). |
| **Active Installment Plan** | A recurring credit card purchase tagged `C.xx/yy`, tracking current installment, remaining installments (`yy - xx`), monthly cuota, payoff month, and cash flow freed once paid off. |
| **UVA-Indexed Loan** | A manually tracked loan whose remaining principal is denominated in **UVAs** (`principal_remaining` in `UVA`) with a fixed annual interest rate (`interest_rate_tna`). Its ARS balance equals `principal_remaining_uva × latest_ars_per_uva`, and its **effective cost** combines `interest + UVA indexation`. |
| **UVA Leakage Signal** | Tracks month-over-month ARS principal/payment expansion from UVA indexation + interest, and compares UVA growth against USD MEP movement to flag when a UVA loan is getting more expensive in real USD terms. |

---

## 6. Money Leakage & Semantic Search

| Concept | Definition |
|---|---|
| **Money Leakage** | Avoidable, unintended, or silently growing drains on wealth: (1) UVA loan indexation + interest drag, (2) forgotten active recurring subscriptions, (3) recurring price creep, (4) duplicate charges within 48h, (5) bank/card maintenance fees, financing interest, and USD-on-ARS FX tax perceptions, (6) `Other/Uncategorized` blind spots, (7) high-frequency small discretionary spend (*gastos hormiga*) ranked by annualized cost, and (8) funds with an annual fee above `1.25%`. The same screen also shows (9) bonds that mature within 60 days, a reminder with no cost. |
| **Embedding Encoder** | What turns a text into a 384-number vector, always on the user's computer. **Primary**: `all-MiniLM-L6-v2`, used when a copy is already on the computer. **Fallback**: `local_semantic_hash`, deterministic word lists built into the app. Vectors of different encoders have the same size but cannot be compared. |
| **Vector Record** | The encoder and text each stored vector comes from (`transaction_vector_state`). A vector is rebuilt when its encoder is not the one in use or its movement's text changed (`INT-006 c2`). |
| **Semantic Vector Document** | A vector made by the encoder in use and stored in `transaction_vectors` (`sqlite-vec`), constructed from normalized merchant, raw description, category, macro group, and user notes — excluding raw numeric amounts and dates so similarity reflects meaning rather than magnitudes. |

---

## 7. Month Closing, Base Expenses & Projects

| Concept | Definition |
|---|---|
| **To Pay** | The card statements whose **payment date** is in the month, with their full amount, and the house loan. The full amount is every row that is not a payment or a transfer, also those kept out of the budget (`INT-004 c4`). The payment date is estimated as 10 days after closing until the user enters it. |
| **Paid Mark** | The user's own confirmation that a card statement or the house loan was paid. Bank movements never set it. |
| **Month Income** | Income the user enters by hand for a month, in pesos: `salary`, `bonus`, `bond_coupon`, `dividend`, or `reimbursement`. |
| **Reimbursement** | Money returned by someone the user paid for. It counts as month income, because the full card statement is in the total to pay (`INT-003 c8`). |
| **Left Over** | Month Income − card statements − house loan. |
| **Month Closing** | The month's checklist and totals, confirmed by the user. A closed month cannot be edited until reopened. |
| **Base Expenses** | Mortgage, Utilities, Supermarket, Retirement plans (`Retirement & Life Insurance`), and Toyota Plan (`Car Plan`). It does not change To Pay or Left Over (`INT-003 c9`). |
| **Project Expense** | A cost registered by hand under a named project, with its registration date, amount, currency, and optional PDF. It counts in the month of its registration date, paid or not, and is not added to To Pay, Left Over, or Base Expenses (`INT-009`). |
| **Project Payment Date** | Set by **Mark as paid**; empty means not paid. |
