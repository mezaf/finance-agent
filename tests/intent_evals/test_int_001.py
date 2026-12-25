"""
tests/intent_evals/test_int_001.py — Independent Intent Verification for INT-001.

Verifies INT-001 (Intake, Same-Bank TDC Transfers, Merchant Normalization & Editable Rules)
and applicable invariants: INV-03, INV-05, INV-06, INV-08, INV-09, INV-10.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import sqlite3
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from data_load.categorize import (
    categorize_single_transaction,
    categorize_transactions,
    normalize_merchant,
)
from data_load.embeddings import build_embedding_text
from data_load.orchestrator import IntakeOrchestrator
from db import db

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _read_vector(conn: sqlite3.Connection, txn_id: int) -> list[float] | None:
    """Read and decode a 384-dim vector from transaction_vectors (vec0 or JSON fallback)."""
    row = conn.execute(
        "SELECT embedding FROM transaction_vectors WHERE id = ?", (txn_id,)
    ).fetchone()
    if row is None:
        return None
    raw = row["embedding"]
    if isinstance(raw, (bytes, bytearray, memoryview)):
        raw_bytes = bytes(raw)
        count = len(raw_bytes) // 4
        return list(struct.unpack(f"<{count}f", raw_bytes))
    if isinstance(raw, str):
        return [float(x) for x in json.loads(raw)]
    return None


def _deterministic_text_vector(txn: dict) -> list[float]:
    """Deterministic 384-dim vector derived from build_embedding_text(txn)."""
    text = build_embedding_text(txn)
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    base = [((digest[i % len(digest)] / 255.0) * 2.0 - 1.0) for i in range(384)]
    return base


class _IsolatedFlaskMixin:
    """Provides an isolated temp SQLite DB and Flask test_client without touching repo finance.db."""

    def _setup_isolated_flask(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp_dir.name) / "test_int_001.db")
        self._orig_db_path = db.DB_PATH
        self._orig_env_db_path = os.environ.get("FINANCE_DB_PATH")

        db.DB_PATH = self.db_path
        os.environ["FINANCE_DB_PATH"] = self.db_path

        with db.fresh_connection(self.db_path) as conn:
            db.init_db(conn)

        self.web_app_module = importlib.import_module("web_app.app")
        self.web_app_module.app.config["TESTING"] = True
        self.client = self.web_app_module.app.test_client()

    def _teardown_isolated_flask(self) -> None:
        db.DB_PATH = self._orig_db_path
        if self._orig_env_db_path is None:
            os.environ.pop("FINANCE_DB_PATH", None)
        else:
            os.environ["FINANCE_DB_PATH"] = self._orig_env_db_path
        self._tmp_dir.cleanup()


class TestINV06LosslessDeduplicationAndIdempotency(unittest.TestCase):
    """INV-06: Lossless same-day duplicate preservation, idempotency, and atomic rollback."""

    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp_dir.name) / "inv06.db")
        with db.fresh_connection(self.db_path) as conn:
            db.init_db(conn)

    def tearDown(self):
        self._tmp_dir.cleanup()

    def _two_uber_charges(self) -> list[dict]:
        charge = {
            "account_type": "tdc",
            "card_network": "visa",
            "close_date": "2026-07-30",
            "date": "2026-07-10",
            "description": "UBER TRIP",
            "normalized_merchant": "UBER TRIP",
            "amount": -5000.0,
            "currency": "ARS",
            "installment": None,
            "category": "Other/Uncategorized",
            "macro_group": "10% Leisure & Others",
            "flow_type": "expense",
            "excluded_from_budget": False,
            "embedding": [0.25] * 384,
        }
        return [dict(charge), dict(charge)]

    def test_two_identical_same_day_uber_charges_both_persist(self):
        res = db.write_intake_payload(
            file_name="bbva_visa_2026_07.pdf",
            bank="bbva",
            transactions=self._two_uber_charges(),
            upcoming_installments=[],
            file_id="stmt_uber_1",
            db_path=self.db_path,
        )
        self.assertEqual(res["status"], "committed")
        self.assertEqual(res["transactions_written"], 2)

        with db.fresh_connection(self.db_path) as conn:
            rows = conn.execute(
                "SELECT id, description, amount, duplicate_key FROM transactions ORDER BY id"
            ).fetchall()
            self.assertEqual(len(rows), 2)
            self.assertNotEqual(rows[0]["duplicate_key"], rows[1]["duplicate_key"])
            vec_count = conn.execute("SELECT COUNT(*) FROM transaction_vectors").fetchone()[0]
            self.assertEqual(vec_count, 2)

    @patch("data_load.orchestrator.identify_bank")
    @patch("data_load.orchestrator.extract_statement_data")
    def test_reingest_same_statement_same_and_different_file_id_adds_zero_rows(
        self, mock_extract, mock_identify
    ):
        mock_identify.return_value = {"file": "bbva_visa_2026_07.pdf", "bank": "bbva"}
        mock_extract.return_value = {
            "close_date": "2026-07-30",
            "transactions": [
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-10",
                    "description": "UBER TRIP",
                    "amount": -5000.0,
                    "currency": "ARS",
                },
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-10",
                    "description": "UBER TRIP",
                    "amount": -5000.0,
                    "currency": "ARS",
                },
            ],
            "upcoming_installments": [],
        }

        orch = IntakeOrchestrator()
        first = orch.process_file(
            "bbva_visa_2026_07.pdf", file_id="upload_uuid_1", db_path=self.db_path
        )
        self.assertEqual(first["status"], "committed")
        self.assertEqual(first["transactions_written"], 2)

        # Re-ingest with the exact same file_id
        same_id = orch.process_file(
            "bbva_visa_2026_07.pdf", file_id="upload_uuid_1", db_path=self.db_path
        )
        self.assertEqual(same_id["status"], "already_processed")
        self.assertEqual(same_id["transactions_written"], 0)

        # Re-ingest exact same statement under a different file_id
        diff_id = orch.process_file(
            "bbva_visa_2026_07.pdf", file_id="upload_uuid_2", db_path=self.db_path
        )
        self.assertEqual(diff_id["transactions_written"], 0)

        with db.fresh_connection(self.db_path) as conn:
            txn_count = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
            vec_count = conn.execute("SELECT COUNT(*) FROM transaction_vectors").fetchone()[0]
            self.assertEqual(txn_count, 2)
            self.assertEqual(vec_count, 2)

    def test_atomic_rollback_on_db_error_writes_zero_partial_rows_and_logs_error(self):
        txns = [
            {
                "account_type": "tdc",
                "card_network": "visa",
                "close_date": "2026-07-30",
                "date": "2026-07-10",
                "description": "CARREFOUR EXPRESS",
                "amount": -12000.0,
                "currency": "ARS",
                "category": "Supermarket",
                "macro_group": "70% Needs/Fixed Pays",
                "flow_type": "expense",
                "excluded_from_budget": False,
                "embedding": [0.1] * 384,
            },
            {
                "account_type": "tdc",
                "card_network": "visa",
                "close_date": "2026-07-30",
                "date": "2026-07-11",
                "description": "BROKEN TXN",
                "amount": -500.0,
                "currency": "ARS",
                "category": "Leisure",
                "macro_group": "10% Leisure & Others",
                "flow_type": "not_a_valid_flow_type",  # triggers rollback mid-transaction
                "excluded_from_budget": False,
                "embedding": [0.2] * 384,
            },
        ]

        with self.assertRaises(RuntimeError):
            db.write_intake_payload(
                file_name="corrupt_statement.pdf",
                bank="bbva",
                transactions=txns,
                upcoming_installments=[{"month": "2026-08", "amount": 5000.0}],
                file_id="corrupt_file_1",
                db_path=self.db_path,
            )

        with db.fresh_connection(self.db_path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0], 0)
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM transaction_vectors").fetchone()[0], 0
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM upcoming_installments").fetchone()[0], 0
            )
            self.assertFalse(db.is_file_processed(conn, "corrupt_file_1"))

            err_rows = conn.execute(
                "SELECT file_name, step, message FROM errors WHERE file_name = ?",
                ("corrupt_statement.pdf",),
            ).fetchall()
            self.assertEqual(len(err_rows), 1)
            self.assertEqual(err_rows[0]["step"], "Task 4 Database Write")
            self.assertIn("Invalid flow_type", err_rows[0]["message"])


class TestINV03SameBankTdcTransfers(unittest.TestCase):
    """INV-03: Same-bank TDC payments & internal transfers are neutral (excluded_from_budget=1)."""

    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp_dir.name) / "inv03.db")
        with db.fresh_connection(self.db_path) as conn:
            db.init_db(conn)

    def tearDown(self):
        self._tmp_dir.cleanup()

    def test_bbva_checking_pago_tarjeta_visa_and_visa_su_pago_are_transfers(self):
        batch = [
            {
                "bank": "bbva",
                "account_type": "account",
                "card_network": None,
                "date": "2026-07-05",
                "description": "PAGO TARJETA VISA",
                "amount": -100000.0,
                "currency": "ARS",
            },
            {
                "bank": "bbva",
                "account_type": "tdc",
                "card_network": "visa",
                "close_date": "2026-07-30",
                "date": "2026-07-06",
                "description": "SU PAGO",
                "amount": 100000.0,
                "currency": "ARS",
            },
        ]

        with db.fresh_connection(self.db_path) as conn:
            categorized = categorize_transactions(batch, conn=conn)

        self.assertEqual(len(categorized), 2)
        for item in categorized:
            self.assertEqual(item["flow_type"], "transfer")
            self.assertTrue(item["excluded_from_budget"])

        # Persist and verify DB values
        db.write_intake_payload(
            file_name="bbva_combined.pdf",
            bank="bbva",
            transactions=categorized,
            file_id="bbva_transfer_1",
            db_path=self.db_path,
        )
        with db.fresh_connection(self.db_path) as conn:
            rows = conn.execute(
                "SELECT description, flow_type, excluded_from_budget FROM transactions ORDER BY id"
            ).fetchall()
            self.assertEqual(len(rows), 2)
            for row in rows:
                self.assertEqual(row["flow_type"], "transfer")
                self.assertEqual(row["excluded_from_budget"], 1)

    def test_same_bank_opposite_sign_pair_within_7_days_tags_both_transfer(self):
        batch = [
            {
                "bank": "galicia",
                "account_type": "account",
                "date": "2026-07-10",
                "description": "DEBITO CUENTA CORRIENTE",
                "amount": -85000.0,
                "currency": "ARS",
            },
            {
                "bank": "galicia",
                "account_type": "tdc",
                "card_network": "mastercard",
                "close_date": "2026-07-30",
                "date": "2026-07-16",  # 6 days later (<= 7)
                "description": "ACREDITACION CUENTA",
                "amount": 85000.0,
                "currency": "ARS",
            },
        ]

        with db.fresh_connection(self.db_path) as conn:
            categorized = categorize_transactions(batch, conn=conn)

        self.assertEqual(categorized[0]["flow_type"], "transfer")
        self.assertTrue(categorized[0]["excluded_from_budget"])
        self.assertEqual(categorized[1]["flow_type"], "transfer")
        self.assertTrue(categorized[1]["excluded_from_budget"])

    def test_different_bank_coincidental_opposite_amounts_do_not_falsely_pair(self):
        batch = [
            {
                "bank": "bbva",
                "account_type": "account",
                "date": "2026-07-10",
                "description": "COMPRA LOCAL DESCONOCIDO",
                "amount": -42000.0,
                "currency": "ARS",
            },
            {
                "bank": "galicia",
                "account_type": "tdc",
                "card_network": "visa",
                "close_date": "2026-07-30",
                "date": "2026-07-10",
                "description": "REINTEGRO PROMOCION",
                "amount": 42000.0,
                "currency": "ARS",
            },
        ]

        with db.fresh_connection(self.db_path) as conn:
            categorized = categorize_transactions(batch, conn=conn)

        self.assertEqual(categorized[0]["flow_type"], "expense")
        self.assertFalse(categorized[0]["excluded_from_budget"])
        self.assertEqual(categorized[1]["flow_type"], "refund")
        self.assertFalse(categorized[1]["excluded_from_budget"])

    def test_same_bank_pair_over_7_days_apart_does_not_pair(self):
        batch = [
            {
                "bank": "bbva",
                "account_type": "account",
                "date": "2026-07-01",
                "description": "MOVIMIENTO GENERICO",
                "amount": -33000.0,
                "currency": "ARS",
            },
            {
                "bank": "bbva",
                "account_type": "tdc",
                "card_network": "visa",
                "date": "2026-07-12",  # 11 days (> 7)
                "description": "CREDITO GENERICO",
                "amount": 33000.0,
                "currency": "ARS",
            },
        ]

        with db.fresh_connection(self.db_path) as conn:
            categorized = categorize_transactions(batch, conn=conn)

        self.assertEqual(categorized[0]["flow_type"], "expense")
        self.assertFalse(categorized[0]["excluded_from_budget"])
        self.assertEqual(categorized[1]["flow_type"], "refund")
        self.assertFalse(categorized[1]["excluded_from_budget"])


class TestINV05AuditabilityAndMerchantNormalization(unittest.TestCase, _IsolatedFlaskMixin):
    """INV-05: Raw description preserved verbatim, normalized_merchant strips noise, PATCH rejects immutable fields."""

    def setUp(self):
        self._setup_isolated_flask()

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_raw_description_preserved_and_normalized_merchant_strips_noise(self):
        self.assertEqual(normalize_merchant("CARREFOUR EXPRESS C.03/12"), "CARREFOUR EXPRESS")
        self.assertEqual(normalize_merchant("FRAVEGA CUOTA 03/12"), "FRAVEGA")
        self.assertEqual(normalize_merchant("UBER *123456"), "UBER")
        self.assertEqual(normalize_merchant("STARBUCKS SUC 042 REF 998877"), "STARBUCKS")

        raw_desc = "CARREFOUR EXPRESS C.03/12"
        with db.fresh_connection(self.db_path) as conn:
            categorized = categorize_transactions(
                [
                    {
                        "bank": "bbva",
                        "account_type": "tdc",
                        "card_network": "visa",
                        "close_date": "2026-07-30",
                        "date": "2026-07-12",
                        "description": raw_desc,
                        "amount": -18500.0,
                        "currency": "ARS",
                    }
                ],
                conn=conn,
            )

        self.assertEqual(categorized[0]["description"], raw_desc)
        self.assertEqual(categorized[0]["normalized_merchant"], "CARREFOUR EXPRESS")
        self.assertEqual(categorized[0]["category"], "Supermarket")

        db.write_intake_payload(
            file_name="bbva_norm.pdf",
            bank="bbva",
            transactions=categorized,
            file_id="norm_1",
            db_path=self.db_path,
        )
        with db.fresh_connection(self.db_path) as conn:
            row = conn.execute(
                "SELECT description, normalized_merchant FROM transactions"
            ).fetchone()
            self.assertEqual(row["description"], raw_desc)
            self.assertEqual(row["normalized_merchant"], "CARREFOUR EXPRESS")

    def test_patch_rejects_immutable_audit_fields_with_400(self):
        db.write_intake_payload(
            file_name="audit.pdf",
            bank="bbva",
            transactions=[
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-12",
                    "description": "CARREFOUR EXPRESS C.03/12",
                    "normalized_merchant": "CARREFOUR EXPRESS",
                    "amount": -18500.0,
                    "currency": "ARS",
                    "category": "Supermarket",
                    "macro_group": "70% Needs/Fixed Pays",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                }
            ],
            file_id="audit_1",
            db_path=self.db_path,
        )
        with db.fresh_connection(self.db_path) as conn:
            txn_id = conn.execute("SELECT id FROM transactions").fetchone()["id"]

        for forbidden_payload in (
            {"description": "TAMPERED"},
            {"amount": -1.0},
            {"date": "2020-01-01"},
            {"category": "Leisure", "description": "TAMPERED"},
        ):
            resp = self.client.patch(f"/api/transactions/{txn_id}", json=forbidden_payload)
            self.assertEqual(resp.status_code, 400, f"Expected 400 for {forbidden_payload}")
            self.assertIn("error", resp.get_json())

        # Confirm DB row is completely untouched
        with db.fresh_connection(self.db_path) as conn:
            row = db.get_transaction_by_id(conn, txn_id)
            self.assertEqual(row["description"], "CARREFOUR EXPRESS C.03/12")
            self.assertEqual(row["amount"], -18500.0)
            self.assertEqual(row["date"], "2026-07-12")
            self.assertEqual(row["manual_override"], 0)

        # Non-existent transaction returns 404
        not_found = self.client.patch("/api/transactions/999999", json={"notes": "missing"})
        self.assertEqual(not_found.status_code, 404)


class TestINV08EditableRulesAndManualOverridePrecedence(unittest.TestCase, _IsolatedFlaskMixin):
    """INV-08: Seeded DB rules, Food Delivery invariant, CRUD API, manual_override precedence & vector re-embed."""

    def setUp(self):
        self._setup_isolated_flask()

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_default_rules_seeded_and_food_delivery_invariant_always_holds(self):
        with db.fresh_connection(self.db_path) as conn:
            rules = db.list_category_rules(conn, enabled_only=True)
            self.assertGreaterEqual(len(rules), len(db.DEFAULT_CATEGORY_RULES))

            # Add an overriding high-priority rule trying to classify Rappi as Supermarket
            db.create_category_rule(
                conn,
                pattern="rappi",
                match_type="keyword",
                category="Supermarket",
                macro_group="70% Needs/Fixed Pays",
                priority=1,
            )
            updated_rules = db.list_category_rules(conn, enabled_only=True)

        for desc in ("Rappi Supermercado", "PedidosYa Market", "Uber Eats Burger"):
            res = categorize_single_transaction(desc, amount=-4500.0, rules=updated_rules)
            self.assertEqual(res["category"], "Food Delivery", f"Failed for {desc}")
            self.assertEqual(res["macro_group"], "10% Leisure & Others", f"Failed for {desc}")

    def test_post_category_rule_with_apply_to_existing_classifies_uncategorized(self):
        db.write_intake_payload(
            file_name="gym.pdf",
            bank="bbva",
            transactions=[
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-05",
                    "description": "MEGATLON PALERMO C.01/03",
                    "normalized_merchant": "MEGATLON PALERMO",
                    "amount": -35000.0,
                    "currency": "ARS",
                    "category": "Other/Uncategorized",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.4] * 384,
                }
            ],
            file_id="gym_1",
            db_path=self.db_path,
        )

        # Appears in uncategorized triage queue
        triage_resp = self.client.get("/api/transactions?uncategorized=true")
        self.assertEqual(triage_resp.status_code, 200)
        self.assertEqual(len(triage_resp.get_json()), 1)

        # Create rule with apply_to_existing=True
        create_resp = self.client.post(
            "/api/category_rules",
            json={
                "pattern": "megatlon",
                "match_type": "keyword",
                "category": "Health",
                "apply_to_existing": True,
            },
        )
        self.assertEqual(create_resp.status_code, 201)
        body = create_resp.get_json()
        self.assertIn("rule", body)
        self.assertEqual(body["rule"]["category"], "Health")
        self.assertEqual(body["rule"]["macro_group"], "70% Needs/Fixed Pays")
        self.assertEqual(body["applied"]["updated"], 1)
        self.assertIn("charts", body)

        # No longer in uncategorized queue
        triage_after = self.client.get("/api/transactions?uncategorized=true")
        self.assertEqual(triage_after.status_code, 200)
        self.assertEqual(triage_after.get_json(), [])

    def test_manual_override_updates_vector_and_persists_across_rule_reapply(self):
        initial_vec = [0.5] * 384
        db.write_intake_payload(
            file_name="manual_test.pdf",
            bank="galicia",
            transactions=[
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-10",
                    "description": "TIENDA ALPHA SUC 01",
                    "normalized_merchant": "TIENDA ALPHA",
                    "amount": -10000.0,
                    "currency": "ARS",
                    "category": "Other/Uncategorized",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": initial_vec,
                },
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-11",
                    "description": "TIENDA ALPHA SUC 02",
                    "normalized_merchant": "TIENDA ALPHA",
                    "amount": -12000.0,
                    "currency": "ARS",
                    "category": "Other/Uncategorized",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": initial_vec,
                },
            ],
            file_id="manual_1",
            db_path=self.db_path,
        )

        with db.fresh_connection(self.db_path) as conn:
            ids = [
                r["id"]
                for r in conn.execute("SELECT id FROM transactions ORDER BY id ASC").fetchall()
            ]
        txn_override_id, txn_auto_id = ids[0], ids[1]

        # Override txn #1 with deterministic embedding verification
        with patch(
            "web_app.processor.encode_transaction", side_effect=_deterministic_text_vector
        ):
            patch_resp = self.client.patch(
                f"/api/transactions/{txn_override_id}",
                json={
                    "category": "Leisure",
                    "notes": "birthday gift at alpha",
                },
            )
        self.assertEqual(patch_resp.status_code, 200)
        patched = patch_resp.get_json()["transaction"]
        self.assertEqual(patched["manual_override"], 1)
        self.assertEqual(patched["category"], "Leisure")
        self.assertEqual(patched["macro_group"], "10% Leisure & Others")
        self.assertEqual(patched["notes"], "birthday gift at alpha")

        with db.fresh_connection(self.db_path) as conn:
            stored_vec = _read_vector(conn, txn_override_id)
            expected_vec = _deterministic_text_vector(patched)
            self.assertIsNotNone(stored_vec)
            self.assertEqual(len(stored_vec), 384)
            self.assertNotEqual(stored_vec, initial_vec)
            for a, b in zip(stored_vec, expected_vec):
                self.assertAlmostEqual(a, b, places=5)

        # Add a rule matching TIENDA ALPHA -> Supermarket (without applying yet)
        rule_resp = self.client.post(
            "/api/category_rules",
            json={
                "pattern": "tienda alpha",
                "match_type": "keyword",
                "category": "Supermarket",
                "apply_to_existing": False,
            },
        )
        self.assertEqual(rule_resp.status_code, 201)

        # Re-apply rules across ALL transactions (uncategorized_only=False)
        apply_resp = self.client.post(
            "/api/category_rules/apply",
            json={"uncategorized_only": False},
        )
        self.assertEqual(apply_resp.status_code, 200)
        stats = apply_resp.get_json()["applied"]
        self.assertGreaterEqual(stats["skipped_manual"], 1)
        self.assertEqual(stats["updated"], 1)

        with db.fresh_connection(self.db_path) as conn:
            row_manual = db.get_transaction_by_id(conn, txn_override_id)
            row_auto = db.get_transaction_by_id(conn, txn_auto_id)
            self.assertEqual(row_manual["category"], "Leisure")
            self.assertEqual(row_manual["manual_override"], 1)
            self.assertEqual(row_manual["notes"], "birthday gift at alpha")
            self.assertEqual(row_auto["category"], "Supermarket")
            self.assertEqual(row_auto["manual_override"], 0)

    def test_delete_category_rule_and_404_on_repeat(self):
        create_resp = self.client.post(
            "/api/category_rules",
            json={
                "pattern": "veterinaria",
                "match_type": "keyword",
                "category": "Health",
            },
        )
        self.assertEqual(create_resp.status_code, 201)
        rule_id = create_resp.get_json()["rule"]["id"]

        del_first = self.client.delete(f"/api/category_rules/{rule_id}")
        self.assertEqual(del_first.status_code, 200)
        self.assertEqual(del_first.get_json(), {"deleted": True, "id": rule_id})

        del_second = self.client.delete(f"/api/category_rules/{rule_id}")
        self.assertEqual(del_second.status_code, 404)


class TestINV09LocalFirstAndEnrichedEmbeddings(unittest.TestCase, _IsolatedFlaskMixin):
    """INV-09: Enriched embedding text excludes numeric amount & dates; API flows work with zero external keys."""

    def setUp(self):
        self._setup_isolated_flask()

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_build_embedding_text_includes_semantic_fields_and_excludes_amount_and_dates(self):
        txn = {
            "description": "CARREFOUR EXPRESS C.03/12",
            "normalized_merchant": "CARREFOUR EXPRESS",
            "category": "Supermarket",
            "macro_group": "70% Needs/Fixed Pays",
            "notes": "weekly groceries home",
            "amount": -98765.43,
            "date": "2026-07-15",
            "close_date": "2026-07-31",
        }
        text = build_embedding_text(txn)

        self.assertIn("carrefour express", text)
        self.assertIn("c.03/12", text)
        self.assertIn("supermarket", text)
        self.assertIn("70% needs/fixed pays", text)
        self.assertIn("weekly groceries home", text)

        self.assertNotIn("98765", text)
        self.assertNotIn("43", text)
        self.assertNotIn("2026-07-15", text)
        self.assertNotIn("2026-07-31", text)

    def test_full_override_rules_and_charts_api_run_without_gemini_api_key(self):
        db.write_intake_payload(
            file_name="offline.pdf",
            bank="bbva",
            transactions=[
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-14",
                    "description": "CAFE LOCAL BARRIO",
                    "normalized_merchant": "CAFE LOCAL BARRIO",
                    "amount": -6500.0,
                    "currency": "ARS",
                    "category": "Other/Uncategorized",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                }
            ],
            file_id="offline_1",
            db_path=self.db_path,
        )
        with db.fresh_connection(self.db_path) as conn:
            txn_id = conn.execute("SELECT id FROM transactions").fetchone()["id"]

        saved_key = os.environ.pop("GEMINI_API_KEY", None)
        try:
            self.assertNotIn("GEMINI_API_KEY", os.environ)

            r_rules = self.client.get("/api/category_rules")
            self.assertEqual(r_rules.status_code, 200)
            self.assertIn("rules", r_rules.get_json())

            r_patch = self.client.patch(
                f"/api/transactions/{txn_id}",
                json={"category": "Leisure", "notes": "coffee with friend"},
            )
            self.assertEqual(r_patch.status_code, 200)
            self.assertIn("charts", r_patch.get_json())

            r_post = self.client.post(
                "/api/category_rules",
                json={
                    "pattern": "cafe local",
                    "match_type": "keyword",
                    "category": "Leisure",
                    "apply_to_existing": True,
                },
            )
            self.assertEqual(r_post.status_code, 201)
            rule_id = r_post.get_json()["rule"]["id"]

            r_apply = self.client.post(
                "/api/category_rules/apply", json={"uncategorized_only": False}
            )
            self.assertEqual(r_apply.status_code, 200)

            r_charts = self.client.get("/api/charts")
            self.assertEqual(r_charts.status_code, 200)
            charts_body = r_charts.get_json()
            self.assertIn("monthly_expenses", charts_body)
            self.assertIn("macro_groups", charts_body)
            self.assertIn("category_sunburst", charts_body)

            r_del = self.client.delete(f"/api/category_rules/{rule_id}")
            self.assertEqual(r_del.status_code, 200)
        finally:
            if saved_key is not None:
                os.environ["GEMINI_API_KEY"] = saved_key


class TestCwdIndependenceAndVersionedMigrations(unittest.TestCase):
    """CWD-independent path resolution and PRAGMA user_version migrations (v0/v1 -> v2)."""

    def test_cwd_independence_repo_root_vs_web_app(self):
        clean_env = dict(os.environ)
        clean_env.pop("FINANCE_DB_PATH", None)
        clean_env.pop("UPLOAD_FOLDER", None)
        clean_env["PYTHONPATH"] = str(REPO_ROOT)

        probe = (
            "import json; "
            "from db import db; "
            "from web_app import processor; "
            "print(json.dumps({'db_path': db.DB_PATH, 'upload_folder': str(processor.UPLOAD_FOLDER)}))"
        )

        root_res = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(REPO_ROOT),
            env=clean_env,
            capture_output=True,
            text=True,
            check=True,
        )
        webapp_res = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(REPO_ROOT / "web_app"),
            env=clean_env,
            capture_output=True,
            text=True,
            check=True,
        )

        root_paths = json.loads(root_res.stdout.strip())
        webapp_paths = json.loads(webapp_res.stdout.strip())

        self.assertEqual(root_paths["db_path"], webapp_paths["db_path"])
        self.assertEqual(root_paths["db_path"], str(REPO_ROOT / "finance.db"))
        self.assertEqual(root_paths["upload_folder"], webapp_paths["upload_folder"])
        self.assertEqual(root_paths["upload_folder"], str(REPO_ROOT / "uploaded_pdfs"))

    def test_init_db_sets_user_version_and_fast_paths_subsequent_calls(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_path = str(Path(tmp_dir) / "versioned.db")
            with db.fresh_connection(db_path) as conn:
                db.init_db(conn)
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                self.assertEqual(version, db.SCHEMA_VERSION)

                executed: list[str] = []
                conn.set_trace_callback(executed.append)
                db.init_db(conn)
                conn.set_trace_callback(None)

                self.assertEqual(len(executed), 1)
                self.assertEqual(executed[0].strip().upper(), "PRAGMA USER_VERSION")

    def test_legacy_v0_db_upgrades_cleanly_without_losing_rows(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_path = str(Path(tmp_dir) / "legacy_v0.db")
            conn = sqlite3.connect(db_path)
            conn.execute("""
                CREATE TABLE transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_file_id TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    bank TEXT NOT NULL,
                    account_type TEXT NOT NULL,
                    card_network TEXT,
                    close_date TEXT,
                    date TEXT NOT NULL,
                    description TEXT NOT NULL,
                    amount REAL NOT NULL,
                    currency TEXT NOT NULL DEFAULT 'ARS',
                    installment TEXT,
                    category TEXT NOT NULL,
                    macro_group TEXT NOT NULL,
                    excluded_from_budget INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT DEFAULT (datetime('now'))
                )
            """)
            conn.executemany(
                """
                INSERT INTO transactions (
                    source_file_id, file_name, bank, account_type, card_network,
                    close_date, date, description, amount, currency,
                    category, macro_group, excluded_from_budget
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    ("f1", "old.pdf", "bbva", "tdc", "visa", "2026-05-30", "2026-05-10", "NETFLIX", -5000.0, "ARS", "Streaming", "10% Leisure & Others", 0),
                    ("f1", "old.pdf", "bbva", "tdc", "visa", "2026-05-30", "2026-05-12", "BONIFICACION", 1200.0, "ARS", "Other/Uncategorized", "10% Leisure & Others", 0),
                    ("f1", "old.pdf", "bbva", "tdc", "visa", "2026-05-30", "2026-05-15", "SU PAGO", 40000.0, "ARS", "Other/Uncategorized", "10% Leisure & Others", 1),
                ],
            )
            conn.commit()
            conn.close()

            with db.fresh_connection(db_path) as upgraded:
                db.init_db(upgraded)
                self.assertEqual(
                    upgraded.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION
                )
                rows = upgraded.execute(
                    "SELECT description, flow_type, normalized_merchant, account_id, duplicate_key "
                    "FROM transactions ORDER BY id ASC"
                ).fetchall()
                self.assertEqual(len(rows), 3)
                self.assertEqual(rows[0]["flow_type"], "expense")
                self.assertEqual(rows[1]["flow_type"], "refund")
                self.assertEqual(rows[2]["flow_type"], "transfer")
                for row in rows:
                    self.assertIsNotNone(row["account_id"])
                    self.assertIsNotNone(row["duplicate_key"])
                    self.assertEqual(row["normalized_merchant"], row["description"])

                self.assertGreaterEqual(
                    len(db.list_category_rules(upgraded, enabled_only=True)),
                    len(db.DEFAULT_CATEGORY_RULES),
                )

    def test_legacy_v1_db_upgrades_cleanly_without_losing_rows(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_path = str(Path(tmp_dir) / "legacy_v1.db")
            with db.fresh_connection(db_path) as conn:
                db._migrate_v0_to_v1(conn)
                txn = {
                    "close_date": "2026-06-30",
                    "date": "2026-06-11",
                    "description": "CARREFOUR",
                    "amount": -22000.0,
                }
                conn.execute(
                    """
                    INSERT INTO transactions (
                        source_file_id, file_name, bank, account_type, card_network,
                        close_date, date, description, amount, currency,
                        category, macro_group, excluded_from_budget, duplicate_key
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "v1_file",
                        "v1.pdf",
                        "galicia",
                        "tdc",
                        "visa",
                        txn["close_date"],
                        txn["date"],
                        txn["description"],
                        txn["amount"],
                        "ARS",
                        "Supermarket",
                        "70% Needs/Fixed Pays",
                        0,
                        db.transaction_duplicate_key(txn),
                    ),
                )
                conn.commit()
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 1)

                db.init_db(conn)
                self.assertEqual(
                    conn.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION
                )
                rows = conn.execute("SELECT * FROM transactions").fetchall()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["description"], "CARREFOUR")
                self.assertEqual(rows[0]["flow_type"], "expense")
                self.assertIsNotNone(rows[0]["account_id"])
                self.assertGreater(
                    conn.execute("SELECT COUNT(*) FROM category_rules").fetchone()[0], 0
                )


class TestUIContractINT001(unittest.TestCase):
    """UI contract verification for Triage & Rules wiring and valid inline JavaScript."""

    def test_index_html_triage_and_rules_wiring_and_valid_js(self):
        index_path = REPO_ROOT / "web_app" / "frontend_static" / "index.html"
        html = index_path.read_text(encoding="utf-8")

        # Verify expected INT-001 API endpoint wiring
        self.assertIn("/api/transactions?uncategorized=true", html)
        self.assertIn("/api/category_rules", html)
        self.assertIn("/api/category_rules/apply", html)
        self.assertIn("method: 'PATCH'", html)
        self.assertIn("/api/transactions/${txnId}", html)
        self.assertIn("method: 'DELETE'", html)

        # Validate all inline JS <script> blocks with node --check, and JSON blocks with json.loads
        scripts = re.findall(r"<script([^>]*)>(.*?)</script>", html, re.S | re.I)
        js_checked = 0
        for attrs, body in scripts:
            attrs_lower = attrs.lower()
            if "src=" in attrs_lower:
                continue
            if "application/json" in attrs_lower:
                json.loads(body)
                continue
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".js", encoding="utf-8", delete=False
            ) as tmp_js:
                tmp_js.write(body)
                tmp_js_path = tmp_js.name
            try:
                proc = subprocess.run(
                    ["node", "--check", tmp_js_path],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"node --check failed on inline script:\n{proc.stderr}",
                )
                js_checked += 1
            finally:
                if os.path.exists(tmp_js_path):
                    os.remove(tmp_js_path)

        self.assertGreaterEqual(js_checked, 1)


if __name__ == "__main__":
    unittest.main()
