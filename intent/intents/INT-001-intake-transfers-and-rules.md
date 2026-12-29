# INT-001: Intake, Same-Bank TDC Transfers, Merchant Normalization & Editable Rules

- **Status**: `in_progress` (reopened for `c4` to `c8`; earlier cycles remain `verified`)
- **Phase**: Phase 1 — Trustworthy Foundation
- **Invariants**: `INV-03`, `INV-05`, `INV-06`, `INV-08`, `INV-09`, `INV-10`
- **Owner Roles**: `db-architect`, `intake-engineer`, `backend-api-engineer`, `ui-ux-expert`
- **Verifier**: `qa-verifier`

---

## User Outcome
Load Argentine bank and wallet PDF statements reliably without losing legitimate same-day repeat purchases, without double-counting credit card payments or internal transfers, and with one-click UI triage to classify `Other/Uncategorized` items and save reusable rules.

---

## Behavioral Contract

### 1. Storage & Migrations (`db-architect`)
- Resolve `DB_PATH` relative to repository root (overridable via `FINANCE_DB_PATH` env var or explicit argument).
- Gate schema migrations behind `PRAGMA user_version` so migrations run once instead of scanning `transactions` on every write.
- Extend `transactions` with `account_id`, `normalized_merchant`, `flow_type` (`expense | income | refund | transfer | investment_move`), `notes`, and `manual_override` (`0 | 1`).
- Create `accounts` and `category_rules` tables (seeded with current deterministic rules using word-boundary patterns).
- Update `transaction_duplicate_key` to include a **statement-scoped occurrence index** so two identical same-day charges in the same PDF both persist, while re-ingesting the same statement remains idempotent.

### 2. Intake Pipeline (`intake-engineer`)
- Preserve strict sequential `Task 0 → Task 1 → Task 2 → Task 3 → Task 4` orchestration and deterministic bank ID (`bbva`, `galicia`, `bna`, `santander`, `cencopay`).
- Compute `normalized_merchant` by stripping installment tags (`C.03/12`, `CUOTA 03/12`), reference codes, and trailing branch noise while keeping raw `description` untouched.
- Classify `flow_type` deterministically:
  - Positive credits matching refund/bonification patterns → `refund`.
  - Owned-account transfers and credit card payments → `transfer` (`excluded_from_budget = 1`).
  - **Same-Bank TDC Payment Rule**: Bank-side card-payment debits (`pago tarjeta`, `debito tarjeta`, `pago visa`, `pago master`, etc.) in `account` and card-side `"su pago"` credits in `tdc` at the **same bank** both receive `flow_type = 'transfer'`.
- Evaluate `category_rules` from DB (preserving the Food Delivery → `10% Leisure & Others` invariant) and never overwrite `manual_override = 1` rows on re-evaluation.
- Generate 384-dim embeddings in Task 3 with the local encoder in use (`INT-006 c2`), over `normalized_merchant + description + category + macro_group + notes` (excluding numeric amounts/dates).

### 3. API & Triage UI (`backend-api-engineer`, `ui-ux-expert`)
- Expose `PATCH /api/transactions/<id>` to override `category`, `macro_group`, `flow_type`, or `notes` (`manual_override = 1`), and re-embed the updated transaction locally.
- Expose `GET/POST/DELETE /api/category_rules` with optional "apply to existing uncategorized items" action.
- Provide a clean UI triage workflow for `Other/Uncategorized` transactions.

---

## Non-Goals
- No currency conversion during ingestion (`INV-01`).
- No automatic scraping of bank websites.

---

## Verification Criteria (`tests/intent_evals/`)
1. Two identical `$5,000` Uber charges on the same date within one PDF produce 2 persisted rows; re-running the same PDF produces 0 additional rows (`INV-06`).
2. A BBVA checking debit `"PAGO TARJETA VISA -100000"` and a BBVA Visa credit `"SU PAGO +100000"` both get `flow_type = 'transfer'` and `excluded_from_budget = 1` (`INV-03`).
3. A manual category override on a transaction sets `manual_override = 1`, persists across rule re-runs, and updates its `transaction_vectors` entry (`INV-08`).
4. Running from `web_app/` vs. repo root resolves the exact same SQLite database path.

