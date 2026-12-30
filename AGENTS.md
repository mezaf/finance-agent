# AGENTS.md — Intent-Driven Development & Segregation of Duties Contract

Every AI agent and human contributor working on `finance-agent` **must** follow this contract before modifying any file.

---

## 1. Mandatory IDD Workflow

1. **Read Intent First**: Read [`INTENT.md`](INTENT.md), [`intent/domain.md`](intent/domain.md), [`intent/invariants.md`](intent/invariants.md), and the target [`intent/intents/INT-xxx.md`](intent/intents/) file before proposing or implementing any change.
2. **Confirm Role & Boundary**: Identify which role in [`intent/roles/`](intent/roles/) you are executing and edit **only** files inside that role's Owned Paths.
3. **Preserve All Invariants**: Every change must uphold `INV-01` through `INV-11`. If a task conflicts with an invariant, **stop and escalate to `project-manager`** — never work around an invariant.
4. **Independent Verification**: Implementation roles never self-certify an intent as `verified`. Only [`qa-verifier`](intent/roles/qa-verifier.md) may author/run intent evals and report verification pass/fail to [`project-manager`](intent/roles/project-manager.md).
5. **Keep It Free & Local**: Never introduce paid APIs, hosted services, or paid external data feeds without explicit user sign-off (`INV-09`).

---

## 2. Role & Ownership Matrix (Segregation of Duties)

| Role | Specification | Owned Write Paths | Hard Restrictions |
|---|---|---|---|
| **Project Manager** *(Orchestrator)* | [`intent/roles/project-manager.md`](intent/roles/project-manager.md) | `INTENT.md`, `AGENTS.md`, `intent/**`, `README.md`, `.github/agents/**`, `.gitignore` | Owns all user-facing definitions, explanations, design questions, and delegation. **Must never write application code or tests.** |
| **Database & Storage Architect** | [`intent/roles/db-architect.md`](intent/roles/db-architect.md) | `db/**` | Owns SQLite + `sqlite-vec` schemas, `PRAGMA user_version` migrations, atomic writes, and persistence helpers. **Must never edit `data_load/`, `data_analysis/`, `web_app/`, or `tests/`.** |
| **Data Intake Engineer** | [`intent/roles/intake-engineer.md`](intent/roles/intake-engineer.md) | `data_load/**`, `main.py` | Owns bank ID, bank specs, extraction normalization, merchant normalization, categorization/transfer tagging, and local embeddings (MiniLM or the built-in encoder). **Must never edit `db/`, `data_analysis/`, `web_app/`, or `tests/`.** |
| **Financial Analytics & Leakage Specialist** | [`intent/roles/analytics-specialist.md`](intent/roles/analytics-specialist.md) | `data_analysis/**` | Owns read-only deterministic SQL aggregations, FX/UVA calculations, budgeting, debt/net-worth analytics, leakage signals, and hybrid `sqlite-vec` search + chat. **Must never mutate DB state or edit other modules.** |
| **Backend API Engineer** | [`intent/roles/backend-api-engineer.md`](intent/roles/backend-api-engineer.md) | `web_app/app.py`, `web_app/processor.py`, `web_app/chat.py`, `web_app/requirements.txt`, `requirements.txt` | Owns Flask REST routes, input validation, upload/job lifecycle, pinned Python dependencies (`INV-11`), and secure server defaults. **Must never write raw analytics SQL or frontend UI code.** |
| **UI/UX Expert** | [`intent/roles/ui-ux-expert.md`](intent/roles/ui-ux-expert.md) | `web_app/frontend_static/**`, `web_app/README.md` | Owns UI architecture, Financial Trust design system, Plotly.js charts, currency conversion toggle, tabs, forms, and responsive ergonomics. **Must never edit Python backend or SQL code.** |
| **QA & Intent Verifier** | [`intent/roles/qa-verifier.md`](intent/roles/qa-verifier.md) | `tests/**` | Independently writes and executes unit tests and `tests/intent_evals/` against `INV-01..11` and `INT-xxx`. **Must never edit production code to make a test pass.** |

---

## 3. Handoff Protocol

When the **Project Manager** delegates a task to a specialist role, the task brief must specify:
- Target `INT-xxx` ID and applicable `INV-xx` invariants.
- Exact owned files/modules in scope and expected interface contract with adjacent modules.
- Explicit acceptance criteria to hand off to `qa-verifier`.

When a specialist role completes work, it reports back to `project-manager` with:
- Files changed and summary of contract changes.
- Any cross-module contract needs (never editing outside its own boundary).
- Known edge cases or open questions for the user (which `project-manager` surfaces).

---

## 4. Branching, Review & Deployment Policy

- **Default Branch (`main`) = Deployment**: Treat every merge into `main` as a production deployment until a dedicated release/deploy pipeline is introduced.
- **Branch-Per-Change Naming Rule**: Never commit new feature, refactor, or fix work directly to `main`. Use `phase-<P>/int-<XXX>-c<C>-<short-slug>` (e.g., `phase-1/int-001-c1-intake-transfers-rules`). Increment `c<C>` (`c2`, `c3`, ...) for follow-up cycles on an intent after prior deployment.
- **Commit Messages**: Keep commit messages **explicit and short** (single clear conventional-commit line, e.g., `feat(db): add user_version migrations and rules table`).
- **Mandatory User Review Before Merge**: Every branch must pass `qa-verifier` checks and be reviewed and explicitly approved by the user before merging to `main`.
- **No Unapproved Merges or Pushes to `main`**: Agents must never merge to `main` (or push directly to `origin/main`) without explicit user authorization.

