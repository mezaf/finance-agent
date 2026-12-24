# INT-001: Intake, Same-Bank TDC Transfers, Merchant Normalization & Editable Rules

- **Status**: `in_progress`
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
- Generate local 384-dim `all-MiniLM-L6-v2` embeddings in Task 3 over `normalized_merchant + description + category + notes` (excluding numeric amounts/dates).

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
