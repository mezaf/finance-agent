"""
tests/intent_evals/test_int_005.py — Independent Intent Verification for INT-005.

Verifies INT-005 (Liquid + Investments - Debt Net Worth & Savings Rate) and applicable
invariants: INV-01, INV-04, INV-05, INV-07, INV-09, INV-10, INV-11.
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

from data_analysis.analysis import get_net_worth
from db import db

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


class _IsolatedFlaskMixin:
    """Provides an isolated temp SQLite DB and Flask test_client without touching repo finance.db."""

    def _setup_isolated_flask(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp_dir.name) / "test_int_005.db")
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


class TestINV01NetWorthCalculationAndNegativePreservation(unittest.TestCase, _IsolatedFlaskMixin):
    """INT-005 Criterion 1: Liquid + Investments - Debt in native & FX-converted views + fx_missing."""

    def setUp(self):
        self._setup_isolated_flask()
        with db.fresh_connection(self.db_path) as conn:
            liquid_ars = db.create_account(
                conn,
                name="BBVA Checking ARS",
                bank="bbva",
                account_type="checking",
                currency="ARS",
            )
            liquid_usd = db.create_account(
                conn,
                name="USD Cash Box",
                bank="cash",
                account_type="cash",
                currency="USD",
            )
            invest_usd = db.create_account(
                conn,
                name="Balanz Broker",
                bank="balanz",
                account_type="broker",
                currency="USD",
            )
            # Liquid: 500,000 ARS + 1,000 USD; Investments: 3,000 USD
            db.upsert_balance_snapshot(
                conn,
                account_id=liquid_ars["id"],
                as_of_date="2026-07-31",
                balance=500000.0,
                currency="ARS",
            )
            db.upsert_balance_snapshot(
                conn,
                account_id=liquid_usd["id"],
                as_of_date="2026-07-31",
                balance=1000.0,
                currency="USD",
            )
            db.upsert_balance_snapshot(
                conn,
                account_id=invest_usd["id"],
                as_of_date="2026-07-31",
                balance=3000.0,
                currency="USD",
            )
            # Debt: 500 UVA @ 1,000 ARS/UVA (500,000 ARS) + 500,000 ARS personal loan = 1,000,000 ARS
            db.create_debt(
                conn,
                name="Prestamo UVA",
                lender="BNA",
                debt_type="uva_loan",
                is_uva_indexed=True,
                original_principal=1000.0,
                principal_remaining=500.0,
                principal_unit="UVA",
                interest_rate_tna=6.0,
            )
            db.create_debt(
                conn,
                name="Prestamo Personal ARS",
                lender="BBVA",
                debt_type="personal_loan",
                original_principal=800000.0,
                principal_remaining=500000.0,
                principal_unit="ARS",
                interest_rate_tna=45.0,
            )
            db.upsert_uva_rate(conn, as_of_date="2026-07-31", ars_per_uva=1000.0)

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_liquid_plus_investments_minus_debt_native_and_converted_usd(self):
        with db.fresh_connection(self.db_path) as conn:
            db.upsert_fx_rate(conn, as_of_date="2026-07-31", ars_per_usd_mep=1000.0)
            direct_usd = get_net_worth(conn, convert_to="USD")

        # Direct analytics converted USD: 1,500 + 3,000 - 1,000 = 3,500 USD
        self.assertEqual(direct_usd["mode"], "converted")
        self.assertEqual(direct_usd["currency"], "USD")
        self.assertEqual(direct_usd["fx_applied"]["rate"], 1000.0)
        self.assertEqual(direct_usd["fx_applied"]["as_of_date"], "2026-07-31")
        self.assertEqual(direct_usd["fx_applied"]["target_currency"], "USD")
        self.assertEqual(direct_usd["fx_applied"]["rate_type"], "mep")
        self.assertEqual(direct_usd["liquid_assets"]["total"], 1500.0)
        self.assertEqual(direct_usd["investment_assets"]["total"], 3000.0)
        self.assertEqual(direct_usd["total_assets"]["total"], 4500.0)
        self.assertEqual(direct_usd["total_debt"]["total"], 1000.0)
        self.assertEqual(direct_usd["net_worth"]["total"], 3500.0)

        # HTTP GET /api/net_worth?convert_to=USD
        r_usd = self.client.get("/api/net_worth?convert_to=USD")
        self.assertEqual(r_usd.status_code, 200)
        usd_body = r_usd.get_json()
        self.assertEqual(usd_body["liquid_assets"]["total"], 1500.0)
        self.assertEqual(usd_body["investment_assets"]["total"], 3000.0)
        self.assertEqual(usd_body["total_assets"]["total"], 4500.0)
        self.assertEqual(usd_body["total_debt"]["total"], 1000.0)
        self.assertEqual(usd_body["net_worth"]["total"], 3500.0)
        self.assertEqual(usd_body["fx_applied"]["rate"], 1000.0)
        self.assertEqual(usd_body["fx_applied"]["as_of_date"], "2026-07-31")

        # HTTP GET /api/net_worth?convert_to=ARS: 1,500,000 + 3,000,000 - 1,000,000 = 3,500,000 ARS
        r_ars = self.client.get("/api/net_worth?convert_to=ARS")
        self.assertEqual(r_ars.status_code, 200)
        ars_body = r_ars.get_json()
        self.assertEqual(ars_body["mode"], "converted")
        self.assertEqual(ars_body["currency"], "ARS")
        self.assertEqual(ars_body["liquid_assets"]["total"], 1500000.0)
        self.assertEqual(ars_body["investment_assets"]["total"], 3000000.0)
        self.assertEqual(ars_body["total_assets"]["total"], 4500000.0)
        self.assertEqual(ars_body["total_debt"]["total"], 1000000.0)
        self.assertEqual(ars_body["net_worth"]["total"], 3500000.0)

        # Native mode: separates ARS (-500,000) and USD (+4,000); preserves negative Net Worth!
        r_native = self.client.get("/api/net_worth")
        self.assertEqual(r_native.status_code, 200)
        native = r_native.get_json()
        self.assertEqual(native["mode"], "native")
        self.assertEqual(
            native["liquid_assets"]["by_currency"], {"ARS": 500000.0, "USD": 1000.0}
        )
        self.assertEqual(
            native["investment_assets"]["by_currency"], {"ARS": 0.0, "USD": 3000.0}
        )
        self.assertEqual(
            native["total_assets"]["by_currency"], {"ARS": 500000.0, "USD": 4000.0}
        )
        self.assertEqual(
            native["total_debt"]["by_currency"], {"ARS": 1000000.0, "USD": 0.0}
        )
        self.assertEqual(
            native["net_worth"]["by_currency"], {"ARS": -500000.0, "USD": 4000.0}
        )

        # Unsupported currency & invalid as_of_date -> 400
        self.assertEqual(self.client.get("/api/net_worth?convert_to=EUR").status_code, 400)
        self.assertEqual(
            self.client.get("/api/net_worth?as_of_date=not-a-date").status_code, 400
        )

    def test_fx_missing_graceful_degradation_when_fx_rates_empty(self):
        # No fx_rates rows inserted
        r_missing = self.client.get("/api/net_worth?convert_to=USD")
        self.assertEqual(r_missing.status_code, 200)
        body = r_missing.get_json()
        self.assertIs(body["fx_missing"], True)
        self.assertEqual(body["mode"], "native")
        self.assertIsNone(body["fx_applied"])
        self.assertEqual(
            body["net_worth"]["by_currency"], {"ARS": -500000.0, "USD": 4000.0}
        )

    def test_liability_snapshot_excluded_multi_currency_account_and_tdc_debt_integration(self):
        with db.fresh_connection(self.db_path) as conn:
            # MULTI liquid account holding both ARS & USD snapshots on the same date
            multi = db.create_account(
                conn,
                name="Brubank Multi",
                bank="brubank",
                account_type="savings",
                currency="MULTI",
            )
            db.upsert_balance_snapshot(
                conn, account_id=multi["id"], as_of_date="2026-07-31", balance=100000.0, currency="ARS"
            )
            db.upsert_balance_snapshot(
                conn, account_id=multi["id"], as_of_date="2026-07-31", balance=250.0, currency="USD"
            )

            # Liability TDC account with snapshot -> MUST be excluded from asset totals
            tdc = db.create_account(
                conn,
                name="BBVA Visa",
                bank="bbva",
                account_type="tdc",
                card_network="visa",
                currency="ARS",
            )
            db.upsert_balance_snapshot(
                conn, account_id=tdc["id"], as_of_date="2026-07-31", balance=999999.0, currency="ARS"
            )
            conn.execute("DELETE FROM uva_rates")
            conn.commit()

        # Add TDC statement balance (200,000 ARS) + upcoming installment (150,000 ARS)
        db.write_intake_payload(
            file_name="bbva_visa_july.pdf",
            bank="bbva",
            transactions=[
                {
                    "account_id": tdc["id"],
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-25",
                    "date": "2026-07-10",
                    "description": "SUPERMERCADO COTO",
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
                {"month": "2026-08", "amount": 150000.0, "currency": "ARS", "card_network": "visa"},
            ],
            file_id="bbva_visa_july",
            db_path=self.db_path,
        )

        body = self.client.get("/api/net_worth").get_json()
        # Liquid includes MULTI (100k ARS, 250 USD) + base (500k ARS, 1000 USD), excludes TDC snapshot (999,999)
        self.assertEqual(body["liquid_assets"]["by_currency"], {"ARS": 600000.0, "USD": 1250.0})
        self.assertIs(body["uva_missing"], True)
        # Debt = 200k card + 150k upcoming + 500k personal loan = 850k (UVA loan unvalued without rate)
        self.assertEqual(body["total_debt"]["by_currency"], {"ARS": 850000.0, "USD": 0.0})
        self.assertEqual(body["net_worth"]["by_currency"], {"ARS": -250000.0, "USD": 4250.0})


class TestINV07LatestSnapshotSemanticsAndTimeline(unittest.TestCase, _IsolatedFlaskMixin):
    """INT-005 Criterion 2: Multiple snapshots per month use latest <= month-end, MoM delta & savings_rate."""

    def setUp(self):
        self._setup_isolated_flask()
        with db.fresh_connection(self.db_path) as conn:
            acct = db.create_account(
                conn,
                name="Galicia Caja de Ahorro",
                bank="galicia",
                account_type="savings",
                currency="ARS",
            )
            # Three snapshots within July 2026 (only 2026-07-28 -> 500,000 must count for July)
            db.upsert_balance_snapshot(
                conn, account_id=acct["id"], as_of_date="2026-07-05", balance=999000.0, currency="ARS"
            )
            db.upsert_balance_snapshot(
                conn, account_id=acct["id"], as_of_date="2026-07-15", balance=777000.0, currency="ARS"
            )
            db.upsert_balance_snapshot(
                conn, account_id=acct["id"], as_of_date="2026-07-28", balance=500000.0, currency="ARS"
            )
            # August snapshot -> 650,000 (+150,000 MoM)
            db.upsert_balance_snapshot(
                conn, account_id=acct["id"], as_of_date="2026-08-10", balance=650000.0, currency="ARS"
            )

            # Cash-flow entries for July (60% savings rate) & August (50% savings rate)
            db.create_manual_transaction(
                conn,
                date="2026-07-01",
                description="July Salary",
                amount=1000000.0,
                currency="ARS",
                flow_type="income",
                category="Income",
                macro_group="20% Savings & Invest",
            )
            db.create_manual_transaction(
                conn,
                date="2026-07-10",
                description="July Rent",
                amount=400000.0,
                currency="ARS",
                flow_type="expense",
                category="Housing/Rent",
                macro_group="70% Needs/Fixed Pays",
            )
            db.create_manual_transaction(
                conn,
                date="2026-08-01",
                description="Aug Salary",
                amount=1000000.0,
                currency="ARS",
                flow_type="income",
                category="Income",
                macro_group="20% Savings & Invest",
            )
            db.create_manual_transaction(
                conn,
                date="2026-08-05",
                description="Aug Rent",
                amount=500000.0,
                currency="ARS",
                flow_type="expense",
                category="Housing/Rent",
                macro_group="70% Needs/Fixed Pays",
            )

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_as_of_date_and_monthly_timeline_latest_snapshot_mom_delta_and_savings_rate(self):
        # As of 2026-07-31 -> must use ONLY 2026-07-28 (500,000), ignoring earlier July & August snapshots
        r_july = self.client.get("/api/net_worth?as_of_date=2026-07-31")
        self.assertEqual(r_july.status_code, 200)
        july = r_july.get_json()
        self.assertEqual(july["liquid_assets"]["by_currency"], {"ARS": 500000.0})
        self.assertEqual(july["net_worth"]["by_currency"], {"ARS": 500000.0})
        self.assertEqual(len(july["timeline"]), 1)
        self.assertEqual(july["timeline"][0]["month"], "2026-07")
        self.assertEqual(july["timeline"][0]["net_worth"]["by_currency"], {"ARS": 500000.0})
        self.assertEqual(july["timeline"][0]["savings_rate"], 60.0)

        # Latest overall (2026-08-10) -> timeline has 2026-07 & 2026-08 with MoM delta +150,000 & savings rates
        r_latest = self.client.get("/api/net_worth")
        self.assertEqual(r_latest.status_code, 200)
        latest = r_latest.get_json()
        self.assertEqual(latest["net_worth"]["by_currency"], {"ARS": 650000.0})
        self.assertEqual(len(latest["timeline"]), 2)

        t_jul, t_aug = latest["timeline"][0], latest["timeline"][1]
        self.assertEqual(t_jul["month"], "2026-07")
        self.assertEqual(t_jul["net_worth"]["by_currency"], {"ARS": 500000.0})
        self.assertIsNone(t_jul["delta_vs_prev"])
        self.assertEqual(t_jul["savings_rate"], 60.0)

        self.assertEqual(t_aug["month"], "2026-08")
        self.assertEqual(t_aug["net_worth"]["by_currency"], {"ARS": 650000.0})
        self.assertEqual(t_aug["delta_vs_prev"]["by_currency"], {"ARS": 150000.0})
        self.assertEqual(t_aug["savings_rate"], 50.0)
        self.assertEqual(latest["mom_delta"]["by_currency"], {"ARS": 150000.0})

    def test_mid_month_cutoff_upsert_overwrite_carry_forward_and_converted_uva_timeline(self):
        # Mid-month cutoff picks 2026-07-15 (777,000), ignoring 2026-07-28 (500,000)
        r_mid = self.client.get("/api/net_worth?as_of_date=2026-07-20")
        self.assertEqual(r_mid.status_code, 200)
        self.assertEqual(r_mid.get_json()["liquid_assets"]["by_currency"], {"ARS": 777000.0})

        with db.fresh_connection(self.db_path) as conn:
            galicia_id = db.list_accounts(conn)[0]["id"]
            # Same-day upsert overwrites 2026-07-28 (500k -> 520k), keeping 1 row for that date
            db.upsert_balance_snapshot(
                conn,
                account_id=galicia_id,
                as_of_date="2026-07-28",
                balance=520000.0,
                currency="ARS",
            )
            cnt = conn.execute(
                "SELECT COUNT(*) FROM balance_snapshots WHERE account_id = ? AND as_of_date = '2026-07-28'",
                (galicia_id,),
            ).fetchone()[0]
            self.assertEqual(cnt, 1)

            # Second account with snapshot ONLY in July -> must carry forward into August
            acct_b = db.create_account(
                conn, name="Cash ARS", bank="cash", account_type="cash", currency="ARS"
            )
            db.upsert_balance_snapshot(
                conn,
                account_id=acct_b["id"],
                as_of_date="2026-07-20",
                balance=100000.0,
                currency="ARS",
            )

            # UVA loan whose ARS value grows from July (100k) to August (120k)
            db.create_debt(
                conn,
                name="UVA Timeline Loan",
                lender="BNA",
                debt_type="uva_loan",
                is_uva_indexed=True,
                original_principal=200.0,
                principal_remaining=100.0,
                principal_unit="UVA",
                interest_rate_tna=5.0,
            )
            db.upsert_uva_rate(conn, as_of_date="2026-07-31", ars_per_uva=1000.0)
            db.upsert_uva_rate(conn, as_of_date="2026-08-31", ars_per_uva=1200.0)
            db.upsert_fx_rate(conn, as_of_date="2026-08-31", ars_per_usd_mep=1000.0)

        # Explicit month-end cutoff (2026-08-31):
        # July: assets (520k + 100k = 620k) - debt (100 UVA * 1000 = 100k) = 520k ARS = 520 USD
        # Aug:  assets (650k + 100k = 750k) - debt (100 UVA * 1200 = 120k) = 630k ARS = 630 USD
        # Delta: +110 USD (+21.15%)
        r_eom = self.client.get("/api/net_worth?as_of_date=2026-08-31&convert_to=USD")
        self.assertEqual(r_eom.status_code, 200)
        eom = r_eom.get_json()
        self.assertEqual(len(eom["timeline"]), 2)
        t_jul_eom, t_aug_eom = eom["timeline"]
        self.assertEqual(t_jul_eom["net_worth"]["total"], 520.0)
        self.assertIsNone(t_jul_eom["delta_vs_prev"])
        self.assertEqual(t_aug_eom["net_worth"]["total"], 630.0)
        self.assertEqual(t_aug_eom["delta_vs_prev"]["currency"], "USD")
        self.assertEqual(t_aug_eom["delta_vs_prev"]["amount"], 110.0)
        self.assertEqual(t_aug_eom["delta_vs_prev"]["pct"], 21.15)
        self.assertEqual(eom["mom_delta"], t_aug_eom["delta_vs_prev"])
        self.assertEqual(eom["net_worth"]["total"], t_aug_eom["net_worth"]["total"])

        # Default cutoff (omitted as_of_date -> MAX(snapshot.as_of_date) == 2026-08-10 while
        # uva_rates has a newer entry on 2026-08-31): top-level KPI net_worth and total_debt
        # MUST agree with timeline[-1] in the same response.
        r_conv = self.client.get("/api/net_worth?convert_to=USD")
        self.assertEqual(r_conv.status_code, 200)
        conv = r_conv.get_json()
        t_aug = conv["timeline"][-1]
        self.assertEqual(
            conv["net_worth"]["total"],
            t_aug["net_worth"]["total"],
            (
                f"KPI vs timeline[-1] mismatch for as_of_date={conv['as_of_date']}: "
                f"top-level net_worth={conv['net_worth']['total']} "
                f"(total_debt={conv['total_debt']['total']}, latest_uva={conv['latest_uva']}) vs "
                f"timeline[-1] net_worth={t_aug['net_worth']['total']} "
                f"(total_debt={t_aug['total_debt']['total']}, as_of_date={t_aug['as_of_date']})"
            ),
        )
        self.assertEqual(conv["total_debt"]["total"], t_aug["total_debt"]["total"])
        self.assertEqual(conv["latest_uva"]["as_of_date"], "2026-07-31")
        self.assertEqual(conv["latest_uva"]["ars_per_uva"], 1000.0)
        self.assertEqual(conv["net_worth"]["total"], 650.0)
        self.assertEqual(conv["total_debt"]["total"], 100.0)



class TestAccountsCrudAndAuditProtection(unittest.TestCase, _IsolatedFlaskMixin):
    """INV-05: Accounts CRUD, asset_class inference, illiquid rejection, 409 conflict & deactivation."""

    def setUp(self):
        self._setup_isolated_flask()

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_accounts_crud_inference_illiquid_rejection_conflict_and_deactivation(self):
        # Broker infers asset_class='investment'
        r_broker = self.client.post(
            "/api/accounts",
            json={"name": "IOL Broker", "bank": "iol", "account_type": "broker", "currency": "USD"},
        )
        self.assertEqual(r_broker.status_code, 201)
        broker = r_broker.get_json()["account"]
        self.assertEqual(broker["asset_class"], "investment")

        # Checking infers asset_class='liquid'
        r_chk = self.client.post(
            "/api/accounts",
            json={"name": "BBVA Checking", "bank": "bbva", "account_type": "checking", "currency": "ARS"},
        )
        self.assertEqual(r_chk.status_code, 201)
        chk = r_chk.get_json()["account"]
        self.assertEqual(chk["asset_class"], "liquid")

        # Rejects 'illiquid' asset_class -> 400
        r_illiquid = self.client.post(
            "/api/accounts",
            json={
                "name": "Apartment",
                "bank": "property",
                "account_type": "cash",
                "asset_class": "illiquid",
            },
        )
        self.assertEqual(r_illiquid.status_code, 400)

        # Rejects duplicate account -> 400
        r_dup = self.client.post(
            "/api/accounts",
            json={"name": "IOL Broker", "bank": "iol", "account_type": "broker", "currency": "USD"},
        )
        self.assertEqual(r_dup.status_code, 400)

        # PUT updates account name -> 200
        r_put = self.client.put(f"/api/accounts/{broker['id']}", json={"name": "IOL CEDEARs"})
        self.assertEqual(r_put.status_code, 200)
        self.assertEqual(r_put.get_json()["account"]["name"], "IOL CEDEARs")

        # Unlinked account with snapshot: DELETE succeeds (200) and cascades snapshot deletion
        self.client.post(
            "/api/balance_snapshots",
            json={
                "account_id": broker["id"],
                "as_of_date": "2026-07-31",
                "balance": 1200.0,
                "currency": "USD",
            },
        )
        r_del_ok = self.client.delete(f"/api/accounts/{broker['id']}")
        self.assertEqual(r_del_ok.status_code, 200)
        self.assertEqual(self.client.delete(f"/api/accounts/{broker['id']}").status_code, 404)
        with db.fresh_connection(self.db_path) as conn:
            leftover = conn.execute(
                "SELECT COUNT(*) FROM balance_snapshots WHERE account_id = ?", (broker["id"],)
            ).fetchone()[0]
            self.assertEqual(leftover, 0)

        # Account linked to statement transaction -> DELETE returns 409 Conflict (INV-05)
        db.write_intake_payload(
            file_name="bbva_linked.pdf",
            bank="bbva",
            transactions=[
                {
                    "account_id": chk["id"],
                    "account_type": "checking",
                    "date": "2026-07-01",
                    "description": "SALARY",
                    "amount": 500000.0,
                    "currency": "ARS",
                    "category": "Income",
                    "macro_group": "20% Savings & Invest",
                    "flow_type": "income",
                    "excluded_from_budget": False,
                    "embedding": [0.1] * 384,
                }
            ],
            file_id="linked_stmt_1",
            db_path=self.db_path,
        )
        self.client.post(
            "/api/balance_snapshots",
            json={
                "account_id": chk["id"],
                "as_of_date": "2026-07-31",
                "balance": 250000.0,
                "currency": "ARS",
            },
        )
        # Included in Net Worth while active
        nw_before = self.client.get("/api/net_worth").get_json()
        self.assertEqual(nw_before["liquid_assets"]["by_currency"], {"ARS": 250000.0})

        # DELETE blocked with 409 Conflict
        r_conflict = self.client.delete(f"/api/accounts/{chk['id']}")
        self.assertEqual(r_conflict.status_code, 409)

        # PUT rejects 'illiquid' asset_class -> 400
        r_put_illiquid = self.client.put(
            f"/api/accounts/{chk['id']}", json={"asset_class": "illiquid"}
        )
        self.assertEqual(r_put_illiquid.status_code, 400)

        # PATCH is_active=false deactivates account and excludes it from Net Worth
        r_deact = self.client.patch(f"/api/accounts/{chk['id']}", json={"is_active": False})
        self.assertEqual(r_deact.status_code, 200)
        self.assertEqual(r_deact.get_json()["account"]["is_active"], 0)
        nw_after = self.client.get("/api/net_worth").get_json()
        self.assertEqual(nw_after["liquid_assets"]["by_currency"], {})

        # active_only filtering & invalid flag validation
        active_ids = [a["id"] for a in self.client.get("/api/accounts?active_only=true").get_json()["accounts"]]
        all_ids = [a["id"] for a in self.client.get("/api/accounts?active_only=false").get_json()["accounts"]]
        self.assertNotIn(chk["id"], active_ids)
        self.assertIn(chk["id"], all_ids)
        self.assertEqual(self.client.get("/api/accounts?active_only=maybe").status_code, 400)

    def test_asset_class_inference_all_types_and_upcoming_installments_409(self):
        expected_map = {
            "checking": "liquid",
            "savings": "liquid",
            "wallet": "liquid",
            "cash": "liquid",
            "broker": "investment",
            "crypto": "investment",
            "tdc": "liability",
            "loan": "liability",
        }
        created_ids = {}
        for acct_type, expected_class in expected_map.items():
            res = self.client.post(
                "/api/accounts",
                json={
                    "name": f"Acct {acct_type}",
                    "bank": "testbank",
                    "account_type": acct_type,
                    "currency": "ARS",
                },
            )
            self.assertEqual(res.status_code, 201, f"Failed creating {acct_type}: {res.get_data(as_text=True)}")
            acct = res.get_json()["account"]
            self.assertEqual(acct["asset_class"], expected_class)
            created_ids[acct_type] = acct["id"]

        # Account linked ONLY to upcoming_installments -> DELETE returns 409 Conflict (INV-05)
        db.write_intake_payload(
            file_name="upcoming_only.pdf",
            bank="testbank",
            transactions=[],
            upcoming_installments=[
                {
                    "account_id": created_ids["tdc"],
                    "statement_close_date": "2026-07-25",
                    "month": "2026-08",
                    "amount": 50000.0,
                    "currency": "ARS",
                }
            ],
            file_id="upcoming_only_1",
            db_path=self.db_path,
        )
        self.assertEqual(self.client.delete(f"/api/accounts/{created_ids['tdc']}").status_code, 409)


class TestBalanceSnapshotsSingleAndAtomicBatchCrud(unittest.TestCase, _IsolatedFlaskMixin):
    """Balance snapshots single mode, atomic batch check-in rollback, filtering, and deletion."""

    def setUp(self):
        self._setup_isolated_flask()
        with db.fresh_connection(self.db_path) as conn:
            self.acct1 = db.create_account(
                conn, name="Wallet MP", bank="mercadopago", account_type="wallet", currency="ARS"
            )
            self.acct2 = db.create_account(
                conn, name="Crypto Ledger", bank="ledger", account_type="crypto", currency="USD"
            )

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_single_batch_atomic_rollback_filter_and_delete(self):
        # Single mode -> 201
        r_single = self.client.post(
            "/api/balance_snapshots",
            json={
                "account_id": self.acct1["id"],
                "as_of_date": "2026-07-15",
                "balance": 100000.0,
                "currency": "ARS",
                "note": "Mid-month",
            },
        )
        self.assertEqual(r_single.status_code, 201)
        snap_id = r_single.get_json()["snapshot"]["id"]

        # Batch check-in mode -> 201
        r_batch = self.client.post(
            "/api/balance_snapshots",
            json={
                "as_of_date": "2026-07-31",
                "snapshots": [
                    {"account_id": self.acct1["id"], "balance": 150000.0, "currency": "ARS"},
                    {"account_id": self.acct2["id"], "balance": 2000.0, "currency": "USD"},
                ],
            },
        )
        self.assertEqual(r_batch.status_code, 201)
        self.assertEqual(len(r_batch.get_json()["snapshots"]), 2)

        # Atomic batch rollback: 2nd item references non-existent account -> 404, 0 partial rows written!
        r_bad_batch = self.client.post(
            "/api/balance_snapshots",
            json={
                "as_of_date": "2026-09-01",
                "snapshots": [
                    {"account_id": self.acct1["id"], "balance": 999999.0, "currency": "ARS"},
                    {"account_id": 999999, "balance": 500.0, "currency": "USD"},
                ],
            },
        )
        self.assertEqual(r_bad_batch.status_code, 404)
        with db.fresh_connection(self.db_path) as conn:
            sept_rows = conn.execute(
                "SELECT COUNT(*) FROM balance_snapshots WHERE as_of_date = '2026-09-01'"
            ).fetchone()[0]
            self.assertEqual(sept_rows, 0)

        # Filter GET /api/balance_snapshots?account_id=&month=
        r_filtered = self.client.get(
            f"/api/balance_snapshots?account_id={self.acct1['id']}&month=2026-07"
        )
        self.assertEqual(r_filtered.status_code, 200)
        self.assertEqual(len(r_filtered.get_json()["snapshots"]), 2)

        # DELETE /api/balance_snapshots/<id> -> 200; repeat -> 404
        r_del = self.client.delete(f"/api/balance_snapshots/{snap_id}")
        self.assertEqual(r_del.status_code, 200)
        self.assertTrue(r_del.get_json()["deleted"])
        self.assertEqual(self.client.delete(f"/api/balance_snapshots/{snap_id}").status_code, 404)

    def test_batch_validation_rollback_zero_negative_statement_source_and_query_errors(self):
        # Atomic batch rollback on validation error (bad currency in 2nd row) -> 400, 0 partial rows
        r_bad_curr = self.client.post(
            "/api/balance_snapshots",
            json={
                "as_of_date": "2026-10-01",
                "snapshots": [
                    {"account_id": self.acct1["id"], "balance": 12345.0, "currency": "ARS"},
                    {"account_id": self.acct2["id"], "balance": 500.0, "currency": "EUR"},
                ],
            },
        )
        self.assertEqual(r_bad_curr.status_code, 400)
        # Invalid source in 2nd row -> 400, 0 partial rows
        r_bad_src = self.client.post(
            "/api/balance_snapshots",
            json={
                "as_of_date": "2026-10-01",
                "snapshots": [
                    {"account_id": self.acct1["id"], "balance": 12345.0, "currency": "ARS"},
                    {"account_id": self.acct2["id"], "balance": 500.0, "currency": "USD", "source": "scrape"},
                ],
            },
        )
        self.assertEqual(r_bad_src.status_code, 400)
        with db.fresh_connection(self.db_path) as conn:
            oct_rows = conn.execute(
                "SELECT COUNT(*) FROM balance_snapshots WHERE as_of_date = '2026-10-01'"
            ).fetchone()[0]
            self.assertEqual(oct_rows, 0)

        # Zero, negative (overdraft), and source='statement' snapshots are allowed
        r_edge = self.client.post(
            "/api/balance_snapshots",
            json={
                "as_of_date": "2026-10-15",
                "source": "statement",
                "snapshots": [
                    {"account_id": self.acct1["id"], "balance": -5000.0, "currency": "ARS"},
                    {"account_id": self.acct2["id"], "balance": 0.0, "currency": "USD"},
                ],
            },
        )
        self.assertEqual(r_edge.status_code, 201)
        saved = r_edge.get_json()["snapshots"]
        self.assertEqual({s["source"] for s in saved}, {"statement"})
        self.assertEqual(saved[0]["balance"], -5000.0)
        self.assertEqual(saved[1]["balance"], 0.0)

        # Invalid GET query parameters -> 400
        self.assertEqual(self.client.get("/api/balance_snapshots?limit=abc").status_code, 400)
        self.assertEqual(self.client.get("/api/balance_snapshots?account_id=abc").status_code, 400)
        self.assertEqual(self.client.get("/api/balance_snapshots?month=2026-13").status_code, 400)


class TestV5ToV6Migration(unittest.TestCase):
    """v5 -> v6 migration preserves debts, creates balance_snapshots, sets user_version == SCHEMA_VERSION."""

    def test_v5_to_v6_migration_preserves_debts_and_creates_balance_snapshots(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            v5_path = str(Path(tmp_dir) / "legacy_v5.db")
            with db.fresh_connection(v5_path) as conn:
                db._migrate_v0_to_v1(conn)
                db._migrate_v1_to_v2(conn)
                db._migrate_v2_to_v3(conn)
                db._migrate_v3_to_v4(conn)
                db._migrate_v4_to_v5(conn)
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 5)

                db.create_debt(
                    conn,
                    name="Legacy v5 Debt",
                    lender="BBVA",
                    original_principal=250000.0,
                )
                acct_id = db.get_or_create_account(
                    conn, bank="bbva", account_type="checking", currency="ARS"
                )
                # Simulate a legacy v5 account with a non-canonical asset_class
                conn.execute(
                    "UPDATE accounts SET asset_class = 'illiquid' WHERE id = ?",
                    (acct_id,),
                )
                conn.commit()

                # Run init_db -> upgrades v5 -> SCHEMA_VERSION (>= 6)
                db.init_db(conn)
                self.assertEqual(
                    conn.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION
                )
                self.assertGreaterEqual(db.SCHEMA_VERSION, 6)

                # Repeating init_db on v6 is idempotent
                db.init_db(conn)
                self.assertEqual(
                    conn.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION
                )

                # Invalid asset_class normalized to canonical class ('liquid')
                migrated_acct = db.get_account_by_id(conn, acct_id)
                self.assertEqual(migrated_acct["asset_class"], "liquid")

                # Existing debt preserved
                debts = db.list_debts(conn)
                self.assertEqual(len(debts), 1)
                self.assertEqual(debts[0]["name"], "Legacy v5 Debt")

                # balance_snapshots created and usable
                snap = db.upsert_balance_snapshot(
                    conn,
                    account_id=acct_id,
                    as_of_date="2026-07-31",
                    balance=300000.0,
                    currency="ARS",
                )
                self.assertEqual(snap["balance"], 300000.0)


class TestINV09OfflineAndUIContractINT005(unittest.TestCase, _IsolatedFlaskMixin):
    """INV-09: All INT-005 endpoints run with GEMINI_API_KEY unset; index.html wires Net Worth UI cleanly."""

    def setUp(self):
        self._setup_isolated_flask()

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_all_int_005_endpoints_run_without_gemini_api_key(self):
        saved_key = os.environ.pop("GEMINI_API_KEY", None)
        try:
            self.assertNotIn("GEMINI_API_KEY", os.environ)
            r_acct = self.client.post(
                "/api/accounts",
                json={"name": "Cash USD", "bank": "cash", "account_type": "cash", "currency": "USD"},
            )
            self.assertEqual(r_acct.status_code, 201)
            acct_id = r_acct.get_json()["account"]["id"]

            r_snap = self.client.post(
                "/api/balance_snapshots",
                json={
                    "account_id": acct_id,
                    "as_of_date": "2026-07-31",
                    "balance": 1000.0,
                    "currency": "USD",
                },
            )
            self.assertEqual(r_snap.status_code, 201)
            snap_id = r_snap.get_json()["snapshot"]["id"]

            self.assertEqual(self.client.get("/api/accounts").status_code, 200)
            self.assertEqual(
                self.client.put(f"/api/accounts/{acct_id}", json={"name": "Cash Box USD"}).status_code,
                200,
            )
            self.assertEqual(
                self.client.patch(f"/api/accounts/{acct_id}", json={"is_active": True}).status_code,
                200,
            )
            r_batch = self.client.post(
                "/api/balance_snapshots",
                json={
                    "as_of_date": "2026-08-31",
                    "snapshots": [
                        {"account_id": acct_id, "balance": 1100.0, "currency": "USD"},
                    ],
                },
            )
            self.assertEqual(r_batch.status_code, 201)
            self.assertEqual(self.client.get("/api/balance_snapshots").status_code, 200)
            self.assertEqual(self.client.get("/api/net_worth").status_code, 200)
            self.assertEqual(self.client.delete(f"/api/balance_snapshots/{snap_id}").status_code, 200)
            self.assertEqual(self.client.delete(f"/api/accounts/{acct_id}").status_code, 200)
        finally:
            if saved_key is not None:
                os.environ["GEMINI_API_KEY"] = saved_key

    def test_index_html_int_005_wiring_and_valid_js(self):
        index_path = REPO_ROOT / "web_app" / "frontend_static" / "index.html"
        html = index_path.read_text(encoding="utf-8")

        for token in (
            "/api/net_worth",
            "/api/accounts",
            "/api/balance_snapshots",
            "accountModal",
            "checkinModal",
            "netWorthTimelineChart",
        ):
            self.assertIn(token, html, f"Expected INT-005 UI token '{token}' in index.html")

        # INV-11: Plotly CDN primary + fallback URLs must all pin exact version 2.35.2
        plotly_urls = re.findall(r"https://[^\s'\"]+plotly[^\s'\"]*", html, re.I)
        self.assertGreaterEqual(len(plotly_urls), 3)
        for url in plotly_urls:
            self.assertIn("2.35.2", url, f"Expected Plotly CDN pin 2.35.2 in '{url}'")

        # Regression check: openAccountModal() clears stale #accountFormFeedback state
        modal_match = re.search(
            r"function\s+openAccountModal\s*\(\)\s*\{(.*?)\n\s*\}",
            html,
            re.S,
        )
        self.assertIsNotNone(modal_match, "openAccountModal() function not found in index.html")
        modal_body = modal_match.group(1)
        for token in (
            "accountFormFeedback",
            "clearTimeout(feedbackEl._hideTimer)",
            "feedbackEl.textContent = ''",
            "feedbackEl.classList.remove('visible', 'error')",
        ):
            self.assertIn(token, modal_body, f"Expected '{token}' inside openAccountModal()")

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
