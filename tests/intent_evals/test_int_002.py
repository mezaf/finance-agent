"""
tests/intent_evals/test_int_002.py — Independent Intent Verification for INT-002.

Verifies INT-002 (Multi-Currency Native Storage, Manual FX Toggle & Accounting Accuracy)
and applicable invariants: INV-01, INV-02, INV-04, INV-06, INV-07, INV-09, INV-10.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from data_analysis.analysis import (
    get_category_sunburst,
    get_installments,
    get_macro_groups,
    get_monthly_expenses,
)
from data_load.orchestrator import IntakeOrchestrator
from db import db

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _assert_sunburst_branchvalues_total(
    test_case: unittest.TestCase, sunburst_data: dict, context: str = ""
) -> None:
    """Assert Plotly branchvalues='total' invariant: every parent equals sum of direct children."""
    ids = sunburst_data["ids"]
    parents = sunburst_data["parents"]
    values = sunburst_data["values"]

    test_case.assertEqual(len(ids), len(parents), f"{context}: ids/parents length mismatch")
    test_case.assertEqual(len(ids), len(values), f"{context}: ids/values length mismatch")
    test_case.assertEqual(len(ids), len(set(ids)), f"{context}: duplicate sunburst IDs")

    id_to_value = dict(zip(ids, values))
    children_sum: dict[str, float] = {}
    for node_id, parent_id, val in zip(ids, parents, values):
        test_case.assertGreater(val, 0.0, f"{context}: non-positive node {node_id}={val}")
        if parent_id:
            test_case.assertIn(
                parent_id, id_to_value, f"{context}: missing parent '{parent_id}' for '{node_id}'"
            )
            children_sum[parent_id] = children_sum.get(parent_id, 0.0) + float(val)

    for parent_id, child_total in children_sum.items():
        test_case.assertAlmostEqual(
            id_to_value[parent_id],
            round(child_total, 2),
            places=2,
            msg=(
                f"{context}: parent '{parent_id}' value {id_to_value[parent_id]} "
                f"!= sum of direct children {child_total}"
            ),
        )


class _IsolatedFlaskMixin:
    """Provides an isolated temp SQLite DB and Flask test_client without touching repo finance.db."""

    def _setup_isolated_flask(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp_dir.name) / "test_int_002.db")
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


class TestINV01MultiCurrencyAndFxConversion(unittest.TestCase, _IsolatedFlaskMixin):
    """INV-01 & INV-04: Native currency separation, on-the-fly FX conversion, and graceful fx_missing."""

    def setUp(self):
        self._setup_isolated_flask()
        # Seed -100,000 ARS (billed installment) and -100 USD (billed installment) in 2026-07
        db.write_intake_payload(
            file_name="bbva_dual_2026_07.pdf",
            bank="bbva",
            close_date="2026-07-30",
            transactions=[
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-10",
                    "description": "CARREFOUR EXPRESS C.01/03",
                    "normalized_merchant": "CARREFOUR EXPRESS",
                    "amount": -100000.0,
                    "currency": "ARS",
                    "installment": "01/03",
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
                    "date": "2026-07-12",
                    "description": "AMAZON WEB SERVICES C.01/02",
                    "normalized_merchant": "AMAZON WEB SERVICES",
                    "amount": -100.0,
                    "currency": "USD",
                    "installment": "01/02",
                    "category": "Streaming",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.2] * 384,
                },
            ],
            upcoming_installments=[
                {"month": "2026-08", "amount": 100000.0, "currency": "ARS", "card_network": "visa"},
                {"month": "2026-08", "amount": 100.0, "currency": "USD", "card_network": "visa"},
            ],
            file_id="dual_2026_07",
            db_path=self.db_path,
        )

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_native_mode_separates_ars_and_usd_across_all_charts_and_api(self):
        with db.fresh_connection(self.db_path) as conn:
            monthly = get_monthly_expenses(conn)
            macro = get_macro_groups(conn)
            sunburst = get_category_sunburst(conn)
            installments = get_installments(conn)

        # Monthly: ARS 100,000.0 and USD 100.0 separated (never 100,100.0)
        self.assertEqual(monthly["mode"], "native")
        self.assertIsNone(monthly["fx_applied"])
        self.assertFalse(monthly["fx_missing"])
        self.assertEqual(monthly["by_currency"]["ARS"], [{"month": "2026-07", "total": 100000.0}])
        self.assertEqual(monthly["by_currency"]["USD"], [{"month": "2026-07", "total": 100.0}])
        self.assertNotIn(100100.0, [row["total"] for row in monthly["data"]])

        # Macro groups: separated by currency
        self.assertEqual(macro["mode"], "native")
        self.assertEqual(
            macro["by_currency"]["ARS"],
            [{"macro_group": "70% Needs/Fixed Pays", "total": 100000.0}],
        )
        self.assertEqual(
            macro["by_currency"]["USD"],
            [{"macro_group": "10% Leisure & Others", "total": 100.0}],
        )

        # Sunburst: separate ARS and USD hierarchies (never summed to 100,100)
        self.assertEqual(sunburst["mode"], "native")
        self.assertIn("ARS", sunburst["by_currency"])
        self.assertIn("USD", sunburst["by_currency"])
        _assert_sunburst_branchvalues_total(self, sunburst["data"], "native combined sunburst")
        _assert_sunburst_branchvalues_total(self, sunburst["by_currency"]["ARS"], "native ARS sunburst")
        _assert_sunburst_branchvalues_total(self, sunburst["by_currency"]["USD"], "native USD sunburst")
        self.assertNotIn(100100.0, sunburst["data"]["values"])

        # Installments: billed + upcoming separated by currency
        self.assertEqual(installments["mode"], "native")
        ars_inst = {(r["month"], r["type"]): r["amount"] for r in installments["by_currency"]["ARS"]}
        usd_inst = {(r["month"], r["type"]): r["amount"] for r in installments["by_currency"]["USD"]}
        self.assertEqual(ars_inst, {("2026-07", "billed"): 100000.0, ("2026-08", "upcoming"): 100000.0})
        self.assertEqual(usd_inst, {("2026-07", "billed"): 100.0, ("2026-08", "upcoming"): 100.0})

        # HTTP GET /api/charts in native mode
        resp = self.client.get("/api/charts")
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertEqual(body["mode"], "native")
        self.assertIsNone(body["fx_applied"])
        self.assertFalse(body["fx_missing"])
        self.assertEqual(
            body["monthly_expenses"]["by_currency"]["ARS"],
            [{"month": "2026-07", "total": 100000.0}],
        )
        self.assertEqual(
            body["monthly_expenses"]["by_currency"]["USD"],
            [{"month": "2026-07", "total": 100.0}],
        )

    def test_convert_to_usd_and_ars_uses_latest_manual_fx_rate(self):
        # Insert an older rate (1250.0) and a newer rate (1000.0) — latest date must win
        with db.fresh_connection(self.db_path) as conn:
            db.upsert_fx_rate(conn, as_of_date="2026-06-01", ars_per_usd_mep=1250.0, note="old")
            db.upsert_fx_rate(conn, as_of_date="2026-07-20", ars_per_usd_mep=1000.0, note="latest")

        # convert_to=USD -> 100,000/1000 + 100 = 200.0 USD
        resp_usd = self.client.get("/api/charts?convert_to=USD")
        self.assertEqual(resp_usd.status_code, 200)
        usd_body = resp_usd.get_json()
        self.assertEqual(usd_body["mode"], "converted")
        self.assertEqual(usd_body["currency"], "USD")
        self.assertFalse(usd_body["fx_missing"])
        self.assertEqual(usd_body["fx_applied"]["rate"], 1000.0)
        self.assertEqual(usd_body["fx_applied"]["as_of_date"], "2026-07-20")
        self.assertEqual(usd_body["fx_applied"]["target_currency"], "USD")
        self.assertEqual(
            usd_body["monthly_expenses"]["data"],
            [{"month": "2026-07", "currency": "USD", "total": 200.0}],
        )
        self.assertEqual(
            sum(row["total"] for row in usd_body["macro_groups"]["data"]),
            200.0,
        )
        _assert_sunburst_branchvalues_total(
            self, usd_body["category_sunburst"]["data"], "converted USD sunburst"
        )
        inst_usd = {
            (r["month"], r["type"]): r["amount"]
            for r in usd_body["installments"]["data"]
        }
        self.assertEqual(inst_usd, {("2026-07", "billed"): 200.0, ("2026-08", "upcoming"): 200.0})

        # convert_to=ARS -> 100,000 + 100*1000 = 200,000.0 ARS
        resp_ars = self.client.get("/api/charts?convert_to=ARS")
        self.assertEqual(resp_ars.status_code, 200)
        ars_body = resp_ars.get_json()
        self.assertEqual(ars_body["mode"], "converted")
        self.assertEqual(ars_body["currency"], "ARS")
        self.assertEqual(ars_body["fx_applied"]["rate"], 1000.0)
        self.assertEqual(ars_body["fx_applied"]["as_of_date"], "2026-07-20")
        self.assertEqual(
            ars_body["monthly_expenses"]["data"],
            [{"month": "2026-07", "currency": "ARS", "total": 200000.0}],
        )
        self.assertEqual(
            sum(row["total"] for row in ars_body["macro_groups"]["data"]),
            200000.0,
        )

    def test_unsupported_convert_to_currency_returns_400(self):
        for endpoint in (
            "/api/charts?convert_to=EUR",
            "/api/summary?convert_to=EUR",
            "/api/analysis?convert_to=EUR",
        ):
            resp = self.client.get(endpoint)
            self.assertEqual(resp.status_code, 400, f"Expected 400 for {endpoint}")
            self.assertIn("error", resp.get_json())

    def test_fx_missing_graceful_degradation_when_no_rates_exist(self):
        # fx_rates table is empty by default
        resp = self.client.get("/api/charts?convert_to=USD")
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertTrue(body["fx_missing"])
        self.assertEqual(body["mode"], "native")
        self.assertIsNone(body["fx_applied"])
        self.assertEqual(
            body["monthly_expenses"]["by_currency"]["ARS"],
            [{"month": "2026-07", "total": 100000.0}],
        )
        self.assertEqual(
            body["monthly_expenses"]["by_currency"]["USD"],
            [{"month": "2026-07", "total": 100.0}],
        )


class TestINV02RefundNetting(unittest.TestCase):
    """INV-02: Refunds offset spend across monthly, macro, and sunburst charts with branchvalues='total'."""

    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp_dir.name) / "inv02.db")
        with db.fresh_connection(self.db_path) as conn:
            db.init_db(conn)

    def tearDown(self):
        self._tmp_dir.cleanup()

    def test_supermarket_refund_nets_50000_minus_10000_to_40000(self):
        db.write_intake_payload(
            file_name="bbva_refunds_2026_07.pdf",
            bank="bbva",
            close_date="2026-07-30",
            transactions=[
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-05",
                    "description": "CARREFOUR EXPRESS",
                    "normalized_merchant": "CARREFOUR EXPRESS",
                    "amount": -30000.0,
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
                    "date": "2026-07-08",
                    "description": "COTO DIGITAL",
                    "normalized_merchant": "COTO DIGITAL",
                    "amount": -20000.0,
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
                    "date": "2026-07-10",
                    "description": "REINTEGRO SUPERMERCADO PROMO",
                    "normalized_merchant": "REINTEGRO SUPERMERCADO PROMO",
                    "amount": 10000.0,
                    "currency": "ARS",
                    "category": "Supermarket",
                    "macro_group": "70% Needs/Fixed Pays",
                    "flow_type": "refund",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                },
            ],
            file_id="refund_1",
            db_path=self.db_path,
        )

        with db.fresh_connection(self.db_path) as conn:
            monthly = get_monthly_expenses(conn)
            macro = get_macro_groups(conn)
            sunburst = get_category_sunburst(conn)

        self.assertEqual(monthly["by_currency"]["ARS"], [{"month": "2026-07", "total": 40000.0}])
        self.assertEqual(
            macro["by_currency"]["ARS"],
            [{"macro_group": "70% Needs/Fixed Pays", "total": 40000.0}],
        )

        # Sunburst Supermarket parent must equal 40,000.0 and equal sum of its leaves
        sb_data = sunburst["data"]
        _assert_sunburst_branchvalues_total(self, sb_data, "refund-netted sunburst")
        id_to_val = dict(zip(sb_data["ids"], sb_data["values"]))
        self.assertEqual(id_to_val["Supermarket"], 40000.0)

    def test_fully_refunded_or_over_refunded_category_never_produces_negative_spend(self):
        db.write_intake_payload(
            file_name="bbva_full_refund.pdf",
            bank="bbva",
            close_date="2026-07-30",
            transactions=[
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-02",
                    "description": "TIENDA REVERSADA",
                    "amount": -15000.0,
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
                    "date": "2026-07-04",
                    "description": "ANULACION TIENDA REVERSADA",
                    "amount": 18000.0,
                    "currency": "ARS",
                    "category": "Leisure",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "refund",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                },
            ],
            file_id="full_refund_1",
            db_path=self.db_path,
        )

        with db.fresh_connection(self.db_path) as conn:
            monthly = get_monthly_expenses(conn)
            macro = get_macro_groups(conn)
            sunburst = get_category_sunburst(conn)

        self.assertEqual(monthly["data"], [])
        self.assertEqual(macro["data"], [])
        self.assertEqual(sunburst["data"]["ids"], [])
        for row in monthly["data"]:
            self.assertGreaterEqual(row["total"], 0.0)


class TestINV07AndINV06UpcomingInstallmentsSnapshotsAndDedup(unittest.TestCase):
    """INV-07 latest-snapshot upcoming_installments per card + INV-06 re-upload dedup."""

    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp_dir.name) / "inv07.db")
        with db.fresh_connection(self.db_path) as conn:
            db.init_db(conn)

    def tearDown(self):
        self._tmp_dir.cleanup()

    def test_latest_snapshot_per_card_drops_stale_projections_and_preserves_other_cards(self):
        # Statement 1: BBVA Visa Jan (close_date='2026-01-30')
        db.write_intake_payload(
            file_name="bbva_visa_jan.pdf",
            bank="bbva",
            close_date="2026-01-30",
            transactions=[
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-01-30",
                    "date": "2026-01-10",
                    "description": "FRAVEGA C.01/04",
                    "amount": -25000.0,
                    "currency": "ARS",
                    "installment": "01/04",
                    "category": "Other/Uncategorized",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                }
            ],
            upcoming_installments=[
                {"month": "2026-02", "amount": 25000.0, "currency": "ARS", "card_network": "visa"},
                {"month": "2026-03", "amount": 25000.0, "currency": "ARS", "card_network": "visa"},
                {"month": "2026-05", "amount": 9999.0, "currency": "ARS", "card_network": "visa"},  # stale Jan-only
            ],
            file_id="bbva_jan",
            db_path=self.db_path,
        )

        # Statement 2: BBVA Visa Feb (close_date='2026-02-28') — supersedes Jan snapshot for BBVA Visa
        db.write_intake_payload(
            file_name="bbva_visa_feb.pdf",
            bank="bbva",
            close_date="2026-02-28",
            transactions=[
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-02-28",
                    "date": "2026-02-10",
                    "description": "FRAVEGA C.02/04",
                    "amount": -25000.0,
                    "currency": "ARS",
                    "installment": "02/04",
                    "category": "Other/Uncategorized",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                }
            ],
            upcoming_installments=[
                {"month": "2026-03", "amount": 40000.0, "currency": "ARS", "card_network": "visa"},
                {"month": "2026-04", "amount": 20000.0, "currency": "ARS", "card_network": "visa"},
            ],
            file_id="bbva_feb",
            db_path=self.db_path,
        )

        # Statement 3: Galicia Mastercard Feb (close_date='2026-02-25') — independent card
        db.write_intake_payload(
            file_name="galicia_master_feb.pdf",
            bank="galicia",
            close_date="2026-02-25",
            transactions=[
                {
                    "account_type": "tdc",
                    "card_network": "mastercard",
                    "close_date": "2026-02-25",
                    "date": "2026-02-12",
                    "description": "GARBARINO C.01/03",
                    "amount": -15000.0,
                    "currency": "ARS",
                    "installment": "01/03",
                    "category": "Other/Uncategorized",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                }
            ],
            upcoming_installments=[
                {"month": "2026-03", "amount": 15000.0, "currency": "ARS", "card_network": "mastercard"},
                {"month": "2026-03", "amount": 50.0, "currency": "USD", "card_network": "mastercard"},
            ],
            file_id="galicia_feb",
            db_path=self.db_path,
        )

        with db.fresh_connection(self.db_path) as conn:
            res = get_installments(conn)

        upcoming_ars = {
            r["month"]: r["amount"]
            for r in res["by_currency"]["ARS"]
            if r["type"] == "upcoming"
        }
        upcoming_usd = {
            r["month"]: r["amount"]
            for r in res["by_currency"]["USD"]
            if r["type"] == "upcoming"
        }

        # 2026-03 ARS = BBVA Feb (40,000) + Galicia Feb (15,000) = 55,000 (NOT 80,000!)
        self.assertEqual(upcoming_ars.get("2026-03"), 55000.0)
        # 2026-04 ARS = BBVA Feb (20,000)
        self.assertEqual(upcoming_ars.get("2026-04"), 20000.0)
        # Stale Jan-only BBVA projections (2026-02 and 2026-05) are dropped
        self.assertNotIn("2026-02", upcoming_ars)
        self.assertNotIn("2026-05", upcoming_ars)
        # Galicia USD snapshot preserved natively
        self.assertEqual(upcoming_usd, {"2026-03": 50.0})

    @patch("data_load.orchestrator.identify_bank")
    @patch("data_load.orchestrator.extract_statement_data")
    def test_reupload_same_statement_new_file_id_creates_zero_duplicate_txns_and_upcoming(
        self, mock_extract, mock_identify
    ):
        mock_identify.return_value = {"file": "bbva_visa_feb.pdf", "bank": "bbva"}
        mock_extract.return_value = {
            "close_date": "2026-02-28",
            "transactions": [
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-02-28",
                    "date": "2026-02-10",
                    "description": "FRAVEGA C.02/04",
                    "amount": -25000.0,
                    "currency": "ARS",
                    "installment": "02/04",
                }
            ],
            "upcoming_installments": [
                {
                    "month": "2026-03",
                    "amount": 40000.0,
                    "currency": "ARS",
                    "statement_close_date": "2026-02-28",
                    "card_network": "visa",
                },
                {
                    "month": "2026-04",
                    "amount": 20000.0,
                    "currency": "ARS",
                    "statement_close_date": "2026-02-28",
                    "card_network": "visa",
                },
            ],
        }

        orch = IntakeOrchestrator()
        first = orch.process_file(
            "bbva_visa_feb.pdf", file_id="upload_uuid_a", db_path=self.db_path
        )
        self.assertEqual(first["status"], "committed")
        self.assertEqual(first["transactions_written"], 1)

        # Re-upload exact same PDF under a brand new file_id
        second = orch.process_file(
            "bbva_visa_feb.pdf", file_id="upload_uuid_b", db_path=self.db_path
        )
        self.assertEqual(second["transactions_written"], 0)

        with db.fresh_connection(self.db_path) as conn:
            txn_count = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
            up_count = conn.execute("SELECT COUNT(*) FROM upcoming_installments").fetchone()[0]
            self.assertEqual(txn_count, 1)
            self.assertEqual(up_count, 2)


class TestFxUvaCrudAndV3Migration(unittest.TestCase, _IsolatedFlaskMixin):
    """FX & UVA REST CRUD endpoints (200/201/400/404) and v2 -> v3 schema migration."""

    def setUp(self):
        self._setup_isolated_flask()

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_fx_rates_rest_crud_and_validation(self):
        # Empty initially
        r_empty = self.client.get("/api/fx_rates")
        self.assertEqual(r_empty.status_code, 200)
        self.assertEqual(r_empty.get_json(), {"rates": [], "latest": None})

        # Create rate -> 201
        r_create = self.client.post(
            "/api/fx_rates",
            json={
                "as_of_date": "2026-07-01",
                "ars_per_usd_mep": 1150.5,
                "ars_per_usd_official": 1050.0,
                "note": "July open",
            },
        )
        self.assertEqual(r_create.status_code, 201)
        body = r_create.get_json()
        self.assertEqual(body["rate"]["as_of_date"], "2026-07-01")
        self.assertEqual(body["rate"]["ars_per_usd_mep"], 1150.5)
        self.assertEqual(body["latest"]["as_of_date"], "2026-07-01")

        # Upsert newer date -> latest updates
        r_newer = self.client.post(
            "/api/fx_rates",
            json={"as_of_date": "2026-07-15", "ars_per_usd_mep": 1200.0},
        )
        self.assertEqual(r_newer.status_code, 201)
        self.assertEqual(r_newer.get_json()["latest"]["ars_per_usd_mep"], 1200.0)

        # Validation failures -> 400
        for bad_payload in (
            {"as_of_date": "2026-02-30", "ars_per_usd_mep": 1200.0},
            {"as_of_date": "not-a-date", "ars_per_usd_mep": 1200.0},
            {"as_of_date": "2026-07-20", "ars_per_usd_mep": 0},
            {"as_of_date": "2026-07-20", "ars_per_usd_mep": -50},
            {"as_of_date": "2026-07-20", "ars_per_usd_mep": 1200.0, "ars_per_usd_official": -1},
            {"as_of_date": "2026-07-20"},
        ):
            bad_resp = self.client.post("/api/fx_rates", json=bad_payload)
            self.assertEqual(bad_resp.status_code, 400, f"Expected 400 for {bad_payload}")

        # Delete -> 200, repeat delete -> 404, bad date -> 400
        r_del = self.client.delete("/api/fx_rates/2026-07-15")
        self.assertEqual(r_del.status_code, 200)
        self.assertTrue(r_del.get_json()["deleted"])
        self.assertEqual(r_del.get_json()["latest"]["as_of_date"], "2026-07-01")

        self.assertEqual(self.client.delete("/api/fx_rates/2026-07-15").status_code, 404)
        self.assertEqual(self.client.delete("/api/fx_rates/bad-date").status_code, 400)

    def test_uva_rates_rest_crud_and_validation(self):
        r_empty = self.client.get("/api/uva_rates")
        self.assertEqual(r_empty.status_code, 200)
        self.assertEqual(r_empty.get_json(), {"rates": [], "latest": None})

        r_create = self.client.post(
            "/api/uva_rates",
            json={"as_of_date": "2026-07-01", "ars_per_uva": 1420.75, "note": "BCRA"},
        )
        self.assertEqual(r_create.status_code, 201)
        self.assertEqual(r_create.get_json()["rate"]["ars_per_uva"], 1420.75)

        for bad_payload in (
            {"as_of_date": "2026-13-01", "ars_per_uva": 1400.0},
            {"as_of_date": "2026-07-02", "ars_per_uva": 0},
            {"as_of_date": "2026-07-02", "ars_per_uva": -10},
            {"as_of_date": "2026-07-02"},
        ):
            self.assertEqual(
                self.client.post("/api/uva_rates", json=bad_payload).status_code,
                400,
                f"Expected 400 for {bad_payload}",
            )

        r_del = self.client.delete("/api/uva_rates/2026-07-01")
        self.assertEqual(r_del.status_code, 200)
        self.assertTrue(r_del.get_json()["deleted"])
        self.assertIsNone(r_del.get_json()["latest"])
        self.assertEqual(self.client.delete("/api/uva_rates/2026-07-01").status_code, 404)
        self.assertEqual(self.client.delete("/api/uva_rates/invalid").status_code, 400)

    def test_v2_to_v3_migration_preserves_rows_and_backfills_upcoming_installments(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            v2_path = str(Path(tmp_dir) / "legacy_v2.db")
            with db.fresh_connection(v2_path) as conn:
                db._migrate_v0_to_v1(conn)
                db._migrate_v1_to_v2(conn)
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 2)

                acct_id = db.get_or_create_account(
                    conn, bank="bbva", account_type="tdc", card_network="visa", currency="ARS"
                )
                txn = {
                    "close_date": "2026-01-30",
                    "date": "2026-01-12",
                    "description": "FRAVEGA C.01/06",
                    "amount": -30000.0,
                }
                conn.execute(
                    """
                    INSERT INTO transactions (
                        source_file_id, file_name, bank, account_type, card_network,
                        account_id, close_date, date, description, normalized_merchant,
                        amount, currency, installment, category, macro_group,
                        flow_type, excluded_from_budget, duplicate_key
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "v2_stmt",
                        "bbva_jan.pdf",
                        "bbva",
                        "tdc",
                        "visa",
                        acct_id,
                        txn["close_date"],
                        txn["date"],
                        txn["description"],
                        "FRAVEGA",
                        txn["amount"],
                        "ARS",
                        "01/06",
                        "Other/Uncategorized",
                        "10% Leisure & Others",
                        "expense",
                        0,
                        db.transaction_duplicate_key(txn),
                    ),
                )
                # Insert two duplicate v2 upcoming_installments rows + one orphan row
                conn.executemany(
                    """
                    INSERT INTO upcoming_installments (source_file_id, file_name, bank, month, amount)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    [
                        ("v2_stmt", "bbva_jan.pdf", "bbva", "2026-02", 30000.0),
                        ("v2_stmt", "bbva_jan.pdf", "bbva", "2026-02", 30000.0),
                        ("orphan_stmt", "galicia_old.pdf", "galicia", "2026-03", 12000.0),
                    ],
                )
                conn.commit()

                # Run init_db -> upgrades v2 -> latest schema (>= v3)
                db.init_db(conn)
                self.assertEqual(
                    conn.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION
                )
                self.assertGreaterEqual(db.SCHEMA_VERSION, 3)

                # Existing transaction preserved
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0], 1)

                # fx_rates & uva_rates tables created and queryable
                self.assertEqual(db.list_fx_rates(conn), [])
                self.assertEqual(db.list_uva_rates(conn), [])

                # upcoming_installments backfilled and deduplicated (2 distinct rows remain)
                up_rows = conn.execute(
                    "SELECT bank, account_id, statement_close_date, month, currency, amount "
                    "FROM upcoming_installments ORDER BY bank ASC"
                ).fetchall()
                self.assertEqual(len(up_rows), 2)
                bbva_row, galicia_row = up_rows[0], up_rows[1]
                self.assertEqual(bbva_row["bank"], "bbva")
                self.assertEqual(bbva_row["account_id"], acct_id)
                self.assertEqual(bbva_row["statement_close_date"], "2026-01-30")
                self.assertEqual(bbva_row["currency"], "ARS")
                self.assertEqual(galicia_row["bank"], "galicia")
                self.assertIsNotNone(galicia_row["account_id"])
                self.assertTrue(bool(galicia_row["statement_close_date"]))
                self.assertEqual(galicia_row["currency"], "ARS")


class TestINV09OfflineAndUIContractINT002(unittest.TestCase, _IsolatedFlaskMixin):
    """INV-09: All INT-002 endpoints run without GEMINI_API_KEY; index.html wires FX/UVA UI cleanly."""

    def setUp(self):
        self._setup_isolated_flask()

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_all_int_002_endpoints_run_without_gemini_api_key(self):
        saved_key = os.environ.pop("GEMINI_API_KEY", None)
        try:
            self.assertNotIn("GEMINI_API_KEY", os.environ)
            self.assertEqual(
                self.client.post(
                    "/api/fx_rates",
                    json={"as_of_date": "2026-07-20", "ars_per_usd_mep": 1100.0},
                ).status_code,
                201,
            )
            self.assertEqual(
                self.client.post(
                    "/api/uva_rates",
                    json={"as_of_date": "2026-07-20", "ars_per_uva": 1450.0},
                ).status_code,
                201,
            )
            self.assertEqual(self.client.get("/api/fx_rates").status_code, 200)
            self.assertEqual(self.client.get("/api/uva_rates").status_code, 200)
            self.assertEqual(self.client.get("/api/charts").status_code, 200)
            self.assertEqual(self.client.get("/api/charts?convert_to=USD").status_code, 200)
            self.assertEqual(self.client.get("/api/charts?convert_to=ARS").status_code, 200)
            self.assertEqual(self.client.get("/api/summary?convert_to=USD").status_code, 200)
            self.assertEqual(self.client.get("/api/analysis?convert_to=USD").status_code, 200)
            self.assertEqual(self.client.delete("/api/fx_rates/2026-07-20").status_code, 200)
            self.assertEqual(self.client.delete("/api/uva_rates/2026-07-20").status_code, 200)
        finally:
            if saved_key is not None:
                os.environ["GEMINI_API_KEY"] = saved_key

    def test_index_html_int_002_fx_uva_ui_wiring_and_valid_js(self):
        index_path = REPO_ROOT / "web_app" / "frontend_static" / "index.html"
        html = index_path.read_text(encoding="utf-8")

        for token in (
            "/api/fx_rates",
            "/api/uva_rates",
            "convert_to",
            "ratesModal",
            "fx_missing",
            "fx_applied",
        ):
            self.assertIn(token, html, f"Expected INT-002 UI token '{token}' in index.html")

        # Validate all inline JS <script> blocks with node --check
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