---

## Cycle 4 — Lossless Cross-Account Intake & Own-Transfer Detection

- **Cycle status**: `in_progress` (implemented; pending independent verification)
- **Invariants**: `INV-03`, `INV-05`, `INV-06`, `INV-08`
- **Owner Roles**: `db-architect`, `intake-engineer`, `backend-api-engineer`, `ui-ux-expert`

### Problem
- `duplicate_key` ignores the account, so equal movements in different accounts are silently dropped.
- Own transfers between banks are counted as income plus expense.
- Card payments are paired with their bank debit only when both are in the same intake batch.

### Contract
1. **Deduplication (`db-architect`)**: movement identity includes the owning account and currency. Any row skipped as a duplicate is counted in the intake result and shown to the user. Migration re-keys existing rows without deleting or merging any.
2. **Recovery (`db-architect`, `backend-api-engineer`)**: rows dropped before this cycle can be recovered by reprocessing an already processed statement. Reprocessing adds only missing rows and preserves every `manual_override`.
3. **Owner identity (`db-architect`, `backend-api-engineer`, `ui-ux-expert`)**: the user can store their own names, CUIT/CUIL, CBU/CVU, and aliases locally. These values are never logged or committed.
4. **Own transfers (`intake-engineer`)**: a deposit or wallet movement is an own transfer when either:
   - it reads as a transfer and matches a stored owner identity (salaries, fees, and taxes naming the owner do not count); or
   - it pairs one-to-one with an opposite movement in another owned account: same currency, difference `<= 0.01`, at most 3 days apart, and both descriptions read as transfers.
5. **No guessing (`INV-05`)**: equal amounts alone never create a pair. If several candidates fit, none is tagged and all are sent to Triage as possible transfers.
6. **Pairing across files (`intake-engineer`)**: own-transfer and same-bank card-payment pairing also considers persisted movements. Results do not depend on file load order. `manual_override = 1` rows are never changed.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `001-c4-1` | `COMISION MANTENIMIENTO -5000`, same date and close date, in Galicia savings, Galicia checking, and Santander (three files) | 3 rows persist |
| `001-c4-2` | The same statement loaded again, with the same or a different file ID | 0 new rows; the result reports how many were skipped |
| `001-c4-3` | Two identical same-day charges in one statement | Both persist (no regression) |
| `001-c4-4` | An existing `v8` database is migrated | Row count, IDs, categories, and overrides are unchanged |
| `001-c4-5` | A processed statement with one missing row is reprocessed | Exactly that row is added; overrides are unchanged |
| `001-c4-6` | Galicia: salary `+2,000,000`, rent `-800,000`, `TRANSFERENCIA A TERCEROS JUAN PEREZ -500,000`; BBVA: `TRANSFERENCIA RECIBIDA JUAN PEREZ +500,000` | Both legs are `transfer`; income `2,000,000`, expenses `800,000`, savings rate `60%` |
| `001-c4-7` | Only one leg is loaded and it matches a stored owner identity | It is tagged `transfer` |
| `001-c4-8` | `COMPRA LOCAL -42,000` in one bank and `REINTEGRO +42,000` in another | They are not paired |
| `001-c4-9` | One outgoing transfer and two equally valid incoming candidates | None is auto-tagged; all three appear in Triage |
| `001-c4-10` | `DEB AUT VISA 1234 -200,000` (bank PDF) and `SU PAGO EN PESOS +200,000` (card PDF), same bank and date, loaded in either order | Both are `transfer`; expenses are `0` |
| `001-c4-11` | Either leg of a valid pair has `manual_override = 1` | That row keeps its manual classification |

---

## Cycle 5 — Triage Shows Spending

