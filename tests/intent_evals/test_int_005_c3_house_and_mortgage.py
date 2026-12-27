"""INT-005 c3: a house and its mortgage count together in Net Worth."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from data_analysis.analysis import get_debt_summary, get_net_worth
from db import db


class TestHouseAndMortgage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / "t.db")
        with self.connect() as conn:
            db.init_db(conn)
            cash = db.create_account(conn, name="Cash", bank="bbva", account_type="savings", currency="ARS")["id"]
            for day in ("2026-10-31", "2026-11-30"):
                db.upsert_balance_snapshot(conn, account_id=cash, as_of_date=day, balance=1_000_000, currency="ARS")
            db.upsert_uva_rate(conn, "2026-10-01", 1_800)
            debt = db.create_debt(conn, name="Mortgage", lender="ACME", debt_type="uva_loan", principal_unit="UVA",
                                  original_principal=60_000, principal_remaining=60_000)["id"]
            db.create_investment(conn, name="House", vehicle_type="real_estate", currency="USD", cost_basis=150_000,
                                 current_value=185_000, linked_debt_id=debt, as_of_date="2026-12-01")
            conn.commit()

    def connect(self):
        return db.fresh_connection(self.path)

    def rate(self):
        with self.connect() as conn:
            db.upsert_fx_rate(conn, "2026-12-01", 1_500)
            conn.commit()

    def net_worth(self, **kwargs):
        with self.connect() as conn:
            return get_net_worth(conn, **kwargs)

    def test_c3_1_mortgage_is_netted_in_the_currency_of_the_house(self):
        self.rate()
        result = self.net_worth()
        self.assertEqual(result["net_worth"]["by_currency"], {"ARS": 1_000_000, "USD": 113_000})
        self.assertEqual(result["total_debt"]["by_currency"], {"ARS": 0, "USD": 72_000})
        self.assertEqual(result["wealth_tiers"]["real_estate_net_equity"]["by_currency"], {"USD": 113_000})
        self.assertEqual(result["mortgage_fx"], {"rate": 1_500, "as_of_date": "2026-12-01"})
        for currency, total in (("USD", 113_666.67), ("ARS", 170_500_000)):
            converted = self.net_worth(convert_to=currency)
            self.assertAlmostEqual(converted["net_worth"]["total"], total, places=2)
            self.assertIsNone(converted["mortgage_fx"])

    def test_c3_2_mortgage_is_absent_before_its_house(self):
        self.rate()
        months = {t["month"]: t["net_worth"]["total"] for t in self.net_worth(convert_to="ARS")["timeline"]}
        self.assertEqual(months, {"2026-10": 1_000_000, "2026-11": 1_000_000, "2026-12": 170_500_000})
        self.assertEqual(self.net_worth(as_of_date="2026-11-30")["total_debt"]["by_currency"], {"ARS": 0})

    def test_c3_4_adding_a_house_shows_no_growth_percentage(self):
        self.rate()
        delta = self.net_worth(convert_to="USD")["mom_delta"]
        self.assertEqual((delta["amount"], delta["pct"], delta["house_added"]), (113_000, None, True))
        self.assertFalse(self.net_worth(convert_to="USD", scope="liquid")["mom_delta"]["house_added"])

    def test_c3_5_a_bank_account_linked_to_a_holding_still_counts(self):
        with self.connect() as conn:
            for name, asset_class in (("Bank", "liquid"), ("Broker", "investment")):
                account = db.create_account(
                    conn, name=name, bank="bbva", account_type="savings", asset_class=asset_class, currency="ARS",
                )["id"]
                db.upsert_balance_snapshot(
                    conn, account_id=account, as_of_date="2026-11-30", balance=500, currency="ARS")
                db.create_investment(
                    conn, name=f"Fund at {name}", vehicle_type="bond", currency="ARS", cost_basis=70,
                    current_value=70, account_id=account, as_of_date="2026-11-30",
                )
            conn.commit()
        result = self.net_worth()
        self.assertEqual(result["liquid_assets"]["by_currency"]["ARS"], 1_000_500)
        self.assertEqual(result["investment_assets"]["by_currency"]["ARS"], 140)

    def test_debt_summary_and_net_worth_show_the_same_debt(self):
        self.rate()
        for currency in (None, "USD", "ARS"):
            with self.connect() as conn:
                summary = get_debt_summary(conn, convert_to=currency)["total_debt"]
            debt = self.net_worth(convert_to=currency)["total_debt"]
            nonzero = {c: v for c, v in debt["by_currency"].items() if v}
            self.assertEqual({c: v for c, v in summary["by_currency"].items() if v}, nonzero)

    def test_a_loan_without_a_house_still_counts_in_every_month(self):
        self.rate()
        with self.connect() as conn:
            db.create_debt(conn, name="Car", lender="ACME", debt_type="personal_loan", principal_unit="ARS",
                           original_principal=100, principal_remaining=100)
            conn.commit()
        self.assertEqual([t["total_debt"]["by_currency"]["ARS"] for t in self.net_worth()["timeline"]], [100] * 3)

    def test_c3_3_without_a_rate_the_mortgage_stays_in_pesos(self):
        result = self.net_worth()
        self.assertEqual(result["net_worth"]["by_currency"], {"ARS": -107_000_000, "USD": 185_000})
        self.assertIsNone(result["mortgage_fx"])


if __name__ == "__main__":
    unittest.main()
