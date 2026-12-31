# INT-004: Debt Aggregation, Active Installment Ledger & UVA Loan Monitoring

- **Status**: `in_progress` (reopened for `c2` to `c4`; earlier cycles remain `verified`)
- **Phase**: Phase 3 — Debt & Net Worth Visibility
- **Depends On**: `INT-002`
- **Invariants**: `INV-01`, `INV-04`, `INV-07`, `INV-09`, `INV-10`
- **Owner Roles**: `db-architect`, `analytics-specialist`, `backend-api-engineer`, `ui-ux-expert`
- **Verifier**: `qa-verifier`

---

## User Outcome
Understand total debt in one place — combining credit card balances, active installment plans (`cuotas`), and manually tracked Argentine loans — and actively monitor **UVA-indexed loans** (`interest rate + UVA indexation`) to spot real-terms debt leakage early.

---

## Behavioral Contract

### 1. Storage (`db-architect`)
- Create `debts` table supporting standard and **UVA-indexed loans**:
  - `id`, `name`, `lender`, `debt_type` (`uva_loan | personal_loan | other`), `is_uva_indexed`, `original_principal`, `principal_remaining`, `principal_unit` (`ARS | USD | UVA`), `interest_rate_tna`, `monthly_payment_units`, `remaining_installments`, `start_date`, `updated_at`.
- Create `debt_payments` (optional payment/valuation log) to track historical monthly installments paid and principal reduction over time.

### 2. Analytics (`analytics-specialist`)
- **Total Debt Summary**: Aggregates (a) current unpaid credit card statement balances, (b) latest-snapshot remaining `upcoming_installments`, and (c) manual `debts` converted at the latest `uva_rates` (for `UVA` principal) and optional `fx_rates` (when UI toggle is active).
- **Active Installment Ledger**: Parses `C.xx/yy` credit card charges to list each active plan (`normalized_merchant`, `current_cuota`, `total_cuotas`, `remaining_cuotas`, `monthly_amount`, `currency`, `payoff_month`) and calculates **cash flow freed next month** from finishing plans.
- **UVA Loan Leakage Monitor**:
  - Computes current ARS principal (`principal_remaining_uva × latest_ars_per_uva`) and projected next monthly payment (`monthly_payment_units × latest_ars_per_uva`).
  - Compares historical `uva_rates` growth against `fx_rates` (USD MEP) over the same period to quantify:
    - Pure UVA principal growth in ARS (indexation drag).
    - TNA interest component.
    - **Effective real-terms USD change** (flagging a UVA leakage alert whenever UVA rises faster than USD MEP).
- **Cost of Debt Breakdown**: Aggregates credit card financing interest (`intereses financiacion`, `intereses punitorios`), `impuesto de sellos`, and card maintenance fees per month.

### 3. API & UI (`backend-api-engineer`, `ui-ux-expert`)
- Expose `GET /api/debt/summary`, `GET /api/debt/installments`, `GET/POST/PUT/DELETE /api/debts`, and `POST /api/debts/<id>/payments`.
- Add a dedicated **Debt** section inside the Debt & Net Worth tab showing Total Debt, UVA Loan Monitor cards (with ARS vs. USD real-cost delta), Active Installment Ledger, and Cost of Debt trend.

---

## Non-Goals
- No automated credit bureau or bank loan API polling.

---

## Verification Criteria (`tests/intent_evals/`)
1. A UVA loan of `10,000 UVA` remaining at `ars_per_uva = 1,200` values at `12,000,000 ARS`; when `ars_per_uva` rises to `1,320` (+10%) while USD MEP stays flat at `1,200`, the UVA monitor reports `+1,200,000 ARS` indexation growth and `+1,000 USD` (+10%) real-terms USD debt increase (`INV-04`).
2. An active `C.06/06` installment plan appears in "cash flow freed next month", while `C.03/06` shows 3 remaining cuotas and payoff month +3 months.

---

## Cycle 2 — Card Payments Reduce Card Debt

- **Cycle status**: `in_progress` (implemented; pending independent verification)
- **Depends On**: `INT-001 c4`
- **Invariants**: `INV-01`, `INV-03`, `INV-04`, `INV-05`, `INV-07`
- **Owner Roles**: `analytics-specialist`, `backend-api-engineer`, `ui-ux-expert`

### Problem
Card debt equals the latest statement's net charges. It ignores later payments, and it ignores any unpaid amount from earlier statements.

