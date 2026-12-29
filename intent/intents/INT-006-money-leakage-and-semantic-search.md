# INT-006: Proactive Money Leakage Detection & Local Semantic Search (`sqlite-vec`)

- **Status**: `in_progress` (reopened for `c2`; cycle 1 remains `verified`)
- **Phase**: Phase 4 — Proactive Money Leakage & Semantic Search
- **Depends On**: `INT-001`, `INT-002`, `INT-004`
- **Invariants**: `INV-01`, `INV-04`, `INV-05`, `INV-09`, `INV-10`
- **Owner Roles**: `db-architect`, `intake-engineer`, `analytics-specialist`, `backend-api-engineer`, `ui-ux-expert`
- **Verifier**: `qa-verifier`

---

## User Outcome
Automatically uncover hidden or growing money leaks across accounts, cards, and UVA loans — and run free, local semantic search over transaction descriptions and contextual metadata to investigate spending patterns without paid APIs.

---

## Behavioral Contract

### 1. Storage (`db-architect`)
- Create `leakage_acknowledgments(id, signal_type, fingerprint UNIQUE, status, note, updated_at)` so the user can mark alerts as `expected`, `dismissed`, or `resolved`.
- Maintain `transaction_vectors` (`vec0`, `FLOAT[384]`) with upsert/delete helpers synced to `transactions`.

### 2. Local Semantic Search (`intake-engineer`, `analytics-specialist`)
- Embed rich non-numeric transaction context with the local encoder in use (see cycle 2) (`normalized_merchant`, `description`, `category`, `macro_group`, `notes`, excluding amounts and dates).
- Implement **Hybrid Vector + SQL Search** in `data_analysis/`:
  - Encode query locally → KNN search over `transaction_vectors` (`sqlite-vec`) → filter/aggregate via SQL (`month`, `currency`, `account_type`, `category`) → return exact deterministic totals and source statement citations.
- Use local nearest-neighbor vector similarity to suggest categories for `Other/Uncategorized` merchants based on previously labeled transactions (`INV-09`).

### 3. Proactive Money Leakage Signals (`analytics-specialist`)
Compute deterministic leakage signals (each carrying `signal_type`, `fingerprint`, `severity`, `monthly_impact`, `annualized_impact`, `currency`, `evidence`, and `source_files`):
1. **UVA Loan Real-Cost Drag**: Surfaces when UVA indexation + TNA interest outpaces USD MEP or exceeds a configurable share of monthly income (linked to `INT-004`).
2. **Active Recurring Subscriptions**: Detects `normalized_merchant` charges appearing in 2+ recent consecutive months, showing monthly and annualized burn (alongside stopped recurring charges).
3. **Recurring Price Creep**: Flags recurring charges whose latest amount rose materially above their 3-month baseline.
4. **Potential Duplicate Charges**: Flags identical `(normalized_merchant, amount, currency)` charges within a 48-hour window.
5. **Fees, Interest & Argentina FX Tax Leakage**: Isolates bank/card maintenance fees, late/financing interest, `impuesto de sellos`, and **USD-on-ARS tax perceptions** (e.g., `DB.RG 4815`, `IMP.PAIS`, `PERCEP.RG`) where paying the USD balance directly with MEP dollars would avoid surcharge leakage.
6. **Uncategorized Blind Spots**: Rolls up `Other/Uncategorized` spend with nearest-neighbor category suggestions.
7. **Annualized *Gastos Hormiga***: Ranks frequent low-ticket discretionary merchants (`Food Delivery`, coffee/kiosks, `Leisure`) by frequency and annualized cost.

### 4. API & UI (`backend-api-engineer`, `ui-ux-expert`)
- Expose `GET /api/leakage?convert_to=...`, `POST /api/leakage/acknowledge`, and `GET /api/search?q=...&month=...&currency=...`.
- Build a dedicated **Money Leakage** tab with prioritized alert cards, source PDF links, dismiss/expected toggles, and a **Semantic Search** bar in the Transactions & Triage view.

---

## Non-Goals
- No paid external LLM or embedding API calls for semantic search or leakage detection (`INV-09`).

---

## Verification Criteria (`tests/intent_evals/`)
1. Semantic search for `"coffee"` or `"cafe"` matches `"STARBUCKS"` / `"TIENDA DE CAFE"` using local `sqlite-vec` with zero network/Gemini calls (`INV-09`).
2. Two identical charges for the same merchant within 24 hours emit a `duplicate_charge` alert citing the source statement (`INV-05`).
3. A subscription present for 3 consecutive months whose 3rd bill jumps +30% emits both an `active_subscription` summary and a `price_creep` alert.
4. Dismissing a leakage fingerprint persists in `leakage_acknowledgments` and hides it from active alerts.

---

## Cycle 2 — One Encoder at a Time

- **Cycle status**: `in_progress` (requested by the user; implemented; pending independent verification)
- **Depends On**: `INT-001` (Task 3)
- **Invariants**: `INV-04`, `INV-06`, `INV-09`
- **Owner Roles**: `db-architect`, `intake-engineer`, `analytics-specialist`, `backend-api-engineer`, `ui-ux-expert`

### Problem
Search uses MiniLM when it is on the computer and a built-in encoder otherwise. Their vectors cannot be compared, but nothing recorded which one made each vector. After a change of encoder, search found nothing and no action rebuilt the vectors. The documents only described MiniLM.

### Contract
1. **Encoders**: `all-MiniLM-L6-v2` when a copy is on the computer; otherwise `local_semantic_hash`. `FINANCE_EMBEDDING_BACKEND=local_hash` forces the second.
2. **Record**: each stored vector keeps the encoder and a hash of the text it comes from. A change in the built-in word lists counts as another encoder.
3. **Rebuild**: before search, category suggestions, or leakage signals, vectors that are missing or outdated are rebuilt, and those without a movement are deleted, in one transaction. Vectors that are up to date are not touched.
4. **Comparison**: a query is compared only with vectors of its own encoder. If a rebuild cannot run, outdated vectors are never used.
5. **Failure**: if MiniLM fails while encoding, the app stays on the built-in encoder until it restarts.
6. **Network**: loading MiniLM never uses the network. Only `python main.py download-model` downloads it. `python main.py refresh-search` rebuilds vectors on demand.
7. **Similarity**: MiniLM needs a higher minimum similarity, because it scores unrelated short texts higher.
8. The search view shows the encoder in use.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `006-c2-1` | The encoder changes, in either direction | The search still finds the movements that match; how many weaker matches follow depends on the encoder |
| `006-c2-2` | A movement's text changes, or nothing does | Only that vector is rebuilt, or none |
| `006-c2-3` | A database from before this change | Its vectors are rebuilt once |
| `006-c2-4` | Stored vectors of another encoder and no rebuild | They are never compared with the query |
| `006-c2-5` | MiniLM fails while encoding | Search still works and all vectors have one encoder |
| `006-c2-6` | A rebuild fails, or a vector has no movement | Nothing changes, or the vector is deleted |
| `006-c2-7` | The app loads the model, or the user downloads it | Only the download uses the network |