- **Cycle status**: `in_progress` (requested by the user; implemented; pending independent verification)
- **Invariants**: `INV-03`, `INV-05`, `INV-08`
- **Owner Roles**: `intake-engineer`, `backend-api-engineer`, `ui-ux-expert`

### Problem
Triage should help find where the money goes, but transfers in and out are mixed with purchases, and there is no category for them.

### Contract
1. **Spending list**: Triage opens on uncategorized expenses and refunds. Its counters include only those.
2. **Transfers & Other list**: movements that read as transfers, income, and investment moves wait in a second list. This includes transfers to other people, which may be real spending such as rent.
3. **No silent totals (`INV-05`)**: hiding a row does not change its classification. While these rows still count as spending or income, Triage shows how much.
4. **`Transfer` category**: it always means `flow_type = 'transfer'` and leaves the budget. Any other flow type is rejected.
5. **`Salary` category**: money received is `income`, even if the description reads as a refund or a transfer. Money paid out stays an `expense`.
6. **Employers are personal data**: the user links an employer to `Salary` with a rule in their own database. Employer names are never committed.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `001-c5-1` | Uncategorized `KIOSCO -100`, `TRANSFERENCIA A TERCEROS -500`, and `TRANSFERENCIA RECIBIDA +700` | Only `KIOSCO` is in the spending list; the others are in the second list |
| `001-c5-2` | A transfer is saved with the `Transfer` category | It leaves Triage, spending, income, and the budget |
| `001-c5-3` | A `Transfer` rule is applied to existing rows | Matching rows are excluded; manual overrides are unchanged |
| `001-c5-4` | `Transfer` is combined with the `expense` flow type | It is rejected with an explanation |
| `001-c5-5` | A `Salary` rule for an employer that pays by transfer | Every payment is income in `Salary`, and none is in Triage |
| `001-c5-6` | A transfer row changes from `Transfer` to `Housing/Rent` | It counts as spending again |

---

## Cycle 6 — Recognize Transfers by Recipient

- **Cycle status**: `in_progress` (requested by the user; implemented; pending independent verification)
- **Invariants**: `INV-03`, `INV-05`, `INV-06`, `INV-08`
- **Owner Roles**: `db-architect`, `intake-engineer`, `ui-ux-expert`

### Problem
BBVA words every outgoing transfer alike, so a text rule cannot tell a transfer to the user's own broker account from a payment to someone else. The recipient's tax ID is printed only in the `Transferencias` annex, which intake skipped.

### Contract
1. **Tax ID from the annex**: BBVA intake stores the other party's tax ID in `transactions.counterparty_id` (schema `v11`). The annex still never creates movements.
2. **No guessing (`INV-05`)**: the ID is attached only when date, account, and signed amount identify the movement. Rejected transfers are ignored.
3. **Rules by tax ID (`INV-08`)**: a `keyword` rule whose pattern is a full tax ID matches movements with that ID. In Triage, **Save + Rule** uses the ID when there is one.
4. **Existing data**: reprocessing a statement adds the ID to stored rows, without duplicates or reclassification (`INV-06`).
5. **Tax IDs are personal data**: they stay in the local database and are never committed.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `001-c6-1` | A BBVA transfer listed in the annex | The movement has the recipient's tax ID; no extra movement is created |
| `001-c6-2` | Two transfers with the same date and amount but different recipients | Neither gets an ID |
| `001-c6-3` | A `Transfer` rule for one tax ID, then next month's statement | The transfer to that ID is excluded; a transfer to another ID stays in Triage |
| `001-c6-4` | A row stored before `v11` | Reprocessing adds its ID; classification, overrides, and row count are unchanged |

---

## Cycle 7 — Duplicate Card Movements

- **Cycle status**: `in_progress` (requested by the user; implemented; pending independent verification)
- **Invariants**: `INV-03`, `INV-05`, `INV-06`, `INV-08`
- **Owner Roles**: `db-architect`, `intake-engineer`, `backend-api-engineer`, `ui-ux-expert`

