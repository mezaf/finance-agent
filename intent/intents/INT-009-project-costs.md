# INT-009 — Project Costs from PDFs

- **Status**: `in_progress` (requested by the user; implemented; pending independent verification)
- **Invariants**: `INV-01`, `INV-04`, `INV-05`, `INV-06`, `INV-09`
- **Owner Roles**: `db-architect`, `intake-engineer`, `analytics-specialist`, `backend-api-engineer`, `ui-ux-expert`

## User Outcome
Track what a project, such as a terrace, costs each month, loading its PDFs.

## Behavioral Contract
1. A **Projects** tab adds an expense: project, date, amount, currency, description, and an optional PDF.
2. The date, total, and currency are suggested from the text of the PDF, read locally. Nothing is stored until the user confirms. What cannot be read stays empty.
3. The same PDF is stored once.
4. Each project shows its total and its cost per month, in the currency of each expense.
5. The Overview shows the project costs of the month in pesos at the month's rate. They are **not** added to **To pay**, **Left over**, or **Base expenses**, because a payment may already be on a card statement.

## Non-Goals
Reading scanned images, budgets per project, and matching expenses with bank or card movements.

## Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `009-1` | An invoice with a subtotal, tax, a due date, and a total | The issue date and the final total are suggested |
| `009-2` | A PDF without readable text | It can be saved with typed values |
| `009-3` | The same PDF twice | The second is rejected |
| `009-4` | Expenses in two months and two currencies | Totals are per month and currency |
| `009-5` | A project expense in a month | The Overview shows it; **To pay** does not change |

## Cycle 2 — Paid or Not

- **Cycle status**: `in_progress` (requested by the user; implemented; pending independent verification)
- **Invariants**: `INV-04`, `INV-05`, `INV-06`
- **Owner Roles**: `db-architect`, `analytics-specialist`, `backend-api-engineer`, `ui-ux-expert`

### Contract
1. The date of an expense is its **registration date**. It defaults to today and can be changed. Reading a PDF does not change it (replaces the date suggestion of contract point 2).
2. A new expense is not paid. **Mark as paid** records today as its payment date. Pressing it again, after confirming, clears it.
3. Each project shows what is not paid yet, per currency.
4. An expense counts in the month of its registration date, paid or not.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `009-c2-1` | An expense is marked as paid | Its payment date is stored; not paid yet goes down; its month and total do not change |
| `009-c2-2` | It is marked as not paid | The payment date is removed |
| `009-c2-3` | An invalid date or an unknown expense | It is rejected |
| `009-c2-4` | Expenses from before this change | They are kept as not paid |
