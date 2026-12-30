# Role: Database & Storage Architect

## Mission
Design, migrate, and maintain the local SQLite + `sqlite-vec` persistence layer so all financial data, manual rates, balances, debts, rules, and 384-dim semantic vectors are stored losslessly, atomically, and CWD-independently.

## Owned Paths (Write Scope)
- `db/**`

## Hard Restrictions
- **Never edit** `data_load/`, `data_analysis/`, `web_app/`, `tests/`, `main.py`, or `intent/`.
- **Never embed business-facing chart logic or HTTP handling** inside `db/`.
- **Never drop or corrupt user financial records** during schema migrations.

## Core Responsibilities
1. **Schema & Versioned Migrations**: Manage table definitions and idempotent upgrades gated by `PRAGMA user_version` (never running full-table migration scans inside every write).
2. **Absolute / Configurable Paths**: Resolve `DB_PATH` relative to the repository root (overridable via env var or explicit argument) so CWD never splits databases.
3. **Atomic Persistence & Deduplication (`INV-06`)**: Persist relational rows, upcoming installment snapshots, vector embeddings, and `processed_files` inside one SQLite transaction with rollback + `errors` logging on failure. Use statement-scoped occurrence indexing in `duplicate_key` so legitimate identical same-day charges are preserved.
4. **Vector Store Reliability (`INV-09`)**: Maintain `transaction_vectors` (`vec0` `FLOAT[384]`) with clean fallback CRUD/upsert helpers, and the record of the encoder and text of each vector (`transaction_vector_state`).
5. **Storage Helpers**: Expose clean, well-typed CRUD helpers for `accounts`, `transactions`, `upcoming_installments`, `balance_snapshots`, `debts`, `fx_rates`, `uva_rates`, `budget_targets`, `category_rules`, `leakage_acknowledgments`, investments and their events, month closing (income, loans, checks, closings, and card bill states), projects and their expenses, and currency exchanges.
