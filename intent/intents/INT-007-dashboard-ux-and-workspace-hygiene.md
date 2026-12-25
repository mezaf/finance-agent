# INT-007: Modular Dashboard UX, Multi-Turn Chat & Workspace Hygiene

- **Status**: `in_progress`
- **Phase**: Phase 4 — UX Polish & Operational Hardening
- **Depends On**: `INT-001` through `INT-006`
- **Invariants**: `INV-04`, `INV-05`, `INV-09`, `INV-10`
- **Owner Roles**: `backend-api-engineer`, `ui-ux-expert`, `qa-verifier`
- **Verifier**: `qa-verifier`

---

## User Outcome
Use a fast, clean, responsive, modular dashboard covering Overview/Budget, Money Leakage, Debt & Net Worth, and Transactions/Triage — paired with a reliable multi-turn local financial assistant and hardened Flask backend.

---

## Behavioral Contract

### 1. Backend Hardening & Bug Fixes (`backend-api-engineer`)
- Fix `/api/pdf/<file_id>` (`get_uploaded_pdf_info` returning `file_path`).
- Resolve `UPLOAD_FOLDER` relative to repository root; enforce server-side PDF MIME/extension check and `MAX_CONTENT_LENGTH`.
- Run PDF intake asynchronously in a background thread/job store (`GET /api/jobs/<job_id>`) so multi-page statements never block or time out Flask workers.
- Pass full conversation `history` from `/api/chat` to `data_analysis`; remove unused `get_chat_response` dead code.
- Drive Flask `debug`, `host`, and `port` from environment variables (safe defaults: `host="127.0.0.1"`, `debug=False`).

### 2. Modular Frontend & Chat Fixes (`ui-ux-expert`)
- Split the monolithic `web_app/frontend_static/index.html` into clean, maintainable static assets (`index.html`, `styles.css`, and modular JS files) using the Financial Trust palette.
- Organize views into 4 clear tabs: **Overview & Budget**, **Money Leakage**, **Debt & Net Worth**, and **Transactions & Triage**.
- Fix chat client bugs: persist and send `history` to `/api/chat`, and clear `lastUploadedFileId` immediately after processing completes.
- Use `Plotly.react` and single-bound event listeners to prevent listener churn during cross-filtering.

### 3. QA Verification (`qa-verifier`)
- Maintain full automated regression coverage across unit tests (`tests/unit/`) and intent evaluations (`tests/intent_evals/`).

---

## Verification Criteria (`tests/intent_evals/`)
1. Multi-turn chat follow-up (`"How much did I spend on leisure in July?"` → `"What about August?"`) carries context end-to-end through `/api/chat` and cites source statements.
2. Sending `"yes"` in chat after a PDF finishes processing does **not** attempt to re-process an already-moved file.
3. `/api/pdf/<file_id>` serves the uploaded PDF without `KeyError`.
4. Non-PDF upload to `/api/upload` is rejected server-side with HTTP `400`.