### Contract
1. **Unpaid balance**: for each card and currency, as of a given date, `unpaid = MAX(0, carried balance + statement net charges - payments)`.
2. **One payment, counted once**: the bank debit and the card's `SU PAGO` credit are the same payment when paired by `INT-001 c4`.
3. **Assigning a payment**: use the card credit, then the network named in the bank debit, then the bank's only card. If the card is still unclear, do not reduce any balance; return the payment as `unallocated_payments` and show it in the Debt view.
4. **Partial payments**: any unpaid remainder carries into the next cycle.
5. **Currency**: a payment reduces only the balance in its own currency. Paying a USD balance in ARS is left unallocated.
6. **Traceability**: each card balance lists its statement and the payments applied, with source files.
7. **Early payments**: an amount paid beyond the balance reduces the next statement, unless another currency on that card is still unpaid; then it is unallocated.
8. **Incomplete history**: payments dated before the first loaded statement are ignored. If a statement is missing (closings more than 45 days apart), the balance restarts at the next one and the Debt view says so.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `004-c2-1` | Visa charges `300,000`, closing `2026-07-20`; `PAGO TARJETA VISA -300,000` on `2026-08-05` | Card debt is `300,000` on `2026-08-04` and `0` on `2026-08-05` |
| `004-c2-2` | The next statement also contains `SU PAGO +300,000` | The payment is applied once |
| `004-c2-3` | A payment of `100,000` against `300,000` | Card debt is `200,000` |
| `004-c2-4` | After `004-c2-3`, the next statement adds `50,000` of charges and no other payment | Card debt is `250,000` |
| `004-c2-5` | Visa and Mastercard at one bank, and an unspecific `PAGO TARJETA` with no paired card credit | Neither balance changes; the payment is reported as unallocated |
| `004-c2-6` | Balances of `300,000 ARS` and `100 USD`; an ARS payment of `300,000` | `0 ARS` and `100 USD` remain |
| `004-c2-7` | A payment is applied | Remaining future installments are unchanged |

## Cycle 3 — No Paid or Repeated Card Debt

- **Cycle status**: `in_progress` (requested by the user; implemented; pending independent verification)
- **Depends On**: `INT-004 c2`, `INT-003 c6`, `INT-005 c3`
- **Invariants**: `INV-01`, `INV-03`, `INV-04`, `INV-07`
- **Owner Roles**: `analytics-specialist`, `ui-ux-expert`

### Problem
A statement loaded without the network of the card became a second card: its payments never reached it and its installments were added again. Statements marked as paid in the Overview still counted as debt. The Debt view showed two different totals.

### Contract
1. Statements without a network belong to the bank's only named card. If both closed less than 15 days apart, or the bank has several named cards, they stay separate.
2. Installments come only from the latest statement of that card.
3. A statement marked as paid in the Overview has no unpaid balance from its payment date, or from today if that is earlier. This includes what it carried from earlier statements. A payment found later is not subtracted again.
4. Both totals in the Debt view value the mortgage of a house as `INT-005 c3` does.
5. The Debt view warns when the monthly payment of a UVA loan does not cover its interest.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `004-c3-1` | A statement without network closing `2026-10-22`, a Visa statement closing `2026-11-19`, and a Visa payment on `2026-11-02` | One card; the payment clears the first statement |
| `004-c3-2` | Both statements list installments | Only the later ones count |
| `004-c3-3` | Both statements close within 15 days | Two cards |
| `004-c3-4` | A statement marked as paid | Its unpaid balance is `0` from the payment date, and a later statement adds only its own charges |
| `004-c3-5` | A house in dollars with a UVA mortgage | Debt summary and Net Worth show the same total debt |

## Cycle 4 — The Same Bill on Every Screen

- **Cycle status**: `in_progress` (decided by the user; implemented; pending independent verification)
- **Depends On**: `INT-004 c3`, `INT-003 c6`
- **Invariants**: `INV-03`, `INV-04`, `INV-05`
- **Owner Roles**: `analytics-specialist`

### Problem
The Overview treated a statement without its network as another card and warned about a missing statement. Overview and Debt also added up different rows.

### Contract
1. The Overview recognizes the card of a statement as `c3` does.
2. Both screens add up every row of the statement that is not a payment or a transfer. A charge kept out of the budget counts, because the bank bills it.
3. Payment dates and paid marks saved before keep working.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `004-c4-1` | A statement without network and, a month later, a Visa statement | Both are the Visa card, and there is no missing statement warning |
| `004-c4-2` | The first one is marked as paid | It has no unpaid balance |
| `004-c4-3` | Both close within 15 days | Two cards |
| `004-c4-4` | A charge kept out of the budget and a payment row | Both screens count the charge and not the payment |

---

## Cycle 5 — Card Payment Credits Are Neutral

- **Cycle status**: `in_progress` (decided by the user; implemented; pending independent verification)
- **Depends On**: `INT-004 c2`, `INT-001 c4`
- **Invariants**: `INV-02`, `INV-03`
- **Owner Roles**: `intake-engineer`, `analytics-specialist`

### Problem
A card's own payment credit ("SU PAGO") counted as a refund. That reduced the card's spending, and it reached Triage when the bank debit was not paired.

### Contract
1. A positive card credit whose text reads as a payment (`SU PAGO`, `PAGO`, `ACREDITACION`) is category `Payment`, flow `transfer`, excluded from the budget, whether or not a bank debit is paired.
2. It never appears in Triage.
3. Payments already stored are corrected when transfers are reconciled.
4. A refund credit is unchanged.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `004-c5-1` | Card charges `1,000` and `SU PAGO 400` with no bank debit loaded | Spending is `1,000`; the payment is neutral and not in Triage |
| `004-c5-2` | A payment already stored as a refund | After reconciliation it is `Payment`, `transfer`, excluded |
| `004-c5-3` | `DEVOLUCION COMPRA` on a card | Still a refund |

