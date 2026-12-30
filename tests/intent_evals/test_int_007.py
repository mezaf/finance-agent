"""
tests/intent_evals/test_int_007.py — Independent Intent Verification for INT-007.

Verifies INT-007 (Modular Dashboard UX, Multi-Turn Chat & Workspace Hygiene) and
applicable invariants: INV-04, INV-05, INV-09, INV-10, INV-11.
"""

from __future__ import annotations

import importlib
import io
import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from data_load.embeddings import encode_transaction
from db import db
from web_app import chat as web_chat
from web_app import processor as web_processor

from .frontend_helpers import assert_frontend_js_valid

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
MINIMAL_PDF_BYTES = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n"


class _IsolatedWebMixin:
    """Isolates SQLite DB, UPLOAD_FOLDER, and PROCESSED_FOLDER in temp dirs."""

    def _setup_isolated_web(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        tmp_root = Path(self._tmp_dir.name)
        self.db_path = str(tmp_root / "test_int_007.db")
        self.upload_dir = tmp_root / "uploads"
        self.processed_dir = self.upload_dir / "processed"
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self.processed_dir.mkdir(parents=True, exist_ok=True)

        self._orig_db_path = db.DB_PATH
        self._orig_env_db_path = os.environ.get("FINANCE_DB_PATH")
        self._orig_proc_upload = web_processor.UPLOAD_FOLDER
        self._orig_proc_processed = web_processor.PROCESSED_FOLDER

        db.DB_PATH = self.db_path
        os.environ["FINANCE_DB_PATH"] = self.db_path
        web_processor.UPLOAD_FOLDER = self.upload_dir
        web_processor.PROCESSED_FOLDER = self.processed_dir

        with db.fresh_connection(self.db_path) as conn:
            db.init_db(conn)

        self.web_app_module = importlib.import_module("web_app.app")
        self._orig_app_upload = self.web_app_module.UPLOAD_FOLDER
        self._orig_app_processed = self.web_app_module.PROCESSED_FOLDER
        self._orig_app_cfg_upload = self.web_app_module.app.config.get("UPLOAD_FOLDER")

        self.web_app_module.UPLOAD_FOLDER = self.upload_dir
        self.web_app_module.PROCESSED_FOLDER = self.processed_dir
        self.web_app_module.app.config["UPLOAD_FOLDER"] = str(self.upload_dir)
        self.web_app_module.app.config["TESTING"] = True
        self.client = self.web_app_module.app.test_client()

    def _teardown_isolated_web(self) -> None:
        db.DB_PATH = self._orig_db_path
        if self._orig_env_db_path is None:
            os.environ.pop("FINANCE_DB_PATH", None)
        else:
            os.environ["FINANCE_DB_PATH"] = self._orig_env_db_path
        web_processor.UPLOAD_FOLDER = self._orig_proc_upload
        web_processor.PROCESSED_FOLDER = self._orig_proc_processed
        self.web_app_module.UPLOAD_FOLDER = self._orig_app_upload
        self.web_app_module.PROCESSED_FOLDER = self._orig_app_processed
        self.web_app_module.app.config["UPLOAD_FOLDER"] = self._orig_app_cfg_upload
        self._tmp_dir.cleanup()

    def _upload_pdf(self, filename: str = "statement.pdf", data: bytes = MINIMAL_PDF_BYTES):
        return self.client.post(
            "/api/upload",
            data={"file": (io.BytesIO(data), filename, "application/pdf")},
            content_type="multipart/form-data",
        )


class TestMultiTurnChatFollowUp(unittest.TestCase, _IsolatedWebMixin):
    """INT-007 Criterion 1: Multi-turn chat preserves context end-to-end and cites source PDFs."""

    def setUp(self):
        self._setup_isolated_web()
        for fname, fid, date_str, close_str, desc, amt in (
            (
                "bbva_2026_07.pdf",
                "jul_1",
                "2026-07-10",
                "2026-07-25",
                "CINEMARK PALERMO",
                -15000.0,
            ),
            (
                "bbva_2026_08.pdf",
                "aug_1",
                "2026-08-12",
                "2026-08-25",
                "TEATRO COLON",
                -22000.0,
            ),
        ):
            txn = {
                "account_type": "tdc",
                "card_network": "visa",
                "close_date": close_str,
                "date": date_str,
                "description": desc,
                "normalized_merchant": desc,
                "amount": amt,
                "currency": "ARS",
                "category": "Leisure",
                "macro_group": "10% Leisure & Others",
                "flow_type": "expense",
                "excluded_from_budget": False,
            }
            txn["embedding"] = encode_transaction(txn)
            db.write_intake_payload(
                file_name=fname,
                bank="bbva",
                transactions=[txn],
                file_id=fid,
                db_path=self.db_path,
            )

    def tearDown(self):
        self._teardown_isolated_web()

    def test_multi_turn_leisure_july_then_august_without_gemini_key(self):
        saved_key = os.environ.pop("GEMINI_API_KEY", None)
        try:
            r1 = self.client.post(
                "/api/chat",
                json={"message": "How much did I spend on leisure in July?", "history": []},
            )
            self.assertEqual(r1.status_code, 200)
            b1 = r1.get_json()
            self.assertIn("15,000", b1["reply"])
            self.assertIn("bbva_2026_07.pdf", b1["sources"])
            self.assertIn("bbva_2026_07.pdf", b1["reply"])

            r2 = self.client.post(
                "/api/chat",
                json={
                    "message": "What about August?",
                    "history": [
                        {"role": "user", "text": "How much did I spend on leisure in July?"},
                        {"role": "assistant", "text": b1["reply"]},
                    ],
                },
            )
            self.assertEqual(r2.status_code, 200)
            b2 = r2.get_json()
            self.assertIs(b2.get("conversation_context_used"), True)
            self.assertIn("22,000", b2["reply"])
            self.assertIn("bbva_2026_08.pdf", b2["sources"])
            self.assertIn("bbva_2026_08.pdf", b2["reply"])

            # Non-list history rejected with HTTP 400
            r_bad = self.client.post(
                "/api/chat",
                json={"message": "How much did I spend?", "history": "not-a-list"},
            )
            self.assertEqual(r_bad.status_code, 400)
        finally:
            if saved_key is not None:
                os.environ["GEMINI_API_KEY"] = saved_key


class TestPdfServingUploadValidationAndStaleFileId(unittest.TestCase, _IsolatedWebMixin):
    """INT-007 Criteria 2, 3, 4: stale fileId guard, /api/pdf/<id>, PDF magic validation, async jobs."""

    def setUp(self):
        self._setup_isolated_web()

    def tearDown(self):
        self._teardown_isolated_web()

    def test_upload_validation_rejects_non_pdf_and_fake_pdf_with_400(self):
        cases = [
            ("notes.txt", b"hello world", "text/plain"),
            ("image.png", b"\x89PNG\r\n\x1a\nfake", "image/png"),
            ("fake.pdf", b"not a real pdf document", "application/pdf"),
        ]
        for fname, payload, mime in cases:
            res = self.client.post(
                "/api/upload",
                data={"file": (io.BytesIO(payload), fname, mime)},
                content_type="multipart/form-data",
            )
            self.assertEqual(res.status_code, 400, f"Expected 400 for {fname} ({mime})")

        leftover = [p for p in self.upload_dir.iterdir() if p.is_file()]
        self.assertEqual(leftover, [], f"Rejected uploads left files behind: {leftover}")

    def test_serve_pdf_before_and_after_processing_and_traversal_blocked(self):
        r_up = self._upload_pdf("bbva_sample.pdf", MINIMAL_PDF_BYTES)
        self.assertEqual(r_up.status_code, 200)
        file_id = r_up.get_json()["fileId"]

        info_pending = web_processor.get_uploaded_pdf_info(file_id)
        self.assertEqual(info_pending["file_name"], "bbva_sample.pdf")
        self.assertEqual(info_pending["status"], "pending")
        self.assertTrue(Path(info_pending["file_path"]).is_file())

        r_pdf = self.client.get(f"/api/pdf/{file_id}")
        self.assertEqual(r_pdf.status_code, 200)
        self.assertEqual(r_pdf.data, MINIMAL_PDF_BYTES)

        # Process PDF with mocked run_intake -> moves to PROCESSED_FOLDER
        with mock.patch.object(
            web_processor,
            "run_intake",
            return_value={"transactions_written": 3, "bank": "bbva"},
        ):
            r_proc = self.client.post(f"/api/process_upload/{file_id}")
            self.assertEqual(r_proc.status_code, 200)
            self.assertTrue(r_proc.get_json()["success"])

        info_done = web_processor.get_uploaded_pdf_info(file_id)
        self.assertEqual(info_done["status"], "processed")

        # /api/pdf/<file_id> still serves processed PDF without KeyError
        r_pdf_after = self.client.get(f"/api/pdf/{file_id}")
        self.assertEqual(r_pdf_after.status_code, 200)
        self.assertEqual(r_pdf_after.data, MINIMAL_PDF_BYTES)

        # Missing & path-traversal file IDs rejected
        self.assertEqual(self.client.get("/api/pdf/00000000-0000-0000-0000-000000000000").status_code, 404)
        for bad_id in ("..%2Fsecret", "..%5Csecret", "bad..id"):
            status = self.client.get(f"/api/pdf/{bad_id}").status_code
            self.assertIn(status, (400, 404), f"Expected 400/404 for traversal ID {bad_id}, got {status}")

    def test_chat_yes_after_processing_does_not_reprocess_and_endpoint_returns_409(self):
        r_up = self._upload_pdf("done_stmt.pdf", MINIMAL_PDF_BYTES)
        self.assertEqual(r_up.status_code, 200)
        file_id = r_up.get_json()["fileId"]

        with mock.patch.object(
            web_processor,
            "run_intake",
            return_value={"transactions_written": 2, "bank": "bbva"},
        ) as mock_intake:
            r_proc = self.client.post(f"/api/process_upload/{file_id}")
            self.assertEqual(r_proc.status_code, 200)
            self.assertEqual(mock_intake.call_count, 1)

            # Stale fileId sent with "yes" in chat -> MUST NOT re-process
            r_chat = self.client.post(
                "/api/chat",
                json={"message": "yes", "fileId": file_id, "history": []},
            )
            self.assertEqual(r_chat.status_code, 200)
            chat_body = r_chat.get_json()
            self.assertIs(chat_body.get("clearFileId"), True)
            self.assertIsNone(chat_body.get("fileId"))
            self.assertNotIn("not found", str(chat_body.get("reply", "")).lower())
            self.assertEqual(mock_intake.call_count, 1)

            # Calling sync or async process_upload on already-processed fileId -> 409
            r_sync_dup = self.client.post(f"/api/process_upload/{file_id}")
            self.assertEqual(r_sync_dup.status_code, 409)
            self.assertIs(r_sync_dup.get_json().get("already_processed"), True)

            r_async_dup = self.client.post(f"/api/process_upload/{file_id}?async=true")
            self.assertEqual(r_async_dup.status_code, 409)
            self.assertIs(r_async_dup.get_json().get("already_processed"), True)
            self.assertEqual(mock_intake.call_count, 1)

    def test_async_intake_job_store_lifecycle(self):
        r_up = self._upload_pdf("async_stmt.pdf", MINIMAL_PDF_BYTES)
        self.assertEqual(r_up.status_code, 200)
        file_id = r_up.get_json()["fileId"]

        with mock.patch.object(
            web_processor,
            "run_intake",
            return_value={"transactions_written": 5, "bank": "galicia"},
        ):
            r_start = self.client.post(f"/api/process_upload/{file_id}?async=true")
            self.assertEqual(r_start.status_code, 202)
            start_body = r_start.get_json()
            job_id = start_body["job_id"]
            self.assertEqual(start_body["file_name"], "async_stmt.pdf")

            final_job = None
            deadline = time.time() + 5.0
            while time.time() < deadline:
                r_poll = self.client.get(f"/api/jobs/{job_id}")
                self.assertEqual(r_poll.status_code, 200)
                final_job = r_poll.get_json()
                if final_job["status"] in ("completed", "failed"):
                    break
                time.sleep(0.05)

        self.assertIsNotNone(final_job)
        self.assertEqual(final_job["status"], "completed")
        self.assertEqual(final_job["transactions_written"], 5)
        self.assertEqual(final_job["file_name"], "async_stmt.pdf")

        # Listed by GET /api/jobs
        r_list = self.client.get("/api/jobs")
        self.assertEqual(r_list.status_code, 200)
        job_ids = [j["job_id"] for j in r_list.get_json()["jobs"]]
        self.assertIn(job_id, job_ids)

        # Unknown job_id -> 404
        self.assertEqual(self.client.get("/api/jobs/nonexistent-job-id").status_code, 404)


class TestDeadCodeRemovalAndHardening(unittest.TestCase):
    """Verify web_app/chat.py cleanup, intent matching precision, and Flask safe defaults."""

    def test_chat_module_dead_code_removed_and_intent_matching_precise(self):
        self.assertFalse(hasattr(web_chat, "get_chat_response"))
        self.assertFalse(hasattr(web_chat, "get_client"))

        for pos in ("yes", "Yes!", "process it", "process it now", "go ahead", "load it"):
            self.assertTrue(
                web_chat.simple_intent_matches(pos),
                f"Expected simple_intent_matches({pos!r}) to be True",
            )
        for neg in (
            "When did I start paying Spotify?",
            "Can you explain the process of UVA indexation?",
            "yes or no, how much did I spend?",
            "",
        ):
            self.assertFalse(
                web_chat.simple_intent_matches(neg),
                f"Expected simple_intent_matches({neg!r}) to be False",
            )

    def test_flask_safe_defaults_and_max_content_length(self):
        saved_debug = os.environ.pop("FLASK_DEBUG", None)
        saved_db_path = db.DB_PATH
        saved_env_db = os.environ.get("FINANCE_DB_PATH")
        try:
            with tempfile.TemporaryDirectory() as tmp_dir:
                tmp_db = str(Path(tmp_dir) / "reload_check.db")
                db.DB_PATH = tmp_db
                os.environ["FINANCE_DB_PATH"] = tmp_db
                app_mod = importlib.reload(importlib.import_module("web_app.app"))
                self.assertIs(app_mod.app.debug, False)
                self.assertGreater(app_mod.app.config.get("MAX_CONTENT_LENGTH", 0), 0)
        finally:
            db.DB_PATH = saved_db_path
            if saved_env_db is None:
                os.environ.pop("FINANCE_DB_PATH", None)
            else:
                os.environ["FINANCE_DB_PATH"] = saved_env_db
            if saved_debug is not None:
                os.environ["FLASK_DEBUG"] = saved_debug

        app_src = (REPO_ROOT / "web_app" / "app.py").read_text(encoding="utf-8")
        self.assertIn('os.environ.get("FLASK_HOST", "127.0.0.1")', app_src)
        self.assertIn('os.environ.get("FLASK_DEBUG", "")', app_src)
        self.assertIn("app.run(debug=debug, host=host, port=port)", app_src)


class TestModularFrontendAssetsAndPlotlyReact(unittest.TestCase, _IsolatedWebMixin):
    """Static asset serving, node --check, Plotly.react, chat history client, tabs, DOM IDs & handlers."""

    def setUp(self):
        self._setup_isolated_web()

    def tearDown(self):
        self._teardown_isolated_web()

    def test_every_view_makes_room_for_the_open_assistant_panel(self):
        html = (REPO_ROOT / "web_app/frontend_static/index.html").read_text(encoding="utf-8")
        css = (REPO_ROOT / "web_app/frontend_static/styles.css").read_text(encoding="utf-8")
        views = re.findall(r'id="(\w+View)"', html)
        self.assertEqual(len(views), 7)
        for view in views:
            self.assertIn(f'<main id="{view}"', html)
        self.assertIn(
            ".app-container.panel-expanded > main {\n  margin-right: var(--panel-width);", css
        )

    def test_modular_assets_served_valid_js_plotly_react_and_dom_integrity(self):
        bundle, js_checked = assert_frontend_js_valid(self, REPO_ROOT)
        html = bundle["html"]
        all_js = bundle["all_js"]

        # All 8 modular JS files present and validated with node --check
        js_names = sorted(p.name for p in bundle["js_files"].keys())
        self.assertEqual(
            js_names,
            [
                "app.js",
                "assistant.js",
                "charts.js",
                "debt_networth.js",
                "home.js",
                "investments.js",
                "leakage.js",
                "state.js",
                "triage.js",
            ],
        )
        self.assertGreaterEqual(js_checked, 8)

        # Served via Flask test_client with HTTP 200
        for route in ("/", "/styles.css", *(f"/js/{name}" for name in js_names)):
            res = self.client.get(route)
            self.assertEqual(res.status_code, 200, f"Static route '{route}' failed to serve")
            res.close()

        # Zero Plotly.newPlot; Plotly.react used across all 5 charts + single-bound click guards
        combined_html_js = html + "\n" + all_js
        self.assertEqual(combined_html_js.count("Plotly.newPlot"), 0)
        self.assertEqual(combined_html_js.count("Plotly.react"), 5)
        for chart_id in (
            "monthlyExpensesChart",
            "macroGroupsChart",
            "categorySunburstChart",
            "installmentsChart",
            "netWorthTimelineChart",
        ):
            self.assertIn(f"Plotly.react('{chart_id}'", all_js)
        self.assertGreaterEqual(all_js.count("plotlyClickBound"), 4)

        # assistant.js persists/sends history, clears lastUploadedFileId, polls /api/jobs/
        assistant_js = (bundle["static_dir"] / "js" / "assistant.js").read_text(encoding="utf-8")
        self.assertIn("history: priorHistory", assistant_js)
        self.assertIn("/api/chat", assistant_js)
        self.assertIn("lastUploadedFileId = null", assistant_js)
        self.assertIn("/api/jobs/", assistant_js)
        self.assertIn("sessionStorage", assistant_js)

        # Primary navigation tabs present
        for tab_label in (
            "Overview\n",
            "Budget\n",
            "Money Leakage",
            "Debt &amp; Net Worth",
            "Transactions &amp; Triage",
        ):
            self.assertIn(tab_label, html, f"Expected primary tab '{tab_label}' in index.html")

        # INV-11: Plotly CDN URLs pin exact 2.35.2
        plotly_urls = re.findall(r"https://[^\s'\"]+plotly[^\s'\"]*", html, re.I)
        self.assertGreaterEqual(len(plotly_urls), 3)
        for url in plotly_urls:
            self.assertIn("2.35.2", url, f"Expected Plotly CDN pin 2.35.2 in '{url}'")

        # Static getElementById references resolve to HTML DOM IDs or dynamically assigned JS IDs
        html_ids = set(re.findall(r'\bid\s*=\s*"([^"]+)"', html))
        html_ids |= set(re.findall(r"\bid\s*=\s*'([^']+)'", html))
        html_ids |= set(re.findall(r"""\.id\s*=\s*['"]([^'"]+)['"]""", all_js))
        id_refs = set(re.findall(r"""getElementById\(\s*['"]([^'"]+)['"]\s*\)""", all_js))
        missing_ids = sorted(ref for ref in id_refs if ref not in html_ids)
        self.assertEqual(missing_ids, [], f"Missing DOM IDs: {missing_ids}")

        # Inline event handlers reference defined JS functions
        handlers = re.findall(
            r'\bon(?:click|change|input|submit|keydown|keyup)\s*=\s*"([^"]+)"', html
        )
        defined_fns = set(re.findall(r"\b(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(", all_js))
        builtins = {
            "if",
            "event",
            "encodeURIComponent",
            "parseInt",
            "parseFloat",
            "Number",
            "String",
            "Boolean",
        }
        missing_fns = set()
        for handler in handlers:
            for match in re.finditer(r"(?<![.\w$])([A-Za-z_$][\w$]*)\s*\(", handler):
                fn = match.group(1)
                if fn not in builtins and fn not in defined_fns:
                    missing_fns.add(fn)
        self.assertEqual(sorted(missing_fns), [], f"Missing inline handler functions: {sorted(missing_fns)}")


if __name__ == "__main__":
    unittest.main()
