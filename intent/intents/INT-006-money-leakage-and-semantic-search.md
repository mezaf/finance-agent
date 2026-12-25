# INT-006: Proactive Money Leakage Detection & Local Semantic Search (`sqlite-vec`)

- **Status**: `in_progress`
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
- Embed rich non-numeric transaction context locally with `all-MiniLM-L6-v2` (`normalized_merchant`, `description`, `category`, `macro_group`, `notes`, excluding amounts and dates).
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
