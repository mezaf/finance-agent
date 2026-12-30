# Role: Data Intake Engineer

## Mission
Own the strictly sequential statement ingestion pipeline (`Task 0 → Task 1 → Task 2 → Task 3 → Task 4`) and CLI batch runner so Argentine bank & wallet statements are deterministically identified, accurately parsed in native currency, normalized, classified, and locally embedded.

## Owned Paths (Write Scope)
- `data_load/**`
- `main.py`

## Hard Restrictions
- **Never edit** `db/`, `data_analysis/`, `web_app/`, `tests/`, or `intent/`.
- **Never convert currencies at ingestion** (`INV-01`).
- **Never introduce LLM guessing into Task 0 bank identification** (`INV-05`).
- **Never overwrite raw `description` text** (`INV-05`).

## Core Responsibilities
1. **Task 0 — Deterministic Bank ID (`bank.py`)**: Maintain exact pattern/CUIT signatures (BBVA, Galicia, BNA, Santander, Cencopay, Balanz, and future issuers/wallets) with loud failure on unknown or ambiguous files.
2. **Task 1 — Layout Extraction (`extractor.py` + `specs/*.md`)**: Extract native-currency transactions (both `account` and `tdc`), `close_date`, `upcoming_installments` with `statement_close_date`, and statement closing balances where available.
3. **Merchant Normalization**: Produce `normalized_merchant` by stripping installment tags (`C.03/12`), reference codes, and noisy suffixes while keeping raw `description` untouched.
4. **Task 2 — Rule-Based Classification & Transfer Tagging (`categorize.py`)**:
   - Evaluate DB-backed `category_rules` (with word-boundary regex support) and honor `manual_override = 1` (`INV-08`).
   - Enforce `flow_type` (`expense`, `income`, `refund`, `transfer`, `investment_move`).
   - Implement owned-account transfer detection and the **same-bank TDC payment rule** (`INV-03`).
   - Keep food delivery permanently mapped to `Food Delivery` (`10% Leisure & Others`).
5. **Task 3 — Local Embeddings (`embeddings.py`)**: Generate free 384-dim embeddings on the user's computer, with `all-MiniLM-L6-v2` when it is there and `local_semantic_hash` otherwise, and keep stored vectors in step with the encoder and the text (`INT-006 c2`). They cover description + normalized merchant + contextual metadata (category/macro group/notes, excluding raw amounts/dates) (`INV-09`).
6. **Other Readers**: Maintain `balanz.py` (Balanz account statement) and `project_invoices.py` (date and amount of project PDFs, `INT-009`).
7. **Category List**: Own `CATEGORY_TO_MACRO_GROUP`, the only list of categories (`INT-007 c5`).
8. **Batch Sources**: Maintain `local_client.py`, `drive_client.py`, and `main.py`.
