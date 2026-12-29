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
