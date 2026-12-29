"""
tests/intent_evals/test_int_008.py — Independent Intent Verification for INT-008.

Verifies INT-008 (Investments & Two-Tier Wealth Portfolio) and applicable invariants:
INV-01, INV-04, INV-05, INV-06, INV-07, INV-08, INV-09, INV-10, INV-11.

All tests run against isolated temp SQLite DBs (never the repo finance.db).
"""

from __future__ import annotations

import importlib
import os
import re
import socket
import sqlite3
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from data_analysis.analysis import get_cash_flow_summary
from db import db

from .frontend_helpers import assert_frontend_js_valid

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DELTA = 0.05


class _IsolatedFlaskMixin:
    """Isolated temp SQLite DB + Flask test_client (no repo finance.db, no Gemini key)."""

    def _setup_isolated_flask(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp_dir.name) / "test_int_008.db")
        self._orig_db_path = db.DB_PATH
        self._orig_env_db_path = os.environ.get("FINANCE_DB_PATH")
        self._env_patch = mock.patch.dict(os.environ, {}, clear=False)
        self._env_patch.start()
        os.environ.pop("GEMINI_API_KEY", None)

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
        self._env_patch.stop()
        self._tmp_dir.cleanup()

    # ---- helpers -------------------------------------------------------
    def _seed_fx_uva(self, mep: float = 1200.0, uva: float = 1200.0) -> None:
        with db.fresh_connection(self.db_path) as conn:
            db.upsert_fx_rate(conn, as_of_date="2026-01-15", ars_per_usd_mep=mep)
            db.upsert_uva_rate(conn, as_of_date="2026-01-15", ars_per_uva=uva)

    def _create_uva_mortgage(self) -> int:
        with db.fresh_connection(self.db_path) as conn:
            debt = db.create_debt(
                conn,
                name="Hipotecario UVA",
                lender="BNA",
                debt_type="uva_loan",
                is_uva_indexed=True,
                original_principal=100000.0,
                principal_remaining=100000.0,
                principal_unit="UVA",
                interest_rate_tna=6.0,
                monthly_payment_units=200.0,
                remaining_installments=50,
                start_date="2025-01-15",
            )
        return int(debt["id"])

    def _post_inv(self, **fields) -> dict:
        res = self.client.post("/api/investments", json=fields)
        self.assertEqual(res.status_code, 201, res.get_json())
        return res.get_json()["investment"]

    def _get_inv(self, inv_id: int) -> dict:
        with db.fresh_connection(self.db_path) as conn:
            row = db.get_investment_by_id(conn, inv_id)
        self.assertIsNotNone(row)
        return row

    def _seed_txn(
        self,
        *,
        file_id: str = "inv_f1",
        date_str: str = "2026-07-10",
        amount: float = -500.0,
        currency: str = "USD",
        description: str = "TRANSFER BROKER",
    ) -> int:
        db.write_intake_payload(
            file_name=f"{file_id}.pdf",
            bank="bbva",
            transactions=[
                {
                    "account_type": "tdc",
                    "card_network": "visa",
                    "close_date": "2026-07-25",
                    "date": date_str,
                    "description": description,
                    "normalized_merchant": "BROKER",
                    "amount": amount,
                    "currency": currency,
                    "category": "Other/Uncategorized",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "expense",
                    "excluded_from_budget": False,
                    "manual_override": 0,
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

    def _get_txn(self, txn_id: int) -> dict:
        with db.fresh_connection(self.db_path) as conn:
            row = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
        return dict(row)

    def _event_count(self) -> int:
        with db.fresh_connection(self.db_path) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM investment_events").fetchone()[0])

    def _macro_actual(self, macro: str, currency: str, month: str = "2026-07") -> float:
        body = self.client.get(f"/api/budget?month={month}").get_json()
        for row in body["macro_groups"]:
            if row["macro_group"] == macro and row["currency"] == currency:
                return float(row["actual"])
        return 0.0

    def _expenses_total(self, month: str = "2026-07") -> float:
        with db.fresh_connection(self.db_path) as conn:
            cf = get_cash_flow_summary(conn, month=month)
        total = 0.0
        for entry in cf.get("monthly", []):
            total += float(entry.get("expenses") or 0.0)
        return total


def _by_curr(summary: dict) -> dict:
    return summary["by_currency"]


class TestPortfolioMathAndFx(unittest.TestCase, _IsolatedFlaskMixin):
    """INT-008 Criterion 1 / INV-01 / INV-04: exact multi-vehicle metrics, native + FX."""

    def setUp(self):
        self._setup_isolated_flask()
        self._seed_fx_uva(mep=1200.0, uva=1200.0)
        debt_id = self._create_uva_mortgage()
        self.aapl = self._post_inv(
            name="AAPL", vehicle_type="stock", currency="USD", ticker="AAPL",
            quantity=10, cost_basis=1000, current_value=1200, as_of_date="2026-01-20",
        )
        self.ggal = self._post_inv(
            name="GGAL CEDEAR", vehicle_type="stock", currency="ARS", ticker="GGAL",
            quantity=100, cost_basis=500000, current_value=650000, as_of_date="2026-01-20",
        )
        self.on_usd = self._post_inv(
            name="YPF ON", vehicle_type="bond", currency="USD", quantity=5000,
            coupon_rate_pct=8.0, coupon_frequency="semiannual",
            cost_basis=4800, current_value=5000, maturity_date="2030-01-01",
            as_of_date="2026-01-20",
        )
        self.lecap = self._post_inv(
            name="LECAP", vehicle_type="bond", currency="ARS", quantity=1000000,
            coupon_rate_pct=40.0, coupon_frequency="annual",
            cost_basis=950000, current_value=1000000, maturity_date="2030-01-01",
            as_of_date="2026-01-20",
        )
        self.ret = self._post_inv(
            name="Offshore Retirement", vehicle_type="retirement", currency="USD",
            jurisdiction="offshore", cost_basis=20000, current_value=25000,
            recurring_target_amount=500, recurring_frequency="monthly",
            annual_fee_pct=1.5, as_of_date="2026-01-20",
        )
        self.house = self._post_inv(
            name="House", vehicle_type="real_estate", currency="USD",
            cost_basis=150000, current_value=185000, linked_debt_id=debt_id,
            as_of_date="2026-01-20",
        )
        # Realized coupon on the USD ON (does not change cost/value).
        res = self.client.post(
            f"/api/investments/{self.on_usd['id']}/events",
            json={"event_date": "2026-01-10", "event_type": "dividend_coupon", "amount": 100},
        )
        self.assertEqual(res.status_code, 201, res.get_json())

    def tearDown(self):
        self._teardown_isolated_flask()

    def _holding(self, summary: dict, name: str) -> dict:
        return next(h for h in summary["holdings"] if h["name"] == name)

    def test_defaults_and_tiers_inferred(self):
        self.assertEqual(self.ret["liquidity_tier"], "long_term_locked")
        self.assertEqual(self.house["liquidity_tier"], "illiquid_equity")
        self.assertEqual(self.aapl["liquidity_tier"], "market_liquid")
        self.assertEqual(self.ret["jurisdiction"], "offshore")

    def test_native_exact_metrics(self):
        s = self.client.get("/api/investments/summary?month=2026-01").get_json()
        self.assertEqual(s["mode"], "native")
        self.assertEqual(s["scope"], "total")

        aapl = self._holding(s, "AAPL")
        self.assertEqual(
            (aapl["cost_basis"], aapl["current_value"], aapl["unrealized_pnl"]),
            (1000.0, 1200.0, 200.0),
        )
        self.assertEqual(aapl["unrealized_pnl_pct"], 20.0)

        ggal = self._holding(s, "GGAL CEDEAR")
        self.assertEqual(ggal["currency"], "ARS")
        self.assertEqual(
            (ggal["cost_basis"], ggal["current_value"], ggal["unrealized_pnl"]),
            (500000.0, 650000.0, 150000.0),
        )

        on = self._holding(s, "YPF ON")
        self.assertEqual(on["unrealized_pnl"], 200.0)
        self.assertEqual(on["realized_yield_total"], 100.0)
        self.assertEqual(on["total_return"], 300.0)  # INV-04: P&L + realized yield
        self.assertEqual(on["cost_basis"], 4800.0)  # contributed basis untouched by coupon
        self.assertEqual(on["estimated_annual_passive_income"], 400.0)

        lecap = self._holding(s, "LECAP")
        self.assertEqual(lecap["unrealized_pnl"], 50000.0)
        self.assertEqual(lecap["estimated_annual_passive_income"], 400000.0)
        self.assertEqual(lecap["realized_yield_total"], 0.0)

        ret = self._holding(s, "Offshore Retirement")
        self.assertEqual(ret["unrealized_pnl"], 5000.0)
        self.assertEqual(ret["jurisdiction"], "offshore")
        self.assertEqual(ret["recurring_target_amount"], 500.0)
        self.assertEqual(ret["annual_fee_pct"], 1.5)
        self.assertEqual(ret["estimated_annual_fee"], 375.0)
        self.assertIs(ret["fee_drag_alert"], True)
        self.assertEqual(ret["estimated_annual_passive_income"], 0.0)

        house = self._holding(s, "House")
        self.assertEqual(house["unrealized_pnl"], 35000.0)
        self.assertEqual(house["net_equity"], 85000.0)
        self.assertEqual(house["net_value"], 85000.0)
        self.assertEqual(house["equity_pct"], 45.95)
        self.assertEqual(house["ltv_pct"], 54.05)
        self.assertEqual(house["linked_debt_in_holding_currency"], 100000.0)
        self.assertEqual(house["linked_debt"]["native_amount"], 120000000.0)
        self.assertEqual(house["linked_debt"]["native_currency"], "ARS")
        self.assertIs(house["linked_debt"]["is_uva_indexed"], True)

        # Portfolio aggregates (net of linked mortgage, no cross-currency summing, INV-01)
        self.assertEqual(_by_curr(s["portfolio_net_value"]), {"ARS": 1650000.0, "USD": 116200.0})
        self.assertEqual(_by_curr(s["cost_basis"]), {"ARS": 1450000.0, "USD": 175800.0})
        self.assertEqual(_by_curr(s["unrealized_pnl"]), {"ARS": 200000.0, "USD": 40400.0})
        self.assertEqual(_by_curr(s["realized_yield_total"])["USD"], 100.0)
        self.assertEqual(_by_curr(s["estimated_annual_passive_income"]), {"ARS": 400000.0, "USD": 400.0})

        # Vehicle / liquidity / jurisdiction splits
        self.assertEqual(s["by_vehicle"]["stock"]["by_currency"], {"ARS": 650000.0, "USD": 1200.0})
        self.assertEqual(s["by_vehicle"]["bond"]["by_currency"], {"ARS": 1000000.0, "USD": 5000.0})
        self.assertEqual(s["by_vehicle"]["retirement"]["by_currency"], {"USD": 25000.0})
        self.assertEqual(s["by_vehicle"]["real_estate"]["by_currency"], {"USD": 85000.0})
        self.assertEqual(s["by_liquidity"]["market_liquid"]["by_currency"], {"ARS": 1650000.0, "USD": 6200.0})
        self.assertEqual(s["by_liquidity"]["long_term_locked"]["by_currency"], {"USD": 25000.0})
        self.assertEqual(s["by_liquidity"]["illiquid_equity"]["by_currency"], {"USD": 85000.0})
        self.assertEqual(s["by_jurisdiction"]["offshore"]["by_currency"], {"USD": 25000.0})
        self.assertEqual(s["by_jurisdiction"]["onshore"]["by_currency"], {"ARS": 1650000.0, "USD": 91200.0})
        self.assertEqual(set(s["by_currency"].keys()), {"ARS", "USD"})

        # Ongoing retirement plan
        plans = s["ongoing_plans"]
        self.assertEqual(plans["total_plans"], 1)
        self.assertEqual(plans["scheduled_by_currency"], {"USD": 500.0})
        self.assertEqual(plans["plans"][0]["recurring_frequency"], "monthly")

    def test_fx_converted_usd_and_ars(self):
        usd = self.client.get("/api/investments/summary?month=2026-01&convert_to=USD").get_json()
        self.assertEqual(usd["mode"], "converted")
        self.assertIs(usd["fx_missing"], False)
        self.assertEqual(usd["fx_applied"]["rate"], 1200.0)
        # 116,200 + 1,650,000 / 1,200
        self.assertAlmostEqual(usd["portfolio_net_value"]["total"], 117575.0, delta=DELTA)
        self.assertAlmostEqual(usd["cost_basis"]["total"], 177008.33, delta=DELTA)
        self.assertAlmostEqual(usd["unrealized_pnl"]["total"], 40400.0 + 200000.0 / 1200.0, delta=DELTA)
        ggal = self._holding(usd, "GGAL CEDEAR")
        self.assertAlmostEqual(ggal["converted_current_value"], 541.67, delta=DELTA)
        house = self._holding(usd, "House")
        self.assertEqual(house["converted_net_value"], 85000.0)

        ars = self.client.get("/api/investments/summary?month=2026-01&convert_to=ARS").get_json()
        self.assertEqual(ars["currency"], "ARS")
        self.assertAlmostEqual(ars["portfolio_net_value"]["total"], 117575.0 * 1200.0, delta=1.0)

    def test_invalid_scope_and_currency_400(self):
        self.assertEqual(self.client.get("/api/investments/summary?scope=bogus").status_code, 400)
        self.assertEqual(self.client.get("/api/investments/summary?convert_to=EUR").status_code, 400)

    def test_liquid_scope_summary_excludes_locked_and_real_estate(self):
        s = self.client.get("/api/investments/summary?month=2026-01&scope=liquid").get_json()
        names = {h["name"] for h in s["holdings"]}
        self.assertEqual(names, {"AAPL", "GGAL CEDEAR", "YPF ON", "LECAP"})
        self.assertEqual(_by_curr(s["portfolio_net_value"]), {"ARS": 1650000.0, "USD": 6200.0})


class TestFxMissingFallback(unittest.TestCase, _IsolatedFlaskMixin):
    """INV-01/INV-07: no MEP rate -> graceful native fallback with fx_missing flag."""

    def setUp(self):
        self._setup_isolated_flask()

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_fx_missing_keeps_native_values(self):
        self._post_inv(name="AAPL", vehicle_type="stock", currency="USD",
                       cost_basis=1000, current_value=1200, as_of_date="2026-01-20")
        self._post_inv(name="GGAL", vehicle_type="stock", currency="ARS",
                       cost_basis=500000, current_value=650000, as_of_date="2026-01-20")
        res = self.client.get("/api/investments/summary?month=2026-01&convert_to=USD")
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertIs(body["fx_missing"], True)
        self.assertIsNone(body["fx_applied"])
        self.assertEqual(body["mode"], "native")
        self.assertEqual(_by_curr(body["portfolio_net_value"]), {"ARS": 650000.0, "USD": 1200.0})

        nw = self.client.get("/api/net_worth?convert_to=USD&as_of_date=2026-01-31")
        self.assertEqual(nw.status_code, 200)
        self.assertIs(nw.get_json()["fx_missing"], True)


class TestTwoTierNetWorth(unittest.TestCase, _IsolatedFlaskMixin):
    """INT-008 Criterion 2 / INV-07: House 185k linked to UVA mortgage; total vs liquid scope."""

    def setUp(self):
        self._setup_isolated_flask()
        self._seed_fx_uva(mep=1200.0, uva=1200.0)
        debt_id = self._create_uva_mortgage()
        self._post_inv(
            name="House", vehicle_type="real_estate", currency="USD",
            cost_basis=150000, current_value=185000, linked_debt_id=debt_id,
            as_of_date="2026-01-20",
        )
        self._post_inv(
            name="Offshore Retirement", vehicle_type="retirement", currency="USD",
            jurisdiction="offshore", cost_basis=20000, current_value=25000,
            as_of_date="2026-01-20",
        )
        self._post_inv(
            name="AAPL", vehicle_type="stock", currency="USD",
            cost_basis=1000, current_value=1200, as_of_date="2026-01-20",
        )

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_home_equity_bridge_exact(self):
        s = self.client.get("/api/investments/summary?month=2026-01").get_json()
        house = next(h for h in s["holdings"] if h["name"] == "House")
        self.assertEqual(house["net_equity"], 85000.0)
        self.assertEqual(house["equity_pct"], 45.95)
        self.assertEqual(house["ltv_pct"], 54.05)
        self.assertEqual(s["linked_mortgage_debt"]["by_currency"], {"ARS": 120000000.0})

    def test_total_scope_includes_house_retirement_mortgage(self):
        body = self.client.get(
            "/api/net_worth?scope=total&as_of_date=2026-01-31&convert_to=USD"
        ).get_json()
        self.assertEqual(body["scope"], "total")
        self.assertAlmostEqual(body["total_assets"]["total"], 211200.0, delta=DELTA)
        self.assertAlmostEqual(body["total_debt"]["total"], 100000.0, delta=DELTA)
        self.assertAlmostEqual(body["net_worth"]["total"], 111200.0, delta=DELTA)
        tiers = body["wealth_tiers"]
        self.assertEqual(tiers["real_estate_gross"]["by_currency"], {"USD": 185000.0})
        self.assertEqual(tiers["retirement_locked"]["by_currency"], {"USD": 25000.0})
        self.assertEqual(tiers["market_investments"]["by_currency"], {"USD": 1200.0})
        self.assertEqual(tiers["real_estate_linked_debt"]["by_currency"], {"USD": 100000.0})
        self.assertAlmostEqual(tiers["real_estate_net_equity"]["total"], 85000.0, delta=DELTA)

    def test_total_scope_native_nets_the_mortgage_in_the_house_currency(self):
        """INT-005 c3: at the MEP rate shown in the response."""
        body = self.client.get("/api/net_worth?scope=total&as_of_date=2026-01-31").get_json()
        self.assertEqual(body["mode"], "native")
        self.assertEqual(body["net_worth"]["by_currency"]["USD"], 111200.0)
        self.assertEqual(body["net_worth"]["by_currency"].get("ARS", 0.0), 0.0)
        self.assertEqual(body["mortgage_fx"]["rate"], 1200.0)

    def test_default_scope_is_total(self):
        a = self.client.get("/api/net_worth?as_of_date=2026-01-31&convert_to=USD").get_json()
        b = self.client.get("/api/net_worth?scope=total&as_of_date=2026-01-31&convert_to=USD").get_json()
        self.assertEqual(a["net_worth"], b["net_worth"])
        self.assertEqual(a["scope"], "total")

    def test_liquid_scope_excludes_house_retirement_mortgage(self):
        body = self.client.get(
            "/api/net_worth?scope=liquid&as_of_date=2026-01-31&convert_to=USD"
        ).get_json()
        self.assertEqual(body["scope"], "liquid")
        self.assertAlmostEqual(body["net_worth"]["total"], 1200.0, delta=DELTA)
        self.assertAlmostEqual(body["total_debt"]["total"], 0.0, delta=DELTA)
        self.assertAlmostEqual(body["real_estate_assets"]["total"], 0.0, delta=DELTA)
        # Non-mortgage debt is still deducted in liquid scope.
        with db.fresh_connection(self.db_path) as conn:
            db.create_debt(
                conn, name="Personal Loan", lender="BBVA", debt_type="personal_loan",
                original_principal=300000.0, principal_remaining=240000.0,
                principal_unit="ARS", interest_rate_tna=50.0,
                monthly_payment_units=30000.0, remaining_installments=8,
                start_date="2026-01-01",
            )
        body = self.client.get(
            "/api/net_worth?scope=liquid&as_of_date=2026-01-31&convert_to=USD"
        ).get_json()
        self.assertAlmostEqual(body["total_debt"]["total"], 200.0, delta=DELTA)
        self.assertAlmostEqual(body["net_worth"]["total"], 1000.0, delta=DELTA)

    def test_invalid_scope_400(self):
        self.assertEqual(self.client.get("/api/net_worth?scope=illiquid").status_code, 400)
        self.assertEqual(self.client.get("/api/net_worth?scope=").status_code, 200)

    def test_post_accounts_still_rejects_illiquid_asset_class(self):
        res = self.client.post(
            "/api/accounts",
            json={"name": "Casa", "bank": "manual", "account_type": "account",
                  "asset_class": "illiquid", "currency": "USD"},
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("asset_class", res.get_json()["error"].lower())
        with db.fresh_connection(self.db_path) as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM accounts WHERE asset_class='illiquid'").fetchone()[0],
                0,
            )

    def test_linked_account_balance_snapshot_not_double_counted(self):
        with db.fresh_connection(self.db_path) as conn:
            acct = db.create_account(
                conn, name="Broker Cuenta", bank="iol", account_type="account",
                asset_class="investment", currency="USD",
            )
            db.upsert_balance_snapshot(
                conn, account_id=int(acct["id"]), as_of_date="2026-01-20",
                balance=5000.0, currency="USD",
            )
        # Unlinked: snapshot counts as investment asset.
        before = self.client.get("/api/net_worth?scope=liquid&as_of_date=2026-01-31").get_json()
        self.assertEqual(before["investment_assets"]["by_currency"]["USD"], 6200.0)
        # Link holding to that account -> counted once (holding value only).
        self._post_inv(
            name="Broker Holding", vehicle_type="stock", currency="USD",
            account_id=int(acct["id"]), cost_basis=5000, current_value=5200,
            as_of_date="2026-01-20",
        )
        after = self.client.get("/api/net_worth?scope=liquid&as_of_date=2026-01-31").get_json()
        self.assertEqual(after["investment_assets"]["by_currency"]["USD"], 1200.0 + 5200.0)
        total = self.client.get("/api/net_worth?scope=total&as_of_date=2026-01-31").get_json()
        self.assertEqual(total["investment_assets"]["by_currency"]["USD"], 1200.0 + 5200.0 + 25000.0)

    def test_latest_valuation_on_or_before_cutoff(self):
        """INV-07: net worth at an earlier cutoff uses the earlier valuation."""
        aapl = next(
            i for i in self.client.get("/api/investments").get_json()["investments"]
            if i["name"] == "AAPL"
        )
        res = self.client.post(
            f"/api/investments/{aapl['id']}/events",
            json={"event_date": "2026-03-10", "event_type": "valuation", "amount": 1500},
        )
        self.assertEqual(res.status_code, 201, res.get_json())
        early = self.client.get("/api/net_worth?scope=liquid&as_of_date=2026-02-15").get_json()
        late = self.client.get("/api/net_worth?scope=liquid&as_of_date=2026-03-31").get_json()
        self.assertEqual(early["net_worth"]["by_currency"]["USD"], 1200.0)
        self.assertEqual(late["net_worth"]["by_currency"]["USD"], 1500.0)

    def test_ui_response_shapes_present(self):
        s = self.client.get("/api/investments/summary?month=2026-01").get_json()
        for key in (
            "portfolio_net_value", "by_vehicle", "by_liquidity", "by_jurisdiction",
            "by_currency", "ongoing_plans", "holdings", "recent_events", "scope",
            "month", "mode", "fx_missing", "cost_basis", "unrealized_pnl",
            "realized_yield_total", "estimated_annual_passive_income", "total_return",
        ):
            self.assertIn(key, s, f"/api/investments/summary missing '{key}'")
        for key in ("plans", "funded_count", "total_plans", "scheduled_by_currency",
                    "funded_by_currency", "budget_20_pct"):
            self.assertIn(key, s["ongoing_plans"])
        for scope in ("total", "liquid"):
            n = self.client.get(f"/api/net_worth?scope={scope}&as_of_date=2026-01-31").get_json()
            for key in ("wealth_tiers", "scope", "net_worth", "total_assets", "total_debt",
                        "timeline", "investment_assets", "real_estate_assets"):
                self.assertIn(key, n, f"/api/net_worth?scope={scope} missing '{key}'")
            for tier in ("liquid_cash", "market_investments", "retirement_locked",
                         "real_estate_gross", "real_estate_linked_debt", "real_estate_net_equity"):
                self.assertIn(tier, n["wealth_tiers"])
                self.assertIn("by_currency", n["wealth_tiers"][tier])


class TestTriageInvestmentLink(unittest.TestCase, _IsolatedFlaskMixin):
    """INT-008 Criterion 3 / INV-06 / INV-01: Triage link, 20% budget credit, no expense inflation."""

    def setUp(self):
        self._setup_isolated_flask()
        self.inv = self._post_inv(
            name="ETF", vehicle_type="stock", currency="USD", quantity=10,
            cost_basis=1000, current_value=1200, as_of_date="2026-06-01",
        )
        self.txn_id = self._seed_txn()

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_link_sets_flags_updates_holding_idempotently_and_credits_budget_once(self):
        res = self.client.patch(
            f"/api/transactions/{self.txn_id}", json={"investment_id": self.inv["id"]}
        )
        self.assertEqual(res.status_code, 200, res.get_json())
        txn = res.get_json()["transaction"]
        self.assertEqual(txn["manual_override"], 1)
        self.assertEqual(txn["flow_type"], "investment_move")
        self.assertEqual(txn["macro_group"], "20% Savings & Invest")
        self.assertEqual(txn["category"], "Investment")
        self.assertEqual(res.get_json()["investment_event"]["amount"], 500.0)

        # Leaves the uncategorized triage queue.
        queue = self.client.get("/api/transactions?uncategorized=true").get_json()
        self.assertNotIn(self.txn_id, [t["id"] for t in queue])

        holding = self._get_inv(self.inv["id"])
        self.assertEqual(holding["cost_basis"], 1500.0)
        self.assertEqual(holding["current_value"], 1700.0)
        self.assertEqual(self._event_count(), 2)  # initial valuation + 1 linked contribution

        # Idempotent repeat (INV-06).
        for _ in range(2):
            again = self.client.patch(
                f"/api/transactions/{self.txn_id}", json={"investment_id": self.inv["id"]}
            )
            self.assertEqual(again.status_code, 200)
        holding = self._get_inv(self.inv["id"])
        self.assertEqual(holding["cost_basis"], 1500.0)
        self.assertEqual(holding["current_value"], 1700.0)
        self.assertEqual(self._event_count(), 2)

        # 20% budget credited exactly once; expenses untouched.
        self.assertEqual(self._macro_actual("20% Savings & Invest", "USD"), 500.0)
        self.assertEqual(self._expenses_total(), 0.0)

    def test_unlink_reverses_holding_and_budget(self):
        self.client.patch(f"/api/transactions/{self.txn_id}", json={"investment_id": self.inv["id"]})
        res = self.client.patch(f"/api/transactions/{self.txn_id}", json={"investment_id": None})
        self.assertEqual(res.status_code, 200, res.get_json())
        holding = self._get_inv(self.inv["id"])
        self.assertEqual(holding["cost_basis"], 1000.0)
        self.assertEqual(holding["current_value"], 1200.0)
        self.assertEqual(self._event_count(), 1)

    def test_standalone_contribution_credits_20_pct_without_inflating_expenses(self):
        res = self.client.post(
            f"/api/investments/{self.inv['id']}/events",
            json={"event_date": "2026-07-12", "event_type": "contribution", "amount": 300},
        )
        self.assertEqual(res.status_code, 201, res.get_json())
        self.assertEqual(self._macro_actual("20% Savings & Invest", "USD"), 300.0)
        # Only the still-unlinked -500 bank debit counts as expense; the event adds none.
        self.assertEqual(self._expenses_total(), 500.0)

        # Linked (500) + standalone (300): linked event is not double counted.
        self.client.patch(f"/api/transactions/{self.txn_id}", json={"investment_id": self.inv["id"]})
        self.assertEqual(self._macro_actual("20% Savings & Invest", "USD"), 800.0)
        self.assertEqual(self._expenses_total(), 0.0)

    def test_currency_mismatch_400_full_rollback(self):
        ars = self._post_inv(
            name="CEDEAR", vehicle_type="stock", currency="ARS",
            cost_basis=1000, current_value=1000, as_of_date="2026-06-01",
        )
        events_before = self._event_count()
        before_txn = self._get_txn(self.txn_id)
        res = self.client.patch(f"/api/transactions/{self.txn_id}", json={"investment_id": ars["id"]})
        self.assertEqual(res.status_code, 400, res.get_json())
        self.assertIn("currency", res.get_json()["error"].lower())
        after_txn = self._get_txn(self.txn_id)
        for key in ("manual_override", "flow_type", "macro_group", "category"):
            self.assertEqual(after_txn[key], before_txn[key], f"{key} changed after failed link")
        self.assertEqual(self._event_count(), events_before)
        h = self._get_inv(ars["id"])
        self.assertEqual((h["cost_basis"], h["current_value"]), (1000.0, 1000.0))

    def test_missing_investment_404_full_rollback(self):
        before_txn = self._get_txn(self.txn_id)
        events_before = self._event_count()
        res = self.client.patch(f"/api/transactions/{self.txn_id}", json={"investment_id": 99999})
        self.assertEqual(res.status_code, 404, res.get_json())
        after_txn = self._get_txn(self.txn_id)
        for key in ("manual_override", "flow_type", "macro_group", "category"):
            self.assertEqual(after_txn[key], before_txn[key])
        self.assertEqual(self._event_count(), events_before)

    def test_missing_transaction_404(self):
        res = self.client.patch("/api/transactions/99999", json={"investment_id": self.inv["id"]})
        self.assertEqual(res.status_code, 404)

    def test_event_currency_mismatch_400(self):
        res = self.client.post(
            f"/api/investments/{self.inv['id']}/events",
            json={"event_date": "2026-07-12", "event_type": "contribution",
                  "amount": 100, "currency": "ARS"},
        )
        self.assertEqual(res.status_code, 400)
        self.assertEqual(self._get_inv(self.inv["id"])["cost_basis"], 1000.0)


class TestCheckinAndLeakage(unittest.TestCase, _IsolatedFlaskMixin):
    """INT-008 Criterion 4: atomic check-in, leakage signals, offline operation."""

    def setUp(self):
        self._setup_isolated_flask()

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_checkin_success_updates_all_holdings(self):
        a = self._post_inv(name="A", vehicle_type="stock", currency="USD",
                           cost_basis=100, current_value=100, as_of_date="2026-01-01")
        b = self._post_inv(name="B", vehicle_type="stock", currency="ARS",
                           cost_basis=100, current_value=100, as_of_date="2026-01-01")
        res = self.client.post("/api/investments/checkin", json={
            "as_of_date": "2026-02-01",
            "valuations": [
                {"investment_id": a["id"], "current_value": 150},
                {"investment_id": b["id"], "current_value": 90},
            ],
        })
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertEqual(len(res.get_json()["valuations"]), 2)
        self.assertEqual(self._get_inv(a["id"])["current_value"], 150.0)
        self.assertEqual(self._get_inv(b["id"])["current_value"], 90.0)

    def test_checkin_rollback_on_missing_investment_404(self):
        a = self._post_inv(name="A", vehicle_type="stock", currency="USD",
                           cost_basis=100, current_value=100, as_of_date="2026-01-01")
        events_before = self._event_count()
        res = self.client.post("/api/investments/checkin", json={
            "as_of_date": "2026-02-01",
            "valuations": [
                {"investment_id": a["id"], "current_value": 999},
                {"investment_id": 424242, "current_value": 1},
            ],
        })
        self.assertEqual(res.status_code, 404, res.get_json())
        self.assertEqual(self._get_inv(a["id"])["current_value"], 100.0)
        self.assertEqual(self._event_count(), events_before)

    def test_checkin_rollback_on_invalid_value_400(self):
        a = self._post_inv(name="A", vehicle_type="stock", currency="USD",
                           cost_basis=100, current_value=100, as_of_date="2026-01-01")
        events_before = self._event_count()
        res = self.client.post("/api/investments/checkin", json={
            "as_of_date": "2026-02-01",
            "valuations": [
                {"investment_id": a["id"], "current_value": 999},
                {"investment_id": a["id"], "current_value": -5},
            ],
        })
        self.assertEqual(res.status_code, 400, res.get_json())
        self.assertEqual(self._get_inv(a["id"])["current_value"], 100.0)
        self.assertEqual(self._event_count(), events_before)
        for bad in ({}, {"as_of_date": "2026-02-01", "valuations": []},
                    {"as_of_date": "bad", "valuations": [{"investment_id": a["id"], "current_value": 1}]}):
            self.assertEqual(self.client.post("/api/investments/checkin", json=bad).status_code, 400)

    def test_leakage_investment_fee_drag_and_bond_maturity(self):
        today = date.today()
        hi_fee = self._post_inv(name="Pricey Fund", vehicle_type="retirement", currency="USD",
                                jurisdiction="offshore", cost_basis=10000, current_value=12000,
                                annual_fee_pct=1.5)
        self._post_inv(name="Cheap ETF", vehicle_type="stock", currency="USD",
                       cost_basis=1000, current_value=1000, annual_fee_pct=1.25)
        soon = self._post_inv(name="ON Soon", vehicle_type="bond", currency="USD",
                              cost_basis=1000, current_value=1000,
                              maturity_date=(today + timedelta(days=30)).isoformat())
        today_bond = self._post_inv(name="ON Today", vehicle_type="bond", currency="USD",
                                    cost_basis=1000, current_value=1000,
                                    maturity_date=today.isoformat())
        self._post_inv(name="ON Far", vehicle_type="bond", currency="USD",
                       cost_basis=1000, current_value=1000,
                       maturity_date=(today + timedelta(days=90)).isoformat())
        self._post_inv(name="ON Past", vehicle_type="bond", currency="USD",
                       cost_basis=1000, current_value=1000,
                       maturity_date=(today - timedelta(days=5)).isoformat())

        res = self.client.get("/api/leakage")
        self.assertEqual(res.status_code, 200)
        alerts = res.get_json()["alerts"]
        sig = lambda a: a.get("signal_type") or a.get("type")  # noqa: E731

        fee = [a for a in alerts if sig(a) == "investment_fee_drag"]
        self.assertEqual(len(fee), 1, "only >1.25% annual_fee_pct emits investment_fee_drag")
        self.assertEqual(fee[0]["evidence"]["investment_id"], hi_fee["id"])
        self.assertEqual(fee[0]["annualized_impact"], 180.0)
        self.assertEqual(fee[0]["monthly_impact"], 15.0)

        mats = [a for a in alerts if sig(a) == "bond_maturity_upcoming"]
        self.assertEqual(
            sorted(a["evidence"]["investment_id"] for a in mats),
            sorted([soon["id"], today_bond["id"]]),
        )
        for a in mats:
            self.assertEqual(a["monthly_impact"], 0.0)
            self.assertEqual(a["annualized_impact"], 0.0)
            self.assertTrue(0 <= a["evidence"]["days_to_maturity"] <= 60)

    def test_full_flow_runs_offline_without_gemini_key(self):
        self.assertIsNone(os.environ.get("GEMINI_API_KEY"))

        def _blocked(*_args, **_kwargs):
            raise AssertionError("INV-09: unexpected network access")

        with mock.patch.object(socket.socket, "connect", _blocked), \
                mock.patch.object(socket, "create_connection", _blocked):
            inv = self._post_inv(name="ETF", vehicle_type="stock", currency="USD",
                                 cost_basis=100, current_value=120)
            txn_id = self._seed_txn(amount=-50.0)
            routes = [
                ("get", "/api/investments"),
                ("get", "/api/investments/summary"),
                ("get", "/api/investments/events"),
                ("get", "/api/net_worth?scope=liquid"),
                ("get", "/api/net_worth?scope=total"),
                ("get", "/api/leakage"),
                ("get", "/api/budget"),
            ]
            for method, url in routes:
                self.assertEqual(getattr(self.client, method)(url).status_code, 200, url)
            self.assertEqual(
                self.client.post("/api/investments/checkin", json={
                    "as_of_date": "2026-02-01",
                    "valuations": [{"investment_id": inv["id"], "current_value": 130}],
                }).status_code, 200)
            self.assertEqual(
                self.client.patch(f"/api/transactions/{txn_id}",
                                  json={"investment_id": inv["id"]}).status_code, 200)
            self.assertEqual(self.client.delete(f"/api/investments/{inv['id']}").status_code, 200)


class TestInvestmentCrudValidation(unittest.TestCase, _IsolatedFlaskMixin):
    def setUp(self):
        self._setup_isolated_flask()

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_crud_lifecycle_and_validation(self):
        inv = self._post_inv(name="ETF", vehicle_type="stock", currency="USD",
                             cost_basis=100, current_value=100)
        listed = self.client.get("/api/investments").get_json()["investments"]
        self.assertEqual([i["id"] for i in listed], [inv["id"]])
        self.assertEqual(
            self.client.get("/api/investments?vehicle_type=bond").get_json()["investments"], [])
        res = self.client.patch(f"/api/investments/{inv['id']}", json={"notes": "hello"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["investment"]["notes"], "hello")
        self.assertEqual(self.client.patch("/api/investments/9999", json={"notes": "x"}).status_code, 404)

        for bad in (
            {"name": "x", "vehicle_type": "crypto"},
            {"name": "x", "vehicle_type": "stock", "currency": "EUR"},
            {"name": "x", "vehicle_type": "stock", "jurisdiction": "mars"},
            {"name": "x", "vehicle_type": "stock", "cost_basis": -1},
            {"name": "x", "vehicle_type": "stock", "liquidity_tier": "nope"},
            {"name": "", "vehicle_type": "stock"},
            {"vehicle_type": "stock"},
        ):
            self.assertEqual(self.client.post("/api/investments", json=bad).status_code, 400, bad)
        self.assertEqual(
            self.client.post("/api/investments",
                             json={"name": "x", "vehicle_type": "real_estate",
                                   "linked_debt_id": 4242}).status_code, 404)

        self.assertEqual(self.client.delete(f"/api/investments/{inv['id']}").status_code, 200)
        self.assertEqual(self.client.delete(f"/api/investments/{inv['id']}").status_code, 404)

    def test_event_delete_reverses_contribution(self):
        inv = self._post_inv(name="ETF", vehicle_type="stock", currency="USD",
                             cost_basis=100, current_value=100)
        ev = self.client.post(f"/api/investments/{inv['id']}/events", json={
            "event_date": "2026-02-01", "event_type": "contribution", "amount": 50,
        }).get_json()["event"]
        self.assertEqual(self._get_inv(inv["id"])["cost_basis"], 150.0)
        self.assertEqual(self.client.delete(f"/api/investments/events/{ev['id']}").status_code, 200)
        h = self._get_inv(inv["id"])
        self.assertEqual((h["cost_basis"], h["current_value"]), (100.0, 100.0))
        self.assertEqual(self.client.delete(f"/api/investments/events/{ev['id']}").status_code, 404)


class TestMigrationV7ToV8(unittest.TestCase):
    """INT-008 Criterion 4: v7 -> v8 preserves rows; user_version == 8; no mutation of accounts CHECK."""

    def test_v7_to_v8_migration_preserves_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "mig.db")
            with db.fresh_connection(path) as conn:
                db.init_db(conn)
                acct = db.create_account(
                    conn, name="Cash", bank="bbva", account_type="savings",
                    asset_class="liquid", currency="ARS",
                )
                db.upsert_balance_snapshot(
                    conn, account_id=int(acct["id"]), as_of_date="2026-01-20",
                    balance=1234.0, currency="ARS",
                )
                db.create_debt(
                    conn, name="Loan", lender="BBVA", debt_type="personal_loan",
                    original_principal=1000.0, principal_remaining=800.0,
                    principal_unit="ARS", interest_rate_tna=40.0,
                    monthly_payment_units=100.0, remaining_installments=8,
                    start_date="2026-01-01",
                )
                db.upsert_fx_rate(conn, as_of_date="2026-01-15", ars_per_usd_mep=1000.0)
            db.write_intake_payload(
                file_name="m.pdf", bank="bbva", file_id="m1", db_path=path,
                transactions=[{
                    "account_type": "tdc", "card_network": "visa", "close_date": "2026-01-25",
                    "date": "2026-01-10", "description": "KEEP ME", "normalized_merchant": "KEEP",
                    "amount": -10.0, "currency": "ARS", "category": "Other/Uncategorized",
                    "macro_group": "10% Leisure & Others", "flow_type": "expense",
                    "excluded_from_budget": False, "embedding": [0.1] * 384,
                }],
            )

            tbls = ("accounts", "balance_snapshots", "debts", "transactions", "fx_rates")
            with db.fresh_connection(path) as conn:
                counts_before = {
                    t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tbls
                }
            self.assertTrue(all(v >= 1 for v in counts_before.values()), counts_before)

            # Simulate a v7 database: no investments tables, user_version = 7.
            raw = sqlite3.connect(path)
            raw.execute("DROP TABLE IF EXISTS investment_events")
            raw.execute("DROP TABLE IF EXISTS investments")
            raw.execute("PRAGMA user_version = 7")
            raw.commit()
            raw.close()

            with db.fresh_connection(path) as conn:
                db.init_db(conn)
                self.assertGreaterEqual(db.SCHEMA_VERSION, 8)
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION)
                tables = {
                    r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
                }
                self.assertTrue({"investments", "investment_events"} <= tables)
                for t in tbls:
                    self.assertEqual(
                        conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0],
                        counts_before[t],
                        f"{t} rows changed by v7->v8 migration",
                    )
                # accounts.asset_class CHECK unchanged
                sql = conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='accounts'"
                ).fetchone()[0]
                self.assertNotIn("illiquid", sql)
                with self.assertRaises(ValueError):
                    db.create_account(
                        conn, name="Casa", bank="manual", account_type="account",
                        asset_class="illiquid", currency="USD",
                    )
                # idempotent re-init
                db.init_db(conn)
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION)
                created = db.create_investment(
                    conn, name="ETF", vehicle_type="stock", currency="USD",
                    cost_basis=1.0, current_value=1.0,
                )
                self.assertEqual(created["name"], "ETF")


