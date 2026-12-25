"""
tests/intent_evals/test_int_004.py — Independent Intent Verification for INT-004.

Verifies INT-004 (Debt Aggregation, Active Installment Ledger & UVA Loan Monitoring)
and applicable invariants: INV-01, INV-02, INV-04, INV-05, INV-07, INV-09, INV-10, INV-11.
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

from data_analysis.analysis import (
    get_active_installment_ledger,
    get_uva_loan_monitor,
)
from db import db

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


class _IsolatedFlaskMixin:
    """Provides an isolated temp SQLite DB and Flask test_client without touching repo finance.db."""

    def _setup_isolated_flask(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp_dir.name) / "test_int_004.db")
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


class TestINV04UvaLoanMonitorAndLeakage(unittest.TestCase, _IsolatedFlaskMixin):
    """INT-004 Criterion 1: UVA loan indexation, TNA interest, real-terms USD leakage, and uva_missing."""

    def setUp(self):
        self._setup_isolated_flask()

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_uva_loan_indexation_and_real_usd_leakage_alert(self):
        with db.fresh_connection(self.db_path) as conn:
            db.create_debt(
                conn,
                name="Hipotecario UVA",
                lender="BNA",
                debt_type="uva_loan",
                is_uva_indexed=True,
                original_principal=15000.0,
                principal_remaining=10000.0,
                principal_unit="UVA",
                interest_rate_tna=6.0,
                monthly_payment_units=200.0,
                remaining_installments=50,
                start_date="2025-01-15",
            )
            db.upsert_uva_rate(conn, as_of_date="2026-01-15", ars_per_uva=1200.0)
            db.upsert_uva_rate(conn, as_of_date="2026-02-15", ars_per_uva=1320.0)
            db.upsert_fx_rate(conn, as_of_date="2026-01-15", ars_per_usd_mep=1200.0)

            monitor = get_uva_loan_monitor(conn)

        self.assertFalse(monitor["uva_missing"])
        self.assertEqual(len(monitor["loans"]), 1)
        loan = monitor["loans"][0]

        self.assertEqual(loan["baseline_ars_principal"], 12000000.0)
        self.assertEqual(loan["current_ars_principal"], 13200000.0)
        self.assertEqual(loan["ars_indexation_growth"], 1200000.0)
        self.assertEqual(loan["uva_growth_pct"], 10.0)
        self.assertEqual(loan["base_usd_principal"], 10000.0)
        self.assertEqual(loan["current_usd_principal"], 11000.0)
        self.assertEqual(loan["real_usd_change"], 1000.0)
        self.assertEqual(loan["real_usd_change_pct"], 10.0)
        self.assertEqual(loan["mep_growth_pct"], 0.0)
        self.assertIs(loan["uva_leakage_alert"], True)
        self.assertEqual(loan["estimated_next_payment_ars"], 264000.0)
        self.assertEqual(loan["monthly_tna_interest_ars"], 66000.0)

        # Verify identical numbers through GET /api/debt/summary
        resp = self.client.get("/api/debt/summary")
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertFalse(body["uva_missing"])
        api_loan = body["uva_monitor"]["loans"][0]
        for key in (
            "baseline_ars_principal",
            "current_ars_principal",
            "ars_indexation_growth",
            "uva_growth_pct",
            "base_usd_principal",
            "current_usd_principal",
            "real_usd_change",
            "real_usd_change_pct",
            "mep_growth_pct",
            "uva_leakage_alert",
            "estimated_next_payment_ars",
            "monthly_tna_interest_ars",
        ):
            self.assertEqual(api_loan[key], loan[key], f"Mismatch for {key}")

    def test_uva_missing_graceful_flag_when_active_uva_loan_has_no_uva_rates(self):
        with db.fresh_connection(self.db_path) as conn:
            db.create_debt(
                conn,
                name="Auto UVA",
                lender="Santander",
                debt_type="uva_loan",
                is_uva_indexed=True,
                original_principal=5000.0,
                principal_remaining=4000.0,
                principal_unit="UVA",
                interest_rate_tna=8.0,
                monthly_payment_units=100.0,
                remaining_installments=40,
            )

        resp = self.client.get("/api/debt/summary")
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertIs(body["uva_missing"], True)
        self.assertIs(body["uva_monitor"]["uva_missing"], True)
        self.assertIsNone(body["uva_monitor"]["loans"][0]["current_ars_principal"])
        self.assertIs(body["uva_monitor"]["loans"][0]["uva_leakage_alert"], False)


class TestINV07ActiveInstallmentLedger(unittest.TestCase, _IsolatedFlaskMixin):
    """INT-004 Criterion 2: Active installment ledger (latest cycle only) and cash flow freed next month."""

    def setUp(self):
        self._setup_isolated_flask()
        # Older cycle (2026-06-30) for BBVA Visa — must NOT appear in active ledger
        db.write_intake_payload(
            file_name="bbva_visa_2026_06.pdf",
            bank="bbva",
            close_date="2026-06-30",
            transactions=[
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-06-30",
                    "date": "2026-06-05",
                    "description": "ELECTRO HOGAR C.05/06",
                    "normalized_merchant": "ELECTRO HOGAR",
                    "amount": -50000.0,
                    "currency": "ARS",
                    "installment": "05/06",
                    "category": "Other/Uncategorized",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                },
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-06-30",
                    "date": "2026-06-08",
                    "description": "FRAVEGA TV C.02/06",
                    "normalized_merchant": "FRAVEGA TV",
                    "amount": -30000.0,
                    "currency": "ARS",
                    "installment": None,
                    "category": "Other/Uncategorized",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                },
            ],
            file_id="bbva_visa_june",
            db_path=self.db_path,
        )

        # Latest cycle (2026-07-30) for BBVA Visa
        db.write_intake_payload(
            file_name="bbva_visa_2026_07.pdf",
            bank="bbva",
            close_date="2026-07-30",
            transactions=[
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-05",
                    "description": "ELECTRO HOGAR C.06/06",
                    "normalized_merchant": "ELECTRO HOGAR",
                    "amount": -50000.0,
                    "currency": "ARS",
                    "installment": "06/06",
                    "category": "Other/Uncategorized",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                },
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-08",
                    "description": "FRAVEGA TV C.03/06",
                    "normalized_merchant": "FRAVEGA TV",
                    "amount": -30000.0,
                    "currency": "ARS",
                    "installment": None,  # must be parsed from description regex
                    "category": "Other/Uncategorized",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                },
            ],
            file_id="bbva_visa_july",
            db_path=self.db_path,
        )

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_active_installment_ledger_finishing_plan_and_remaining_cuotas(self):
        with db.fresh_connection(self.db_path) as conn:
            ledger = get_active_installment_ledger(conn)

        self.assertEqual(len(ledger["plans"]), 2)
        by_merchant = {p["normalized_merchant"]: p for p in ledger["plans"]}

        p_done = by_merchant["ELECTRO HOGAR"]
        self.assertIs(p_done["finishing_this_cycle"], True)
        self.assertEqual(p_done["current_cuota"], 6)
        self.assertEqual(p_done["total_cuotas"], 6)
        self.assertEqual(p_done["remaining_cuotas"], 0)
        self.assertEqual(p_done["payoff_month"], "2026-07")
        self.assertEqual(p_done["remaining_principal"], 0.0)
        self.assertEqual(ledger["freed_next_month"]["by_currency"]["ARS"], 50000.0)

        p_ongoing = by_merchant["FRAVEGA TV"]
        self.assertIs(p_ongoing["finishing_this_cycle"], False)
        self.assertEqual(p_ongoing["current_cuota"], 3)
        self.assertEqual(p_ongoing["total_cuotas"], 6)
        self.assertEqual(p_ongoing["remaining_cuotas"], 3)
        self.assertEqual(p_ongoing["payoff_month"], "2026-10")
        self.assertEqual(p_ongoing["remaining_principal"], 90000.0)

        # Verify via GET /api/debt/installments
        resp = self.client.get("/api/debt/installments")
        self.assertEqual(resp.status_code, 200)
        api_body = resp.get_json()
        self.assertEqual(len(api_body["plans"]), 2)
        self.assertEqual(api_body["freed_next_month"]["by_currency"]["ARS"], 50000.0)


class TestINV01TotalDebtAggregation(unittest.TestCase, _IsolatedFlaskMixin):
    """INV-01 & INV-07: Total Debt combines latest cards + latest upcoming + standard USD + UVA loans."""

    def setUp(self):
        self._setup_isolated_flask()
        # Older BBVA Visa statement (June) — should be superseded by July for both card balance & upcoming
        db.write_intake_payload(
            file_name="bbva_old.pdf",
            bank="bbva",
            close_date="2026-06-30",
            transactions=[
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-06-30",
                    "date": "2026-06-15",
                    "description": "OLD CYCLE CHARGE",
                    "amount": -999999.0,
                    "currency": "ARS",
                    "category": "Supermarket",
                    "macro_group": "70% Needs/Fixed Pays",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                }
            ],
            upcoming_installments=[
                {"month": "2026-08", "amount": 888888.0, "currency": "ARS", "card_network": "visa"},
            ],
            file_id="bbva_old_june",
            db_path=self.db_path,
        )

        # Latest BBVA Visa statement (July): card balance = 200,000 ARS, upcoming = 150,000 ARS
        db.write_intake_payload(
            file_name="bbva_latest.pdf",
            bank="bbva",
            close_date="2026-07-30",
            transactions=[
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-15",
                    "description": "LATEST CYCLE CHARGE",
                    "amount": -200000.0,
                    "currency": "ARS",
                    "category": "Supermarket",
                    "macro_group": "70% Needs/Fixed Pays",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                }
            ],
            upcoming_installments=[
                {"month": "2026-08", "amount": 100000.0, "currency": "ARS", "card_network": "visa"},
                {"month": "2026-09", "amount": 50000.0, "currency": "ARS", "card_network": "visa"},
            ],
            file_id="bbva_latest_july",
            db_path=self.db_path,
        )

        with db.fresh_connection(self.db_path) as conn:
            # Manual standard USD loan: 500 USD
            db.create_debt(
                conn,
                name="Prestamo Familiar USD",
                lender="Familia",
                debt_type="other",
                is_uva_indexed=False,
                original_principal=1000.0,
                principal_remaining=500.0,
                principal_unit="USD",
                interest_rate_tna=0.0,
            )
            # Manual UVA loan: 1,000 UVA @ 1,200 ARS/UVA = 1,200,000 ARS
            db.create_debt(
                conn,
                name="Prestamo UVA",
                lender="Galicia",
                debt_type="uva_loan",
                is_uva_indexed=True,
                original_principal=2000.0,
                principal_remaining=1000.0,
                principal_unit="UVA",
                interest_rate_tna=5.0,
            )
            db.upsert_uva_rate(conn, as_of_date="2026-07-20", ars_per_uva=1200.0)
            db.upsert_fx_rate(conn, as_of_date="2026-07-20", ars_per_usd_mep=1000.0)

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_total_debt_native_and_fx_converted_plus_invalid_currency_400(self):
        # Native mode: ARS = 200,000 (card) + 150,000 (upcoming) + 1,200,000 (UVA) = 1,550,000; USD = 500
        r_native = self.client.get("/api/debt/summary")
        self.assertEqual(r_native.status_code, 200)
        native = r_native.get_json()
        self.assertEqual(native["mode"], "native")
        self.assertEqual(native["card_balances"]["by_currency"], {"ARS": 200000.0})
        self.assertEqual(native["upcoming_installments"]["by_currency"], {"ARS": 150000.0})
        self.assertEqual(
            native["manual_loans"]["by_currency"], {"ARS": 1200000.0, "USD": 500.0}
        )
        self.assertEqual(
            native["total_debt"]["by_currency"], {"ARS": 1550000.0, "USD": 500.0}
        )

        # Converted to USD @ 1,000 ARS/USD: 1,550 + 500 = 2,050.0 USD
        r_usd = self.client.get("/api/debt/summary?convert_to=USD")
        self.assertEqual(r_usd.status_code, 200)
        usd = r_usd.get_json()
        self.assertEqual(usd["mode"], "converted")
        self.assertEqual(usd["currency"], "USD")
        self.assertEqual(usd["total_debt"]["total"], 2050.0)

        # Converted to ARS @ 1,000 ARS/USD: 1,550,000 + 500,000 = 2,050,000.0 ARS
        r_ars = self.client.get("/api/debt/summary?convert_to=ARS")
        self.assertEqual(r_ars.status_code, 200)
        ars = r_ars.get_json()
        self.assertEqual(ars["mode"], "converted")
        self.assertEqual(ars["currency"], "ARS")
        self.assertEqual(ars["total_debt"]["total"], 2050000.0)

        # Invalid currency -> 400
        for endpoint in (
            "/api/debt/summary?convert_to=EUR",
            "/api/debt/installments?convert_to=EUR",
            "/api/debt/cost?convert_to=EUR",
        ):
            self.assertEqual(self.client.get(endpoint).status_code, 400)


class TestINV02CostOfDebtBreakdown(unittest.TestCase, _IsolatedFlaskMixin):
    """INV-02 & INV-05: Cost of debt nets refunds on financing interest and cites source PDFs."""

    def setUp(self):
        self._setup_isolated_flask()
        db.write_intake_payload(
            file_name="bbva_cost_2026_07.pdf",
            bank="bbva",
            close_date="2026-07-30",
            transactions=[
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-28",
                    "description": "INTERESES FINANCIACION",
                    "amount": -12000.0,
                    "currency": "ARS",
                    "category": "Taxes/Fees",
                    "macro_group": "70% Needs/Fixed Pays",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                },
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-29",
                    "description": "BONIF INTERESES FINANCIACION",
                    "amount": 2000.0,
                    "currency": "ARS",
                    "category": "Taxes/Fees",
                    "macro_group": "70% Needs/Fixed Pays",
                    "flow_type": "refund",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                },
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-30",
                    "description": "IMPUESTO DE SELLOS",
                    "amount": -5000.0,
                    "currency": "ARS",
                    "category": "Taxes/Fees",
                    "macro_group": "70% Needs/Fixed Pays",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                },
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-30",
                    "date": "2026-07-30",
                    "description": "COMISION MANTENIMIENTO DE CUENTA",
                    "amount": -15000.0,
                    "currency": "ARS",
                    "category": "Taxes/Fees",
                    "macro_group": "70% Needs/Fixed Pays",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                },
            ],
            file_id="bbva_cost_1",
            db_path=self.db_path,
        )

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_cost_of_debt_nets_financing_interest_and_cites_sources(self):
        resp = self.client.get("/api/debt/cost?month=2026-07")
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()

        self.assertEqual(body["totals"]["by_currency"], {"ARS": 30000.0})
        by_type = {row["cost_type"]: row["total"] for row in body["by_type"]}
        self.assertEqual(by_type["financing_interest"], 10000.0)
        self.assertEqual(by_type["stamp_tax"], 5000.0)
        self.assertEqual(by_type["card_maintenance"], 15000.0)
        self.assertEqual(body["source_files"], ["bbva_cost_2026_07.pdf"])


class TestManualDebtsPaymentsCrudAndV5Migration(unittest.TestCase, _IsolatedFlaskMixin):
    """Manual debts & payments REST CRUD, atomic decrements, cascade delete, and v4 -> v5 migration."""

    def setUp(self):
        self._setup_isolated_flask()

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_debts_and_payments_rest_crud_decrement_and_cascade(self):
        # Create UVA debt -> 201
        r_create = self.client.post(
            "/api/debts",
            json={
                "name": "Hipotecario UVA",
                "lender": "BBVA",
                "debt_type": "uva_loan",
                "is_uva_indexed": True,
                "original_principal": 10000.0,
                "principal_remaining": 8000.0,
                "principal_unit": "UVA",
                "interest_rate_tna": 5.5,
                "monthly_payment_units": 200.0,
                "remaining_installments": 40,
                "start_date": "2025-06-01",
            },
        )
        self.assertEqual(r_create.status_code, 201)
        debt = r_create.get_json()["debt"]
        debt_id = debt["id"]
        self.assertEqual(debt["principal_remaining"], 8000.0)
        self.assertEqual(debt["remaining_installments"], 40)

        # GET /api/debts -> 200
        r_list = self.client.get("/api/debts")
        self.assertEqual(r_list.status_code, 200)
        self.assertEqual(len(r_list.get_json()["debts"]), 1)

        # PUT & PATCH /api/debts/<id> -> 200
        r_put = self.client.put(f"/api/debts/{debt_id}", json={"interest_rate_tna": 6.0})
        self.assertEqual(r_put.status_code, 200)
        self.assertEqual(r_put.get_json()["debt"]["interest_rate_tna"], 6.0)

        r_patch = self.client.patch(f"/api/debts/{debt_id}", json={"notes": "Updated TNA"})
        self.assertEqual(r_patch.status_code, 200)
        self.assertEqual(r_patch.get_json()["debt"]["notes"], "Updated TNA")

        # Validation failures -> 400 (UVA/unit mismatch, invalid debt_type, negative principal)
        for bad in (
            {
                "name": "Bad UVA",
                "lender": "BBVA",
                "debt_type": "uva_loan",
                "principal_unit": "ARS",
                "original_principal": 1000.0,
            },
            {
                "name": "Bad Indexed",
                "lender": "BBVA",
                "debt_type": "personal_loan",
                "is_uva_indexed": True,
                "principal_unit": "USD",
                "original_principal": 1000.0,
            },
            {
                "name": "Bad Type",
                "lender": "BBVA",
                "debt_type": "mortgage",
                "original_principal": 1000.0,
            },
            {
                "name": "Zero Principal",
                "lender": "BBVA",
                "debt_type": "personal_loan",
                "original_principal": 0,
            },
        ):
            self.assertEqual(
                self.client.post("/api/debts", json=bad).status_code,
                400,
                f"Expected 400 for {bad}",
            )

        # Missing debt -> 404
        self.assertEqual(self.client.patch("/api/debts/99999", json={"notes": "x"}).status_code, 404)
        self.assertEqual(self.client.get("/api/debts/99999/payments").status_code, 404)

        # Payment 1 (decrement_remaining=True) -> atomically decrements principal & installments
        r_pay1 = self.client.post(
            f"/api/debts/{debt_id}/payments",
            json={
                "payment_date": "2026-07-10",
                "amount_units": 200.0,
                "amount_currency": "UVA",
                "principal_reduced_units": 150.0,
                "interest_paid_ars": 60000.0,
                "uva_rate_used": 1300.0,
                "decrement_remaining": True,
            },
        )
        self.assertEqual(r_pay1.status_code, 201)
        p1_body = r_pay1.get_json()
        self.assertEqual(p1_body["debt"]["principal_remaining"], 7850.0)
        self.assertEqual(p1_body["debt"]["remaining_installments"], 39)

        # Payment 2 (decrement_remaining=False) -> records payment without altering remaining balances
        r_pay2 = self.client.post(
            f"/api/debts/{debt_id}/payments",
            json={
                "payment_date": "2026-07-15",
                "amount_units": 200.0,
                "amount_currency": "UVA",
                "principal_reduced_units": 150.0,
                "decrement_remaining": False,
            },
        )
        self.assertEqual(r_pay2.status_code, 201)
        p2_body = r_pay2.get_json()
        self.assertEqual(p2_body["debt"]["principal_remaining"], 7850.0)
        self.assertEqual(p2_body["debt"]["remaining_installments"], 39)

        # GET /api/debts/<id>/payments returns both payments
        r_pays = self.client.get(f"/api/debts/{debt_id}/payments")
        self.assertEqual(r_pays.status_code, 200)
        self.assertEqual(len(r_pays.get_json()["payments"]), 2)

        # DELETE /api/debts/<id> cascades to debt_payments; repeat delete returns 404
        r_del = self.client.delete(f"/api/debts/{debt_id}")
        self.assertEqual(r_del.status_code, 200)
        self.assertTrue(r_del.get_json()["deleted"])
        self.assertEqual(self.client.delete(f"/api/debts/{debt_id}").status_code, 404)

        with db.fresh_connection(self.db_path) as conn:
            remaining_payments = conn.execute(
                "SELECT COUNT(*) FROM debt_payments WHERE debt_id = ?", (debt_id,)
            ).fetchone()[0]
            self.assertEqual(remaining_payments, 0)

    def test_v4_to_v5_migration_preserves_budget_targets_and_creates_debt_tables(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            v4_path = str(Path(tmp_dir) / "legacy_v4.db")
            with db.fresh_connection(v4_path) as conn:
                db._migrate_v0_to_v1(conn)
                db._migrate_v1_to_v2(conn)
                db._migrate_v2_to_v3(conn)
                db._migrate_v3_to_v4(conn)
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 4)

                db.upsert_budget_target(
                    conn,
                    month="default",
                    scope_type="macro_group",
                    scope_name="70% Needs/Fixed Pays",
                    target_amount=900000.0,
                    currency="ARS",
                )
                conn.commit()

                # Run init_db -> upgrades v4 -> SCHEMA_VERSION (>= 5)
                db.init_db(conn)
                self.assertEqual(
                    conn.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION
                )
                self.assertGreaterEqual(db.SCHEMA_VERSION, 5)

                # Existing budget_targets preserved
                targets = db.list_budget_targets(conn)
                self.assertEqual(len(targets), 1)
                self.assertEqual(targets[0]["target_amount"], 900000.0)

                # debts & debt_payments tables created and usable
                created = db.create_debt(
                    conn,
                    name="Test Loan",
                    lender="BBVA",
                    original_principal=500000.0,
                )
                self.assertEqual(len(db.list_debts(conn)), 1)
                pay_res = db.record_debt_payment(
                    conn,
                    created["id"],
                    payment_date="2026-07-01",
                    amount_units=50000.0,
                )
                self.assertIsNotNone(pay_res)


class TestINV09OfflineAndUIContractINT004(unittest.TestCase, _IsolatedFlaskMixin):
    """INV-09: All INT-004 APIs run with GEMINI_API_KEY unset; index.html wires Debt & UVA UI cleanly."""

    def setUp(self):
        self._setup_isolated_flask()

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_all_int_004_apis_run_without_gemini_api_key(self):
        saved_key = os.environ.pop("GEMINI_API_KEY", None)
        try:
            self.assertNotIn("GEMINI_API_KEY", os.environ)
            r_post = self.client.post(
                "/api/debts",
                json={
                    "name": "Offline Loan",
                    "lender": "BNA",
                    "debt_type": "personal_loan",
                    "original_principal": 100000.0,
                    "principal_unit": "ARS",
                },
            )
            self.assertEqual(r_post.status_code, 201)
            debt_id = r_post.get_json()["debt"]["id"]

            self.assertEqual(self.client.get("/api/debts").status_code, 200)
            self.assertEqual(self.client.get("/api/debt/summary").status_code, 200)
            self.assertEqual(self.client.get("/api/debt/installments").status_code, 200)
            self.assertEqual(self.client.get("/api/debt/cost").status_code, 200)
            self.assertEqual(
                self.client.post(
                    f"/api/debts/{debt_id}/payments",
                    json={"payment_date": "2026-07-01", "amount_units": 10000.0},
                ).status_code,
                201,
            )
            self.assertEqual(self.client.get(f"/api/debts/{debt_id}/payments").status_code, 200)
            self.assertEqual(self.client.delete(f"/api/debts/{debt_id}").status_code, 200)
        finally:
            if saved_key is not None:
                os.environ["GEMINI_API_KEY"] = saved_key

    def test_index_html_int_004_wiring_and_valid_js(self):
        index_path = REPO_ROOT / "web_app" / "frontend_static" / "index.html"
        html = index_path.read_text(encoding="utf-8")

        for token in (
            "/api/debt/summary",
            "/api/debts",
            "/payments",
            "debtModal",
            "debtPaymentModal",
            "uva_leakage_alert",
        ):
            self.assertIn(token, html, f"Expected INT-004 UI token '{token}' in index.html")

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
