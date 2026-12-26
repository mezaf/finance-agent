"""
tests/intent_evals/test_int_001_c3_triage_conflicts.py — Independent Verification for INT-001 (c3).

Verifies triage queue approval cleanup (INV-08), deterministic category rule conflict
detection, HTTP 409 conflict & replace/keep_both resolution API, and modular UI contract.

Applicable invariants: INV-05, INV-08, INV-09, INV-10, INV-11.
"""

from __future__ import annotations

import importlib
import os
import re
import tempfile
import unittest
from pathlib import Path

from data_load.categorize import detect_category_rule_conflicts
from db import db

from .frontend_helpers import assert_frontend_js_valid

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


class _IsolatedFlaskMixin:
    """Provides an isolated temporary SQLite DB and Flask test_client."""

    def _setup_isolated_flask(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp_dir.name) / "test_int_001_c3.db")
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

    def _seed_txn(
        self,
        *,
        file_id: str,
        date: str,
        description: str,
        normalized_merchant: str,
        amount: float,
        category: str = "Other/Uncategorized",
        macro_group: str = "10% Leisure & Others",
        flow_type: str = "expense",
        manual_override: int = 0,
    ) -> int:
        db.write_intake_payload(
            file_name=f"{file_id}.pdf",
            bank="bbva",
            transactions=[
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-11-25",
                    "date": date,
                    "description": description,
                    "normalized_merchant": normalized_merchant,
                    "amount": amount,
                    "currency": "ARS",
                    "category": category,
                    "macro_group": macro_group,
                    "flow_type": flow_type,
                    "excluded_from_budget": False,
                    "manual_override": manual_override,
                    "embedding": [0.1] * 384,
                }
            ],
            file_id=file_id,
            db_path=self.db_path,
        )
        with db.fresh_connection(self.db_path) as conn:
            row = conn.execute(
                "SELECT id FROM transactions WHERE source_file_id = ? ORDER BY id DESC LIMIT 1",
                (file_id,),
            ).fetchone()
            return int(row["id"])


class TestTriageApprovalCleanup(unittest.TestCase, _IsolatedFlaskMixin):
    """Approved triage rows leave uncategorized queue even when staying Other/Uncategorized (INV-08)."""

    def setUp(self):
        self._setup_isolated_flask()

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_approving_other_uncategorized_removes_from_triage_queue_only(self):
        txn_id = self._seed_txn(
            file_id="triage_keep_other",
            date="2026-11-10",
            description="KIOSCO DESCONOCIDO",
            normalized_merchant="KIOSCO DESCONOCIDO",
            amount=-2500.0,
        )

        # Initially visible in uncategorized queue
        r_before = self.client.get("/api/transactions?uncategorized=true")
        self.assertEqual(r_before.status_code, 200)
        self.assertIn(txn_id, [t["id"] for t in r_before.get_json()])

        # Approve row keeping category='Other/Uncategorized' (adding note confirms manual approval)
        r_patch = self.client.patch(
            f"/api/transactions/{txn_id}",
            json={
                "category": "Other/Uncategorized",
                "macro_group": "10% Leisure & Others",
                "flow_type": "expense",
                "excluded_from_budget": False,
                "notes": "Verified one-off misc spend",
            },
        )
        self.assertEqual(r_patch.status_code, 200)
        self.assertEqual(r_patch.get_json()["transaction"]["manual_override"], 1)

        # Gone from uncategorized triage queue
        r_after = self.client.get("/api/transactions?uncategorized=true")
        self.assertEqual(r_after.status_code, 200)
        self.assertNotIn(txn_id, [t["id"] for t in r_after.get_json()])

        # Still discoverable under explicit category filter
        r_cat = self.client.get("/api/transactions?category=Other/Uncategorized")
        self.assertEqual(r_cat.status_code, 200)
        self.assertIn(txn_id, [t["id"] for t in r_cat.get_json()])

    def test_save_plus_rule_clears_matching_uncategorized_and_preserves_manual_override(self):
        id_saved = self._seed_txn(
            file_id="petshop_1",
            date="2026-11-05",
            description="VETERINARIA HUELLAS",
            normalized_merchant="VETERINARIA HUELLAS",
            amount=-15000.0,
        )
        id_sibling = self._seed_txn(
            file_id="petshop_2",
            date="2026-11-12",
            description="VETERINARIA HUELLAS SUC 2",
            normalized_merchant="VETERINARIA HUELLAS",
            amount=-12000.0,
        )
        id_manual = self._seed_txn(
            file_id="petshop_manual",
            date="2026-11-15",
            description="VETERINARIA HUELLAS",
            normalized_merchant="VETERINARIA HUELLAS",
            amount=-8000.0,
            category="Leisure",
            macro_group="10% Leisure & Others",
            manual_override=1,
        )

        # Save first row manually
        r_patch = self.client.patch(
            f"/api/transactions/{id_saved}",
            json={
                "category": "Health",
                "macro_group": "70% Needs/Fixed Pays",
                "flow_type": "expense",
                "excluded_from_budget": False,
            },
        )
        self.assertEqual(r_patch.status_code, 200)

        # Create rule with apply_to_existing=true
        r_rule = self.client.post(
            "/api/category_rules",
            json={
                "pattern": "VETERINARIA HUELLAS",
                "match_type": "merchant",
                "category": "Health",
                "macro_group": "70% Needs/Fixed Pays",
                "priority": 100,
                "apply_to_existing": True,
            },
        )
        self.assertEqual(r_rule.status_code, 201)

        # Neither saved nor sibling remains in uncategorized queue
        q_ids = [
            t["id"]
            for t in self.client.get("/api/transactions?uncategorized=true").get_json()
        ]
        self.assertNotIn(id_saved, q_ids)
        self.assertNotIn(id_sibling, q_ids)

        with db.fresh_connection(self.db_path) as conn:
            t_saved = db.get_transaction_by_id(conn, id_saved)
            t_sibling = db.get_transaction_by_id(conn, id_sibling)
            t_manual = db.get_transaction_by_id(conn, id_manual)
            self.assertEqual(t_saved["category"], "Health")
            self.assertEqual(t_saved["manual_override"], 1)
            self.assertEqual(t_sibling["category"], "Health")
            self.assertEqual(t_sibling["manual_override"], 0)
            # INV-08: pre-existing manual override untouched
            self.assertEqual(t_manual["category"], "Leisure")
            self.assertEqual(t_manual["manual_override"], 1)