class TestInvestmentsUiContract(unittest.TestCase, _IsolatedFlaskMixin):
    """INT-008 UI contract: modules, tabs, modals, handlers, Plotly pin, DOM integrity."""

    def setUp(self):
        self._setup_isolated_flask()

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_frontend_contract(self):
        bundle, js_checked = assert_frontend_js_valid(self, REPO_ROOT)
        html = bundle["html"]
        all_js = bundle["all_js"] if "all_js" in bundle else bundle["js_text"]

        js_names = sorted(p.name for p in bundle["js_files"].keys())
        self.assertEqual(
            js_names,
            ["app.js", "assistant.js", "charts.js", "debt_networth.js",
             "home.js", "investments.js", "leakage.js", "state.js", "triage.js"],
        )
        self.assertGreaterEqual(js_checked, 8)
        for route in ("/", "/styles.css", *(f"/js/{n}" for n in js_names)):
            res = self.client.get(route)
            self.assertEqual(res.status_code, 200, route)
            res.close()

        # 7 primary tabs (Projects added by INT-009)
        nav_tabs = re.findall(r'<button[^>]*class="nav-tab[^"]*"[^>]*onclick="switchView\(\'(\w+)\'\)"', html)
        self.assertEqual(len(nav_tabs), 7, nav_tabs)
        self.assertIn("investments", nav_tabs)
        self.assertIn("Investments", html)

        # Modals + Triage link + scope toggle
        for modal_id in ("investmentModal", "investmentEventModal", "investmentCheckinModal"):
            self.assertRegex(html, rf'id="{modal_id}"')
        self.assertIn("triage-investment-link", all_js)
        self.assertIn("function setNetWorthScope", all_js)
        self.assertRegex(html, r"setNetWorthScope\('total'\)")
        self.assertRegex(html, r"setNetWorthScope\('liquid'\)")

        # Plotly: zero newPlot, pinned 2.35.2
        combined = html + "\n" + all_js
        self.assertEqual(combined.count("Plotly.newPlot"), 0)
        plotly_urls = re.findall(r"https://[^\s'\"]+plotly[^\s'\"]*", html, re.I)
        self.assertGreaterEqual(len(plotly_urls), 3)
        for url in plotly_urls:
            self.assertIn("2.35.2", url)

        # getElementById refs resolve (static HTML ids or JS-assigned ids)
        html_ids = set(re.findall(r'\bid\s*=\s*"([^"]+)"', html))
        html_ids |= set(re.findall(r"\bid\s*=\s*'([^']+)'", html))
        html_ids |= set(re.findall(r"""\.id\s*=\s*['"]([^'"]+)['"]""", all_js))
        id_refs = set(re.findall(r"""getElementById\(\s*['"]([^'"]+)['"]\s*\)""", all_js))
        missing_ids = sorted(r for r in id_refs if r not in html_ids)
        self.assertEqual(missing_ids, [], f"Missing DOM IDs: {missing_ids}")

        # Inline handlers (static HTML and JS-generated markup) reference defined functions
        defined_fns = set(re.findall(r"\b(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(", all_js))
        builtins = {"if", "event", "encodeURIComponent", "parseInt", "parseFloat",
                    "Number", "String", "Boolean", "JSON", "stringify"}
        handler_re = r'\bon(?:click|change|input|submit|keydown|keyup)\s*=\s*"([^"]+)"'
        handlers = re.findall(handler_re, html) + re.findall(handler_re, all_js)
        missing_fns = set()
        for handler in handlers:
            for m in re.finditer(r"(?<![.\w$])([A-Za-z_$][\w$]*)\s*\(", handler):
                fn = m.group(1)
                if fn not in builtins and fn not in defined_fns:
                    missing_fns.add(fn)
        self.assertEqual(sorted(missing_fns), [], f"Missing inline handler functions: {sorted(missing_fns)}")

    def test_no_stray_repo_finance_db_touched(self):
        self.assertEqual(os.environ["FINANCE_DB_PATH"], self.db_path)
        self.assertNotEqual(Path(self.db_path).resolve(), (REPO_ROOT / "finance.db").resolve())


if __name__ == "__main__":
    unittest.main()
