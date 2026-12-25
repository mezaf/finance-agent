# INT-002: Multi-Currency Native Storage, Manual FX Toggle & Accounting Accuracy

- **Status**: `in_progress`
- **Phase**: Phase 1 — Trustworthy Foundation
- **Invariants**: `INV-01`, `INV-02`, `INV-04`, `INV-07`, `INV-09`, `INV-10`
- **Owner Roles**: `db-architect`, `analytics-specialist`, `backend-api-engineer`, `ui-ux-expert`
- **Verifier**: `qa-verifier`

---

## User Outcome
See both `ARS` and `USD` figures side-by-side without distortion, flip a single UI toggle to convert everything on the fly using the last available manual FX rate, and trust that refunds offset spending and projected installments never double-count.

---

## Behavioral Contract

### 1. Storage (`db-architect`)
- Create `fx_rates(as_of_date PK, ars_per_usd_mep, ars_per_usd_official, note)` and `uva_rates(as_of_date PK, ars_per_uva, note)` tables.
- Add `statement_close_date`, `account_id`, and `currency` columns to `upcoming_installments`.

### 2. Read-Only Analytics (`analytics-specialist`)
- Every Tier 1 aggregation (`get_monthly_expenses`, `get_macro_groups`, `get_category_sunburst`, `get_installments`) returns **both `ARS` and `USD` series/breakdowns natively** (never summing raw ARS + USD together).
- Accept optional `convert_to` (`"USD"` | `"ARS"` | `None`) parameter:
  - When set, convert on the fly using the **last available manual FX rate** (`fx_rates ORDER BY as_of_date DESC LIMIT 1`).
  - Always include `fx_applied: { rate, as_of_date, target_currency }` (or a clear `fx_missing: true` flag if no rate has been entered yet).
- **Refund netting (`INV-02`)**: Compute net spend as `MAX(0, -SUM(amount))` across `flow_type IN ('expense', 'refund')` instead of `SUM(ABS(amount))`.
- **Latest-snapshot `upcoming_installments` (`INV-07`)**: Group by `(bank, account_id)` and include only rows from the latest `statement_close_date` per card.

### 3. API & UI Toggle (`backend-api-engineer`, `ui-ux-expert`)
- Expose `GET/POST/DELETE /api/fx_rates` and `GET/POST/DELETE /api/uva_rates`.
- Extend `GET /api/charts` to support `?convert_to=USD|ARS` and return dual-currency payloads plus `fx_applied`.
- Add a persistent **Currency Toggle** (`Native ARS + USD` / `Unified USD` / `Unified ARS`) in the dashboard header displaying the active manual FX rate & date, plus a lightweight rate-entry modal/drawer.

---

## Non-Goals
- No ingestion-time currency conversion.
- No paid FX API integrations.

---

## Verification Criteria (`tests/intent_evals/`)
1. Given `-100,000 ARS` and `-100 USD` in the same month: native mode returns `ARS: 100000.0, USD: 100.0` (never `100100.0`); `convert_to=USD` at rate `1000` returns `200.0 USD` with `fx_applied.rate == 1000` (`INV-01`).
2. Given `-50,000 ARS` expense and `+10,000 ARS` refund in Supermarket: net Supermarket spend equals `40,000 ARS`, not `60,000 ARS` (`INV-02`).
3. Loading Jan and Feb statements for the same BBVA Visa card where both forecast `2026-03` installments returns **only** Feb's snapshot for `2026-03` (`INV-07`).
4. When `fx_rates` is empty and `convert_to=USD` is requested, the API degrades gracefully with `fx_missing: true` and native totals intact.
