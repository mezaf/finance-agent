"""INT-003 c9: base expenses of a month."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from data_analysis.month_overview import get_month_overview
from db import db


class TestBaseExpenses(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / "t.db")
        with db.fresh_connection(self.path) as conn:
            db.init_db(conn)
            db.upsert_fx_rate(conn, "2026-11-01", 1_000)
            conn.commit()

    def load(self, account_type, rows, close="2026-10-22"):
        name = f"{account_type}-{len(rows)}-{rows[0][1]}.pdf"
        db.write_intake_payload(file_name=name, bank="bbva", file_id=name, db_path=self.path, transactions=[{
            "account_type": account_type, "card_network": "visa" if account_type == "tdc" else None,
            "close_date": close, "date": date, "description": text, "normalized_merchant": text,
            "amount": float(amount), "currency": "ARS", "category": category,
            "macro_group": "70% Needs/Fixed Pays", "flow_type": flow,
            "excluded_from_budget": excluded, "embedding": [0.1] * 384,
        } for date, text, amount, category, flow, excluded in rows])

    def contribution(self):
        with db.fresh_connection(self.path) as conn:
            plan = db.create_investment(conn, name="Plan", vehicle_type="retirement", currency="USD",
                                        cost_basis=100, current_value=100)["id"]
            db.record_investment_event(conn, investment_id=plan, event_date="2026-11-05",
                                       event_type="contribution", amount=2, currency="USD")
            conn.commit()

    def overview(self):
        with db.fresh_connection(self.path) as conn:
            return get_month_overview(conn, "2026-11")["selected"]

    def lines(self):
        return {i["name"]: i["amount"] for i in self.overview()["base"]["items"]}

    def test_c9_1_each_line_adds_its_sources(self):
        self.load("tdc", [("2026-10-05", "COTO", -300, "Supermarket", "expense", False),
                          ("2026-10-06", "EDENOR", -40, "Utilities", "expense", False)])
        self.load("savings", [("2026-11-10", "AYSA", -10, "Utilities", "expense", False),
                              ("2026-11-12", "DEBITO CUOTA", -200, "House Loan", "expense", False)])
        self.assertEqual(self.lines(), {"Mortgage": 200, "Utilities": 50, "Supermarket": 300,
                                        "Retirement plans": 0, "Toyota Plan": 0})
        self.assertEqual((self.overview()["base"]["total"], self.overview()["to_pay"]), (550, 540))

    def test_c9_2_a_charge_and_its_typed_contribution_count_once(self):
        self.load("tdc", [("2026-10-05", "ZURICH", -1_900, "Retirement & Life Insurance", "expense", False)])
        self.contribution()
        self.assertEqual(self.lines()["Retirement plans"], 1_900)

    def test_c9_3_a_typed_contribution_counts_at_the_month_rate(self):
        self.contribution()
        self.assertEqual(self.lines()["Retirement plans"], 2_000)

    def test_c9_5_the_toyota_plan_has_its_own_line(self):
        self.load("tdc", [("2026-10-05", "TOYOTA PLAN", -700, "Car Plan", "expense", False)])
        self.assertEqual(self.lines()["Toyota Plan"], 700)
        self.assertEqual(self.overview()["base"]["total"], 700)

    def test_c9_4_transfers_and_excluded_movements_do_not_count(self):
        self.load("savings", [("2026-11-10", "OWN", -10, "Utilities", "transfer", False),
                              ("2026-11-11", "SKIP", -20, "Supermarket", "expense", True)])
        self.assertEqual(self.overview()["base"]["total"], 0)


if __name__ == "__main__":
    unittest.main()