### Problem
Card PDFs are read by a model. Two files with the same bill can produce slightly different wording, closing dates, or card networks, so the exact key stores the movements twice.

### Contract
1. **Definition**: a duplicate is the same bank, card, date, currency, and amount, stored from different files. Movements inside one file are never compared with each other.
2. **Certain**: a card payment that appears in two files of the same card network, or a movement with similar wording in two copies of one bill. Two files are copies when their closing dates are at most 10 days apart and at least 80% of the smaller one is in the other.
3. **Unclear**: other matches are listed for the user, who removes one or keeps both. Nothing is removed automatically.
4. **Installments**: installments with different numbers are never duplicates, even with equal date and amount.
5. **Automatic**: certain duplicates are removed after every load, in the same transaction. The user can also run it for stored data.
6. **What stays**: the copy with a known card network, then the oldest. It inherits the user's classification, notes, and investment link. If both copies have different manual changes, the pair is unclear.
7. **Reversible**: removed rows are archived and can be restored. Restored or kept pairs are not flagged again.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `001-c7-1` | One bill loaded from two files with different wording, network, or a closing date one day apart | Each movement is stored once and the removals are reported |
| `001-c7-2` | `SU PAGO` with equal date and amount in two consecutive bills of a card | One stays |
| `001-c7-3` | Two equal purchases on one day in one file, loaded from two files | Two stay |
| `001-c7-4` | Installments `03/12` and `04/12` in consecutive bills | Both stay, unflagged |
| `001-c7-5` | Equal date and amount on Visa and Mastercard, or in different banks | Both stay, unflagged |
| `001-c7-6` | One matching purchase in two otherwise different bills | It is listed, not removed |
| `001-c7-7` | The removed copy had a manual category | The kept copy has it |
| `001-c7-8` | A removed movement is restored | It returns and later loads do not remove it |

---

## Cycle 8 — Balanz Account Statement

- **Cycle status**: `in_progress` (requested by the user; implemented; pending independent verification)
- **Invariants**: `INV-01`, `INV-03`, `INV-05`, `INV-06`, `INV-08`, `INV-09`
- **Owner Roles**: `db-architect`, `intake-engineer`, `backend-api-engineer`

### Problem
The user sends salary dollars to Balanz, exchanges them for pesos by buying and selling a bond, and sends the pesos back to the banks. Without the Balanz statement, the pesos received had to be estimated with a typed rate.

### Contract
1. **Local parser**: the monthly statement ("Cuenta Corriente por Concertación") is read without any external service. A bank statement that only mentions Balanz is not a Balanz statement.
2. **Checked**: every printed running balance must add up. If a line is not understood, nothing is stored.
3. **Exchange**: a bond bought with dollars and fully sold for pesos within 5 days. Dollars and pesos are the net amounts, after costs. Other trades are investment moves.
4. **Receipts and payments** (`Recibo de Cobro`, `Comprobante de Pago`) are own transfers, never income or spending. They are paired with the bank movement of equal amount within 3 days, also when a default rule tagged it as an investment.
5. **Interest and dividends** are investment income; their costs are fees. User rules win.
6. **Closing cash** is stored as a balance per currency. Holdings are not read, because the statement has no prices.
7. **Repeated loads**: movements and trades are numbered by Balanz, so statements with overlapping periods add nothing twice.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `001-c8-1` | A bond bought with USD and sold for ARS on one day | One exchange, with net USD and ARS; moves between dollar balances are ignored |
| `001-c8-2` | A wrong amount, balance, column, or an unsupported currency | The load stops with an error |
| `001-c8-3` | The bank and Balanz sides of one transfer, in any load order | Both are transfers; an unrelated credit stays income |
| `001-c8-4` | A second statement with an overlapping period | Nothing is stored twice |

### Known Limit
A bond bought in one statement and sold in the next is stored as investment moves, not as an exchange.