class TestDeterministicRuleConflictDetection(unittest.TestCase):
    """Direct unit tests for data_load.categorize.detect_category_rule_conflicts."""

    def setUp(self):
        self.existing = [
            {
                "id": 1,
                "pattern": r"\b(rappi|pedidos\s*ya)\b",
                "match_type": "regex",
                "category": "Food Delivery",
                "macro_group": "10% Leisure & Others",
                "flow_type": None,
                "priority": 10,
                "enabled": 1,
            },
            {
                "id": 2,
                "pattern": "spotif",
                "match_type": "keyword",
                "category": "Streaming",
                "macro_group": "10% Leisure & Others",
                "flow_type": None,
                "priority": 60,
                "enabled": 1,
            },
            {
                "id": 3,
                "pattern": "disabled merchant",
                "match_type": "merchant",
                "category": "Leisure",
                "macro_group": "10% Leisure & Others",
                "flow_type": None,
                "priority": 100,
                "enabled": 0,
            },
        ]

    def test_duplicate_classification_conflict_overlap_disabled_and_unrelated(self):
        # Exact duplicate
        dup = detect_category_rule_conflicts(
            {
                "pattern": "spotif",
                "match_type": "keyword",
                "category": "Streaming",
                "macro_group": "10% Leisure & Others",
                "flow_type": None,
            },
            self.existing,
        )
        self.assertEqual(len(dup), 1)
        self.assertEqual(dup[0]["conflict_reason"], "duplicate")

        # Classification conflict (category mismatch)
        cat_conflict = detect_category_rule_conflicts(
            {
                "pattern": "spotif",
                "match_type": "keyword",
                "category": "Utilities",
                "macro_group": "70% Needs/Fixed Pays",
                "flow_type": None,
            },
            self.existing,
        )
        self.assertEqual(len(cat_conflict), 1)
        self.assertEqual(cat_conflict[0]["conflict_reason"], "classification_conflict")

        # Classification conflict (flow_type mismatch)
        flow_conflict = detect_category_rule_conflicts(
            {
                "pattern": "spotif",
                "match_type": "keyword",
                "category": "Streaming",
                "macro_group": "10% Leisure & Others",
                "flow_type": "transfer",
            },
            self.existing,
        )
        self.assertEqual(len(flow_conflict), 1)
        self.assertEqual(flow_conflict[0]["conflict_reason"], "classification_conflict")

        # Pattern overlap (same classification, keyword overlaps default regex)
        overlap = detect_category_rule_conflicts(
            {
                "pattern": "rappi",
                "match_type": "keyword",
                "category": "Food Delivery",
                "macro_group": "10% Leisure & Others",
                "flow_type": None,
            },
            self.existing,
        )
        self.assertEqual(len(overlap), 1)
        self.assertEqual(overlap[0]["conflict_reason"], "pattern_overlap")

        # Disabled existing rule does NOT conflict
        disabled = detect_category_rule_conflicts(
            {
                "pattern": "disabled merchant",
                "match_type": "merchant",
                "category": "Supermarket",
                "macro_group": "70% Needs/Fixed Pays",
                "flow_type": None,
            },
            self.existing,
        )
        self.assertEqual(disabled, [])

        # Unrelated rules have 0 conflicts
        for unrelated in ("veterinaria", "cafe local"):
            self.assertEqual(
                detect_category_rule_conflicts(
                    {
                        "pattern": unrelated,
                        "match_type": "keyword",
                        "category": "Leisure",
                        "macro_group": "10% Leisure & Others",
                        "flow_type": None,
                    },
                    self.existing,
                ),
                [],
            )


