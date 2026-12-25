"""
tests/intent_evals/test_int_003.py — Independent Intent Verification for INT-003.

Verifies INT-003 (Unified Cash Flow & 20/70/10 Budgeting) and applicable invariants:
INV-01, INV-02, INV-03, INV-04, INV-05, INV-09, INV-10, INV-11.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import sqlite3
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from data_analysis.analysis import (
    answer_chat_query,
    get_budget_status,
    get_cash_flow_summary,
)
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


class _IsolatedFlaskMixin:
    """Provides an isolated temp SQLite DB and Flask test_client without touching repo finance.db."""

    def _setup_isolated_flask(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp_dir.name) / "test_int_003.db")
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


class TestINT003UnifiedCashFlowAndTransferNeutrality(unittest.TestCase, _IsolatedFlaskMixin):
    """INT-003 Criterion 1 & account_scope: Unified cash flow, transfer neutrality, and scope switching."""

    def setUp(self):
        self._setup_isolated_flask()
        # Seed checking + TDC + same-bank TDC transfer pair in 2026-07
        db.write_intake_payload(
            file_name="bbva_checking_2026_07.pdf",
            bank="bbva",
            transactions=[
                {
                    "account_type": "checking",
                    "card_network": None,
                    "close_date": None,
                    "date": "2026-07-01",
                    "description": "HABERES SALARIO",
                    "normalized_merchant": "HABERES SALARIO",
                    "amount": 2000000.0,
                    "currency": "ARS",
                    "category": "Income",
                    "macro_group": "20% Savings & Invest",
                    "flow_type": "income",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                },
                {
                    "account_type": "checking",
                    "card_network": None,
                    "close_date": None,
                    "date": "2026-07-03",
                    "description": "ALQUILER DEPTO",
                    "normalized_merchant": "ALQUILER DEPTO",
                    "amount": -600000.0,
                    "currency": "ARS",
                    "category": "Housing/Rent",
                    "macro_group": "70% Needs/Fixed Pays",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                },
                {
                    "account_type": "checking",
                    "card_network": None,
                    "close_date": None,
                    "date": "2026-07-10",
                    "description": "PAGO TARJETA VISA",
                    "normalized_merchant": "PAGO TARJETA VISA",
                    "amount": -200000.0,
                    "currency": "ARS",
                    "category": "Other/Uncategorized",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "transfer",
                    "excluded_from_budget": True,
                    "embedding": [0.1] * 384,
                },
            ],
            file_id="checking_2026_07",
            db_path=self.db_path,
        )
        db.write_intake_payload(
            file_name="bbva_visa_2026_07.pdf",
            bank="bbva",
            close_date="2026-07-30",
            transactions=[
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-08",
                    "description": "CARREFOUR EXPRESS",
                    "normalized_merchant": "CARREFOUR EXPRESS",
                    "amount": -200000.0,
                    "currency": "ARS",
                    "category": "Supermarket",
                    "macro_group": "70% Needs/Fixed Pays",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.2] * 384,
                },
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-10",
                    "description": "SU PAGO",
                    "normalized_merchant": "SU PAGO",
                    "amount": 200000.0,
                    "currency": "ARS",
                    "category": "Other/Uncategorized",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "transfer",
                    "excluded_from_budget": True,
                    "embedding": [0.2] * 384,
                },
            ],
            file_id="visa_2026_07",
            db_path=self.db_path,
        )

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_cash_flow_summary_and_budget_api_exclude_transfers_and_compute_60pct_savings_rate(self):
        with db.fresh_connection(self.db_path) as conn:
            cf = get_cash_flow_summary(conn, month="2026-07")

        ars = cf["totals"]["by_currency"]["ARS"]
        self.assertEqual(ars["income"], 2000000.0)
        self.assertEqual(ars["expenses"], 800000.0)
        self.assertEqual(ars["net_savings"], 1200000.0)
        self.assertEqual(ars["savings_rate"], 60.0)

        resp = self.client.get("/api/budget?month=2026-07")
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertEqual(body["month"], "2026-07")
        api_ars = body["cash_flow"]["totals"]["by_currency"]["ARS"]
        self.assertEqual(api_ars["income"], 2000000.0)
        self.assertEqual(api_ars["expenses"], 800000.0)
        self.assertEqual(api_ars["net_savings"], 1200000.0)
        self.assertEqual(api_ars["savings_rate"], 60.0)

    def test_charts_account_scope_all_vs_tdc_and_invalid_returns_400(self):
        resp_all = self.client.get("/api/charts?month=2026-07&account_scope=all")
        self.assertEqual(resp_all.status_code, 200)
        all_body = resp_all.get_json()
        self.assertEqual(
            all_body["monthly_expenses"]["by_currency"]["ARS"],
            [{"month": "2026-07", "total": 800000.0}],
        )
        self.assertEqual(all_body["filter_applied"]["account_scope"], "all")

        resp_tdc = self.client.get("/api/charts?month=2026-07&account_scope=tdc")
        self.assertEqual(resp_tdc.status_code, 200)
        tdc_body = resp_tdc.get_json()
        self.assertEqual(
            tdc_body["monthly_expenses"]["by_currency"]["ARS"],
            [{"month": "2026-07", "total": 200000.0}],
        )
        self.assertEqual(tdc_body["filter_applied"]["account_scope"], "tdc")

        resp_bad = self.client.get("/api/charts?account_scope=invalid")
        self.assertEqual(resp_bad.status_code, 400)
        self.assertIn("error", resp_bad.get_json())

        resp_bad_analysis = self.client.get("/api/analysis?account_scope=invalid")
        self.assertEqual(resp_bad_analysis.status_code, 400)


class TestINT003BudgetVsActualNativeAndConverted(unittest.TestCase, _IsolatedFlaskMixin):
    """INT-003 Criterion 2: 20/70/10 derived & explicit targets, burn_status, native vs FX views."""

    def setUp(self):
        self._setup_isolated_flask()
        # Seed ARS + USD income and expenses in 2026-07 covering all burn_status states:
        # ARS income = 1,000,000 -> derived 70% Needs = 700,000; 20% Savings = 200,000; 10% Leisure = 100,000
        # ARS actuals:
        #   - 70% Needs: 595,000 (85% of 700k -> watch)
        #   - 20% Savings: 100,000 (50% of 200k -> behind)
        #   - 10% Leisure: 120,000 (120% of 100k -> over_budget)
        # USD income = 1,000 -> derived 70% Needs = 700; 20% Savings = 200; 10% Leisure = 100
        # USD actuals:
        #   - 70% Needs: 100 (~14.29% of 700 -> on_track)
        db.write_intake_payload(
            file_name="dual_cashflow_2026_07.pdf",
            bank="bbva",
            close_date="2026-07-30",
            transactions=[
                {
                    "account_type": "checking",
                    "date": "2026-07-01",
                    "description": "SALARY ARS",
                    "amount": 1000000.0,
                    "currency": "ARS",
                    "category": "Income",
                    "macro_group": "20% Savings & Invest",
                    "flow_type": "income",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                },
                {
                    "account_type": "checking",
                    "date": "2026-07-02",
                    "description": "FREELANCE USD",
                    "amount": 1000.0,
                    "currency": "USD",
                    "category": "Income",
                    "macro_group": "20% Savings & Invest",
                    "flow_type": "income",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                },
                {
                    "account_type": "checking",
                    "date": "2026-07-05",
                    "description": "RENT + UTILITIES ARS",
                    "amount": -595000.0,
                    "currency": "ARS",
                    "category": "Housing/Rent",
                    "macro_group": "70% Needs/Fixed Pays",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                },
                {
                    "account_type": "checking",
                    "date": "2026-07-06",
                    "description": "PLAZO FIJO ARS",
                    "amount": -100000.0,
                    "currency": "ARS",
                    "category": "Savings",
                    "macro_group": "20% Savings & Invest",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                },
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-09",
                    "description": "RAPPI + CINE ARS",
                    "amount": -120000.0,
                    "currency": "ARS",
                    "category": "Leisure",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                },
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-12",
                    "description": "CLOUD HOSTING USD",
                    "amount": -100.0,
                    "currency": "USD",
                    "category": "Utilities",
                    "macro_group": "70% Needs/Fixed Pays",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                },
            ],
            file_id="dual_cf_1",
            db_path=self.db_path,
        )

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_income_derived_targets_burn_statuses_and_explicit_month_override(self):
        with db.fresh_connection(self.db_path) as conn:
            status = get_budget_status(conn, month="2026-07")

        self.assertEqual(status["mode"], "native")
        by_key = {(m["macro_group"], m["currency"]): m for m in status["macro_groups"]}

        # ARS derived 20/70/10 checks
        needs_ars = by_key[("70% Needs/Fixed Pays", "ARS")]
        self.assertEqual(needs_ars["target_source"], "income_20_70_10")
        self.assertEqual(needs_ars["target"], 700000.0)
        self.assertEqual(needs_ars["actual"], 595000.0)
        self.assertEqual(needs_ars["remaining"], 105000.0)
        self.assertEqual(needs_ars["pct_used"], 85.0)
        self.assertEqual(needs_ars["burn_status"], "watch")

        savings_ars = by_key[("20% Savings & Invest", "ARS")]
        self.assertEqual(savings_ars["target_source"], "income_20_70_10")
        self.assertEqual(savings_ars["target"], 200000.0)
        self.assertEqual(savings_ars["actual"], 100000.0)
        self.assertEqual(savings_ars["remaining"], 100000.0)
        self.assertEqual(savings_ars["pct_used"], 50.0)
        self.assertEqual(savings_ars["burn_status"], "behind")

        leisure_ars = by_key[("10% Leisure & Others", "ARS")]
        self.assertEqual(leisure_ars["target_source"], "income_20_70_10")
        self.assertEqual(leisure_ars["target"], 100000.0)
        self.assertEqual(leisure_ars["actual"], 120000.0)
        self.assertEqual(leisure_ars["remaining"], -20000.0)
        self.assertEqual(leisure_ars["pct_used"], 120.0)
        self.assertEqual(leisure_ars["burn_status"], "over_budget")

        # USD derived check (on_track)
        needs_usd = by_key[("70% Needs/Fixed Pays", "USD")]
        self.assertEqual(needs_usd["target_source"], "income_20_70_10")
        self.assertEqual(needs_usd["target"], 700.0)
        self.assertEqual(needs_usd["actual"], 100.0)
        self.assertEqual(needs_usd["remaining"], 600.0)
        self.assertAlmostEqual(needs_usd["pct_used"], 14.29, places=2)
        self.assertEqual(needs_usd["burn_status"], "on_track")

        # Explicit 'default' target overridden by explicit month ('2026-07') target
        with db.fresh_connection(self.db_path) as conn:
            db.upsert_budget_target(
                conn,
                month="default",
                scope_type="macro_group",
                scope_name="10% Leisure & Others",
                target_amount=150000.0,
                currency="ARS",
            )
            after_default = get_budget_status(conn, month="2026-07")
            default_leisure = next(
                m
                for m in after_default["macro_groups"]
                if m["macro_group"] == "10% Leisure & Others" and m["currency"] == "ARS"
            )
            self.assertEqual(default_leisure["target_source"], "explicit")
            self.assertEqual(default_leisure["target"], 150000.0)
            self.assertEqual(default_leisure["pct_used"], 80.0)
            self.assertEqual(default_leisure["burn_status"], "watch")

            db.upsert_budget_target(
                conn,
                month="2026-07",
                scope_type="macro_group",
                scope_name="10% Leisure & Others",
                target_amount=240000.0,
                currency="ARS",
            )
            after_month = get_budget_status(conn, month="2026-07")
            month_leisure = next(
                m
                for m in after_month["macro_groups"]
                if m["macro_group"] == "10% Leisure & Others" and m["currency"] == "ARS"
            )
            self.assertEqual(month_leisure["target_source"], "explicit")
            self.assertEqual(month_leisure["target"], 240000.0)
            self.assertEqual(month_leisure["remaining"], 120000.0)
            self.assertEqual(month_leisure["pct_used"], 50.0)
            self.assertEqual(month_leisure["burn_status"], "on_track")

    def test_budget_fx_converted_usd_ars_and_graceful_fx_missing(self):
        # 1. Empty fx_rates -> graceful degradation with fx_missing=True
        missing_resp = self.client.get("/api/budget?month=2026-07&convert_to=USD")
        self.assertEqual(missing_resp.status_code, 200)
        missing_body = missing_resp.get_json()
        self.assertTrue(missing_body["fx_missing"])
        self.assertEqual(missing_body["mode"], "native")
        self.assertIsNone(missing_body["fx_applied"])

        # 2. Add FX rate 1000 ARS/USD -> total income = 1000 (ARS->USD) + 1000 (USD) = 2000 USD
        #    70% Needs target = 1400 USD; actual = 595 (ARS->USD) + 100 (USD) = 695 USD
        with db.fresh_connection(self.db_path) as conn:
            db.upsert_fx_rate(conn, as_of_date="2026-07-20", ars_per_usd_mep=1000.0)

        usd_resp = self.client.get("/api/budget?month=2026-07&convert_to=USD")
        self.assertEqual(usd_resp.status_code, 200)
        usd_body = usd_resp.get_json()
        self.assertEqual(usd_body["mode"], "converted")
        self.assertEqual(usd_body["currency"], "USD")
        self.assertFalse(usd_body["fx_missing"])
        self.assertEqual(usd_body["fx_applied"]["rate"], 1000.0)
        self.assertEqual(usd_body["cash_flow"]["totals"]["income"], 2000.0)
        self.assertEqual(usd_body["cash_flow"]["totals"]["expenses"], 915.0)

        usd_needs = next(
            m for m in usd_body["macro_groups"] if m["macro_group"] == "70% Needs/Fixed Pays"
        )
        self.assertEqual(usd_needs["target"], 1400.0)
        self.assertEqual(usd_needs["actual"], 695.0)
        self.assertEqual(usd_needs["remaining"], 705.0)
        self.assertAlmostEqual(usd_needs["pct_used"], 49.64, places=2)
        self.assertEqual(usd_needs["burn_status"], "on_track")

        # 3. convert_to=ARS -> total income = 2,000,000 ARS; 70% Needs target = 1,400,000 ARS; actual = 695,000 ARS
        ars_resp = self.client.get("/api/budget?month=2026-07&convert_to=ARS")
        self.assertEqual(ars_resp.status_code, 200)
        ars_body = ars_resp.get_json()
        self.assertEqual(ars_body["mode"], "converted")
        self.assertEqual(ars_body["currency"], "ARS")
        self.assertEqual(ars_body["cash_flow"]["totals"]["income"], 2000000.0)
        self.assertEqual(ars_body["cash_flow"]["totals"]["expenses"], 915000.0)
        ars_needs = next(
            m for m in ars_body["macro_groups"] if m["macro_group"] == "70% Needs/Fixed Pays"
        )
        self.assertEqual(ars_needs["target"], 1400000.0)
        self.assertEqual(ars_needs["actual"], 695000.0)


class TestINV02Tier2ChatRefundNettingParity(unittest.TestCase):
    """INV-02: Tier 2 answer_chat_query nets refunds against TDC expenses."""

    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp_dir.name) / "chat_refund.db")
        with db.fresh_connection(self.db_path) as conn:
            db.init_db(conn)

        db.write_intake_payload(
            file_name="bbva_leisure_refund.pdf",
            bank="bbva",
            close_date="2026-07-30",
            transactions=[
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-10",
                    "description": "CINEMARK PALERMO",
                    "amount": -20000.0,
                    "currency": "ARS",
                    "category": "Leisure",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                },
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-12",
                    "description": "REINTEGRO CINEMARK",
                    "amount": 5000.0,
                    "currency": "ARS",
                    "category": "Leisure",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "refund",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                },
            ],
            file_id="chat_refund_1",
            db_path=self.db_path,
        )

    def tearDown(self):
        self._tmp_dir.cleanup()

    def test_chat_nets_leisure_refund_20000_minus_5000_equals_15000(self):
        with db.fresh_connection(self.db_path) as conn:
            result = answer_chat_query(conn, "How much did I spend on leisure in July 2026?")

        self.assertIn("ARS 15,000.00", result["reply"])
        self.assertNotIn("20,000.00", result["reply"])
        self.assertNotIn("25,000.00", result["reply"])
        self.assertEqual(result["supporting_data"]["totals"][0]["currency"], "ARS")
        self.assertEqual(result["supporting_data"]["totals"][0]["total"], 15000.0)


class TestBudgetTargetsCrudAndV4Migration(unittest.TestCase, _IsolatedFlaskMixin):
    """budget_targets REST CRUD (200/201/400/404) and v3 -> v4 schema migration."""

    def setUp(self):
        self._setup_isolated_flask()

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_budget_targets_rest_crud_and_validation(self):
        r_empty = self.client.get("/api/budget_targets")
        self.assertEqual(r_empty.status_code, 200)
        self.assertEqual(r_empty.get_json()["targets"], [])

        # POST creates target -> 201
        r_post = self.client.post(
            "/api/budget_targets",
            json={
                "month": "2026-07",
                "scope_type": "category",
                "scope_name": "Supermarket",
                "target_amount": 350000.0,
                "currency": "ARS",
            },
        )
        self.assertEqual(r_post.status_code, 201)
        target = r_post.get_json()["target"]
        target_id = target["id"]
        self.assertEqual(target["target_amount"], 350000.0)

        # PUT updates same target -> 200
        r_put = self.client.put(
            "/api/budget_targets",
            json={
                "month": "2026-07",
                "scope_type": "category",
                "scope_name": "Supermarket",
                "target_amount": 400000.0,
                "currency": "ARS",
            },
        )
        self.assertEqual(r_put.status_code, 200)
        self.assertEqual(r_put.get_json()["target"]["id"], target_id)
        self.assertEqual(r_put.get_json()["target"]["target_amount"], 400000.0)

        # Validation failures -> 400
        for bad in (
            {"scope_type": "invalid", "scope_name": "Supermarket", "target_amount": 100},
            {"scope_type": "category", "scope_name": "", "target_amount": 100},
            {"scope_type": "category", "scope_name": "Supermarket", "target_amount": 0},
            {"scope_type": "category", "scope_name": "Supermarket", "target_amount": -50},
            {"scope_type": "category", "scope_name": "Supermarket", "target_amount": 100, "currency": "EUR"},
            {"month": "2026-13", "scope_type": "category", "scope_name": "Supermarket", "target_amount": 100},
        ):
            self.assertEqual(
                self.client.post("/api/budget_targets", json=bad).status_code,
                400,
                f"Expected 400 for {bad}",
            )

        # DELETE -> 200, repeat DELETE -> 404
        r_del = self.client.delete(f"/api/budget_targets/{target_id}")
        self.assertEqual(r_del.status_code, 200)
        self.assertEqual(r_del.get_json(), {"deleted": True, "id": target_id})
        self.assertEqual(self.client.delete(f"/api/budget_targets/{target_id}").status_code, 404)

    def test_v3_to_v4_migration_preserves_rows_and_creates_budget_targets(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            v3_path = str(Path(tmp_dir) / "legacy_v3.db")
            with db.fresh_connection(v3_path) as conn:
                db._migrate_v0_to_v1(conn)
                db._migrate_v1_to_v2(conn)
                db._migrate_v2_to_v3(conn)
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 3)

                db.upsert_fx_rate(conn, as_of_date="2026-07-01", ars_per_usd_mep=1100.0)
                conn.commit()

                # Run init_db -> upgrades v3 -> SCHEMA_VERSION (>= 4)
                db.init_db(conn)
                self.assertEqual(
                    conn.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION
                )
                self.assertGreaterEqual(db.SCHEMA_VERSION, 4)

                # Existing v3 FX rate preserved
                self.assertEqual(db.get_latest_fx_rate(conn)["ars_per_usd_mep"], 1100.0)

                # budget_targets table exists and supports upsert/list
                saved = db.upsert_budget_target(
                    conn,
                    month="default",
                    scope_type="macro_group",
                    scope_name="70% Needs/Fixed Pays",
                    target_amount=1400000.0,
                    currency="ARS",
                )
                self.assertEqual(saved["target_amount"], 1400000.0)
                self.assertEqual(len(db.list_budget_targets(conn)), 1)


class TestManualTransactionsAndStatementProtection(unittest.TestCase, _IsolatedFlaskMixin):
    """INV-05 & INV-09: Manual cash-flow CRUD, canonical signs, local vectors, and statement protection."""

    def setUp(self):
        self._setup_isolated_flask()
        # Seed a statement-ingested transaction that must NEVER be deleted via /api/manual_transactions
        db.write_intake_payload(
            file_name="bbva_protected.pdf",
            bank="bbva",
            close_date="2026-07-30",
            transactions=[
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-05",
                    "description": "PROTECTED STATEMENT CHARGE",
                    "amount": -15000.0,
                    "currency": "ARS",
                    "category": "Supermarket",
                    "macro_group": "70% Needs/Fixed Pays",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.3] * 384,
                }
            ],
            file_id="protected_stmt_1",
            db_path=self.db_path,
        )
        with db.fresh_connection(self.db_path) as conn:
            self.stmt_txn_id = conn.execute(
                "SELECT id FROM transactions WHERE source_file_id = 'protected_stmt_1'"
            ).fetchone()["id"]

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_manual_transaction_signs_vectors_offline_and_statement_delete_protection(self):
        saved_key = os.environ.pop("GEMINI_API_KEY", None)
        try:
            self.assertNotIn("GEMINI_API_KEY", os.environ)

            # 1. Expense with positive input amount -> persisted negative
            r_exp = self.client.post(
                "/api/manual_transactions",
                json={
                    "date": "2026-07-10",
                    "description": "Cash Rent Payment",
                    "amount": 500000.0,
                    "currency": "ARS",
                    "flow_type": "expense",
                    "category": "Housing/Rent",
                    "account_type": "cash",
                },
            )
            self.assertEqual(r_exp.status_code, 201)
            exp_txn = r_exp.get_json()["transaction"]
            self.assertEqual(exp_txn["source_file_id"], "manual")
            self.assertEqual(exp_txn["amount"], -500000.0)
            self.assertEqual(exp_txn["manual_override"], 1)
            exp_id = exp_txn["id"]

            # 2. Income with negative input amount -> persisted positive
            r_inc = self.client.post(
                "/api/manual_transactions",
                json={
                    "date": "2026-07-01",
                    "description": "Freelance Consulting",
                    "amount": -1200.0,
                    "currency": "USD",
                    "flow_type": "income",
                },
            )
            self.assertEqual(r_inc.status_code, 201)
            inc_txn = r_inc.get_json()["transaction"]
            self.assertEqual(inc_txn["amount"], 1200.0)
            self.assertEqual(inc_txn["flow_type"], "income")

            # 3. Refund with negative input amount -> persisted positive
            r_ref = self.client.post(
                "/api/manual_transactions",
                json={
                    "date": "2026-07-11",
                    "description": "Cash Rebate",
                    "amount": -2500.0,
                    "currency": "ARS",
                    "flow_type": "refund",
                    "category": "Supermarket",
                },
            )
            self.assertEqual(r_ref.status_code, 201)
            self.assertEqual(r_ref.get_json()["transaction"]["amount"], 2500.0)

            # 4. Local 384-dim vector written to transaction_vectors
            with db.fresh_connection(self.db_path) as conn:
                vec = _read_vector(conn, exp_id)
                self.assertIsNotNone(vec)
                self.assertEqual(len(vec), 384)

            # 5. GET /api/manual_transactions lists only manual entries
            r_list = self.client.get("/api/manual_transactions?month=2026-07")
            self.assertEqual(r_list.status_code, 200)
            listed = r_list.get_json()["transactions"]
            self.assertEqual(len(listed), 3)
            self.assertTrue(all(t["source_file_id"] == "manual" for t in listed))

            # 6. Deleting a manual entry returns 200 and removes both txn & vector
            r_del_manual = self.client.delete(f"/api/manual_transactions/{exp_id}")
            self.assertEqual(r_del_manual.status_code, 200)
            self.assertTrue(r_del_manual.get_json()["deleted"])
            with db.fresh_connection(self.db_path) as conn:
                self.assertIsNone(db.get_transaction_by_id(conn, exp_id))
                self.assertIsNone(_read_vector(conn, exp_id))

            # 7. Attempting to delete a statement-ingested txn via /api/manual_transactions returns 404
            #    and leaves the statement row + vector intact (INV-05)
            r_del_stmt = self.client.delete(f"/api/manual_transactions/{self.stmt_txn_id}")
            self.assertEqual(r_del_stmt.status_code, 404)
            with db.fresh_connection(self.db_path) as conn:
                still_there = db.get_transaction_by_id(conn, self.stmt_txn_id)
                self.assertIsNotNone(still_there)
                self.assertEqual(still_there["description"], "PROTECTED STATEMENT CHARGE")
                self.assertIsNotNone(_read_vector(conn, self.stmt_txn_id))
        finally:
            if saved_key is not None:
                os.environ["GEMINI_API_KEY"] = saved_key


class TestUIContractINT003(unittest.TestCase):
    """UI contract check for INT-003 budget, targets, manual entries, scope toggle, and valid JS."""

    def test_index_html_int_003_wiring_and_valid_js(self):
        index_path = REPO_ROOT / "web_app" / "frontend_static" / "index.html"
        html = index_path.read_text(encoding="utf-8")

        for token in (
            "/api/budget",
            "/api/budget_targets",
            "/api/manual_transactions",
            "budgetTargetModal",
            "manualEntryModal",
            "account_scope",
        ):
            self.assertIn(token, html, f"Expected INT-003 UI token '{token}' in index.html")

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
