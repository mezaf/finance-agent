# System Invariants (`INV-01` – `INV-11`)

These invariants are non-negotiable financial and architectural laws. Every intent implementation must uphold all applicable invariants, and [`qa-verifier`](roles/qa-verifier.md) must encode automated checks for each in `tests/intent_evals/`.

---

### `INV-01` — Native Storage & Explicit UI FX Conversion
- Transactions, balances, and upcoming installments must **always** be stored in their native currency (`ARS` or `USD`; `UVA` for UVA loan principal). Never convert currency at ingestion.
- Never sum `ARS` and `USD` values into a single scalar without applying an explicit rate from `fx_rates`.
- When the UI FX conversion toggle is enabled, convert on the fly using the **last available manual FX rate** and clearly display the rate and date applied.
- **Exception (`INT-003 c6`)**: the monthly Overview converts the dollar purchases of each month at that month's own rate, so past months do not change when a new rate is added. It shows the rate and date used. The rate is the average of the month's exchanges at Balanz, else the last MEP rate entered.
- **Exception (`INT-005 c3`)**: Net Worth values a mortgage in the currency of the house it is linked to, also without the toggle, and shows the MEP rate and date used.

### `INV-02` — Refunds Offset Spend
- Positive credit card or bank refunds/rebates (`flow_type = 'refund'`) must reduce net spend rather than inflate spend totals via `ABS(amount)`.

### `INV-03` — Internal Transfers & Same-Bank TDC Payments Are Neutral
- Transfers between owned accounts and credit card payments (`flow_type = 'transfer'`, `excluded_from_budget = 1`) must **never** be counted as income or expense.
- By domain rule, a credit card is assumed to be paid from the checking/savings account at the **same bank**; both the bank-side debit and card-side `"su pago"` credit must be tagged as transfers.
- The monthly Overview (`INT-003 c6`) adds up card statements and never counts the payments of those cards.

### `INV-04` — Deterministic Financial Math Only
- All sums, percentages, budget comparisons, debt totals, UVA indexation calculations, leakage metrics, and Net Worth figures must be computed strictly by deterministic SQL/Python.
- LLMs may extract structured JSON from PDFs or summarize pre-computed data, but must **never** perform arithmetic or fabricate numbers.

### `INV-05` — Zero-Guessing Intake & Full Auditability
- Bank identification (`Task 0`) remains 100% deterministic and fails loud (`ValueError`) on unidentified or ambiguous PDFs.
- Raw `description` text from statements is never overwritten.
- Every analytical row, leakage alert, and chat response must trace back to its source statement filename(s) or manual entry/snapshot.

### `INV-06` — Idempotent, Lossless Persistence
- Re-ingesting the same statement file must never create duplicate transactions or upcoming installments.
- Identical movements in **different accounts** must all be preserved. Rows skipped as duplicates must be reported, never dropped silently.
- Two legitimate identical purchases on the same date for the same amount within the same statement must **both** be preserved (statement-scoped occurrence index in `duplicate_key`).
- Copies of one card movement read from different files are removed only when certain (`INT-001 c7`). Every removal is archived, reported, and reversible.
- Relational and vector writes for a statement commit atomically in a single SQLite transaction.

### `INV-07` — Latest-Snapshot Semantics for Forecasts & Balances
- `upcoming_installments` queries must aggregate only the **latest statement snapshot per card**, never summing overlapping future-month projections from consecutive monthly statements.
- Net Worth queries must use the **latest `balance_snapshots` entry per account** on or before the requested date.

### `INV-08` — Editable Rules Over Hardcoded Lists
- Categorization and transfer-detection rules live in persisted data (`category_rules`), not hardcoded Python lists.
- Manual user overrides (`manual_override = 1`) must always take precedence over automated keyword or rule re-evaluation.

### `INV-09` — Free-First, Local-First Execution
- Keep the entire application as free as possible: local SQLite, local `sqlite-vec` + local embeddings (`all-MiniLM-L6-v2`, or the built-in `local_semantic_hash` without it), manual `fx_rates` & `uva_rates`, and deterministic local analytics/search/chat.
- The search model is downloaded only when the user asks for it. Vectors of different encoders are never compared.
- **One exception, by choice**: reading some PDFs (credit card statements, BNA, Santander, Cencopay, and account layouts that the local readers do not recognize) sends the whole file to Google Gemini, and only when the user sets `GEMINI_API_KEY`. Everything else runs on this computer.
- Zero paid API calls are required for browsing dashboards, running semantic search, detecting money leakage, or chatting over financial data.

### `INV-10` — Strict Segregation of Duties
- `project-manager` owns `INTENT.md`, `AGENTS.md`, `intent/**`, and user communication, and **never** writes application code or tests.
- Each module specialist edits **only** files inside its declared ownership boundary in [`AGENTS.md`](../AGENTS.md).
- Only `qa-verifier` may certify an intent as `verified` via independent tests and intent evals.

### `INV-11` — Pinned Dependencies & Reproducible Builds
- Every Python dependency in `requirements.txt` must be pinned to an exact version (`package==X.Y.Z`) to prevent silent breaking upgrades and supply-chain drift.
- Secondary requirement files (such as `web_app/requirements.txt`) must reference the single canonical root file (`-r ../requirements.txt`) or use matching exact `==` pins — never unpinned names or open `>=` ranges.
- Frontend CDN scripts (e.g., Plotly.js) must specify an exact pinned version URL.