class TestCategoryRuleConflictAPI(unittest.TestCase, _IsolatedFlaskMixin):
    """POST /api/category_rules conflict HTTP 409, keep_both, replace, and 400 validation."""

    def setUp(self):
        self._setup_isolated_flask()
        with db.fresh_connection(self.db_path) as conn:
            self.r1 = db.create_category_rule(
                conn,
                pattern="gym club",
                match_type="keyword",
                category="Health",
                macro_group="70% Needs/Fixed Pays",
                priority=50,
            )
            self.r2 = db.create_category_rule(
                conn,
                pattern="gym club centro",
                match_type="keyword",
                category="Leisure",
                macro_group="10% Leisure & Others",
                priority=80,
            )

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_conflict_409_keep_both_replace_and_invalid_inputs_400(self):
        # Seed uncategorized + manual override transactions for apply_to_existing verification
        id_uncat = self._seed_txn(
            file_id="gym_uncat",
            date="2026-11-10",
            description="GYM CLUB PALERMO",
            normalized_merchant="GYM CLUB",
            amount=-20000.0,
        )
        id_manual = self._seed_txn(
            file_id="gym_manual",
            date="2026-11-11",
            description="GYM CLUB PALERMO",
            normalized_merchant="GYM CLUB",
            amount=-20000.0,
            category="Utilities",
            macro_group="70% Needs/Fixed Pays",
            manual_override=1,
        )

        with db.fresh_connection(self.db_path) as conn:
            before_count = len(db.list_category_rules(conn, enabled_only=False))

        # 1. Default on_conflict="error" -> HTTP 409 with code='RULE_CONFLICT' & conflicts list
        payload = {
            "pattern": "gym club",
            "match_type": "keyword",
            "category": "Leisure",
            "macro_group": "10% Leisure & Others",
            "priority": 40,
            "apply_to_existing": True,
        }
        r_409 = self.client.post("/api/category_rules", json=payload)
        self.assertEqual(r_409.status_code, 409)
        body_409 = r_409.get_json()
        self.assertEqual(body_409["code"], "RULE_CONFLICT")
        self.assertGreaterEqual(len(body_409["conflicts"]), 2)
        conflict_ids = [c["id"] for c in body_409["conflicts"]]
        self.assertIn(self.r1["id"], conflict_ids)
        self.assertIn(self.r2["id"], conflict_ids)

        # Must NOT have inserted a rule on 409
        with db.fresh_connection(self.db_path) as conn:
            self.assertEqual(len(db.list_category_rules(conn, enabled_only=False)), before_count)

        # 2. Invalid on_conflict and invalid regex -> HTTP 400 (never 409 or 500)
        self.assertEqual(
            self.client.post(
                "/api/category_rules",
                json={**payload, "on_conflict": "overwrite"},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/category_rules",
                json={
                    "pattern": "[unclosed",
                    "match_type": "regex",
                    "category": "Leisure",
                    "macro_group": "10% Leisure & Others",
                },
            ).status_code,
            400,
        )

        # 3. on_conflict="keep_both" -> HTTP 201 and keeps existing + new rule
        r_keep = self.client.post(
            "/api/category_rules",
            json={
                "pattern": "gym club",
                "match_type": "keyword",
                "category": "Leisure",
                "macro_group": "10% Leisure & Others",
                "priority": 40,
                "on_conflict": "keep_both",
                "apply_to_existing": False,
            },
        )
        self.assertEqual(r_keep.status_code, 201)
        kept_rule_id = r_keep.get_json()["rule"]["id"]
        with db.fresh_connection(self.db_path) as conn:
            ids_after_keep = {r["id"] for r in db.list_category_rules(conn, enabled_only=False)}
            self.assertTrue({self.r1["id"], self.r2["id"], kept_rule_id}.issubset(ids_after_keep))

        # 4. on_conflict="replace" -> HTTP 201 with replaced_rule_ids, updates primary in-place,
        # deletes extra conflicting rules, and applies to existing uncategorized items (preserving manual_override=1)
        r_rep = self.client.post(
            "/api/category_rules",
            json={
                "pattern": "gym club",
                "match_type": "keyword",
                "category": "Supermarket",
                "macro_group": "70% Needs/Fixed Pays",
                "priority": 35,
                "on_conflict": "replace",
                "apply_to_existing": True,
            },
        )
        self.assertEqual(r_rep.status_code, 201)
        rep_body = r_rep.get_json()
        self.assertEqual(set(rep_body["replaced_rule_ids"]), {self.r1["id"], self.r2["id"], kept_rule_id})
        updated_rule = rep_body["rule"]
        self.assertEqual(updated_rule["category"], "Supermarket")
        self.assertEqual(updated_rule["priority"], 35)
        self.assertIn(updated_rule["id"], {self.r1["id"], self.r2["id"], kept_rule_id})

        with db.fresh_connection(self.db_path) as conn:
            remaining_ids = {r["id"] for r in db.list_category_rules(conn, enabled_only=False)}
            self.assertIn(updated_rule["id"], remaining_ids)
            deleted_ids = set(rep_body["replaced_rule_ids"]) - {updated_rule["id"]}
            self.assertTrue(deleted_ids.isdisjoint(remaining_ids))

            t_uncat = db.get_transaction_by_id(conn, id_uncat)
            t_manual = db.get_transaction_by_id(conn, id_manual)
            self.assertEqual(t_uncat["category"], "Supermarket")
            self.assertEqual(t_manual["category"], "Utilities")
            self.assertEqual(t_manual["manual_override"], 1)


class TestRuleConflictAndTriageUIContract(unittest.TestCase):
    """Modular UI wiring for #ruleConflictModal, resolveRuleConflict, immediate queue removal, and valid JS."""

    def test_frontend_wires_rule_conflict_modal_and_passes_node_check(self):
        bundle, js_checked = assert_frontend_js_valid(self, REPO_ROOT)
        self.assertGreaterEqual(js_checked, 7)

        html = bundle["html"]
        triage_js = (bundle["static_dir"] / "js" / "triage.js").read_text(encoding="utf-8")
        app_js = (bundle["static_dir"] / "js" / "app.js").read_text(encoding="utf-8")
        combined = bundle["combined"]

        for token in (
            "ruleConflictModal",
            "resolveRuleConflict",
            "on_conflict",
            "RULE_CONFLICT",
            "409",
            "uncategorizedTransactions",
            "keep_both",
            "replace",
        ):
            self.assertIn(token, combined, f"Expected INT-001 c3 UI token '{token}' in frontend bundle")

        # Escape-key close handler wired in app.js
        self.assertIn("['ruleConflictModal', closeRuleConflictModal]", app_js)

        # saveTriageTransaction immediately removes approved row from uncategorizedTransactions
        save_match = re.search(
            r"async\s+function\s+saveTriageTransaction\s*\([^)]*\)\s*\{(.*?)\n\}",
            triage_js,
            re.S,
        )
        self.assertIsNotNone(save_match, "saveTriageTransaction() not found in js/triage.js")
        save_body = save_match.group(1)
        self.assertIn("uncategorizedTransactions = uncategorizedTransactions.filter(", save_body)
        self.assertIn("updateTriageBadge(uncategorizedTransactions.length)", save_body)
        self.assertIn("renderTriageList()", save_body)

        # Modal DOM IDs exist in index.html
        html_ids = set(re.findall(r'\bid\s*=\s*"([^"]+)"', html))
        for required_id in (
            "ruleConflictModal",
            "ruleConflictProposedBox",
            "ruleConflictList",
            "ruleConflictCancelBtn",
            "ruleConflictKeepBothBtn",
            "ruleConflictReplaceBtn",
        ):
            self.assertIn(required_id, html_ids, f"Missing DOM id '{required_id}' in index.html")


if __name__ == "__main__":
    unittest.main()
