"""INT-003 c6 and c7: the user adds up card statements, enters income and loan, and closes the month."""

from __future__ import annotations

import importlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from data_load.orchestrator import run_intake
from db import db

CHECKS = ("statements_loaded", "amounts_match", "bills_paid", "income_complete")


class TestMonthClose(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(db, "DB_PATH", str(Path(tmp.name) / "t.db"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = importlib.import_module("web_app.app").app.test_client()
        with db.fresh_connection() as conn:
            db.init_db(conn)
            db.create_category_rule(conn, pattern="acme", match_type="keyword", category="Salary",
                                    macro_group="Outside Budget", flow_type="income")

    def load(self, name, movements, *, kind="savings", close="2026-11-30", currency="ARS", network=None,
             bank="bbva"):
        rows = [
            {"bank": bank, "account_type": kind, "account_name": None if kind == "tdc" else f"{bank} {currency}",
             "card_network": network, "close_date": close, "date": date, "description": text,
             "amount": float(amount), "currency": currency, "installment": None}
            for date, text, amount in movements
        ]
        with (
            mock.patch("data_load.orchestrator.identify_bank", return_value={"bank": bank}),
            mock.patch("data_load.orchestrator.extract_statement_data",
                       return_value={"close_date": close, "transactions": rows}),
        ):
            run_intake("x.pdf", file_id=name, filename=name, db_path=db.DB_PATH)

    def card(self, name, movements, close="2026-10-29", network="visa", **kwargs):
        self.load(name, movements, kind="tdc", close=close, network=network, **kwargs)

    def rate(self, day, value):
        with db.fresh_connection() as conn:
            db.upsert_fx_rate(conn, day, value)
            conn.commit()

    def send(self, method, path, body=None, status=200):
        response = getattr(self.client, method)(f"/api/{path}", json=body)
        self.assertEqual(response.status_code, status, response.get_json())
        return response.get_json()

    def month(self, month=None):
        return self.send("get", "month_overview" + (f"?month={month}" if month else ""))["selected"]

    def income(self, amount=1_000, kind="salary", month="2026-11", status=200):
        return self.send("post", "month_income", {"month": month, "type": kind, "amount": amount}, status)

    def bill(self, status=200, bill="bbva|visa|2026-10-29", **change):
        return self.send("patch", "card_bills", {"id": bill, **change}, status)

    def check_all(self, month="2026-11", items=CHECKS):
        for item in items:
            self.send("put", "month_checks", {"month": month, "item": item, "checked": True})

    def test_c6_1_statement_amount_counts_in_the_month_it_is_paid(self):
        self.card("oct", [("2026-10-06", "SU PAGO EN PESOS", 900), ("2026-10-10", "COTO", -500),
                          ("2026-10-12", "DEVOLUCION COTO", 100)])
        self.assertEqual((self.month()["month"], self.month("2026-11")["to_pay"]), ("2026-11", 400))
        self.assertEqual(self.month("2026-10")["to_pay"], 0)
        self.load("bank", [("2026-11-02", "HABERES ACME", 5_000), ("2026-11-06", "PAGO DE TARJETA VISA", -400)])
        november = self.month("2026-11")
        self.assertEqual((november["received"], november["to_pay"]), (0, 400))
        self.assertEqual((november["bills"][0]["name"], november["bills"][0]["due_date"]), ("BBVA Visa", "2026-11-08"))
        self.assertEqual(november["sources"], ["oct"])

    def test_dollar_purchases_use_the_months_rate(self):
        self.card("usd", [("2026-10-10", "NETFLIX", -10)], currency="USD")
        self.assertTrue(self.month("2026-11")["fx_missing"])
        self.rate("2026-11-03", 1_500)
        month = self.month("2026-11")
        self.assertEqual((month["to_pay"], month["bills"][0]["usd"], month["fx_missing"]), (15_000, 10, False))

    def test_c6_2_payment_date_moves_the_bill(self):
        self.card("oct", [("2026-10-10", "COTO", -500)], close="2026-10-20")
        self.assertEqual(self.month("2026-10")["to_pay"], 500)  # estimated: Oct 30
        self.bill(bill="bbva|visa|2026-10-20", due_date="2026-11-03")
        self.assertEqual((self.month("2026-10")["to_pay"], self.month("2026-11")["to_pay"]), (0, 500))
        self.assertFalse(self.month("2026-11")["bills"][0]["due_is_estimate"])
        for bad in ("2026-10-01", "2027-11-03", "x"):
            self.bill(400, bill="bbva|visa|2026-10-20", due_date=bad)
        self.bill(404, bill="bbva|visa|2020-01-01", paid=True)

    def test_c6_3_paid_mark_changes_only_what_is_pending(self):
        self.card("visa", [("2026-10-10", "COTO", -500)])
        self.card("master", [("2026-10-10", "COTO", -300)], network="mastercard", close="2026-10-30")
        for paid, pending in ((True, 300), (False, 800)):
            month = self.bill(paid=paid)["selected"]
            self.assertEqual((month["to_pay"], month["pending"]), (800, pending))
        self.bill(400, paid="yes")

    def test_c6_4_income_by_type(self):
        for amount, kind in ((1_000, "salary"), (200, "bonus"), (30, "bond_coupon"), ("4.5", "dividend")):
            month = self.income(amount, kind)["selected"]
        self.assertEqual((month["received"], month["left_over"]), (1_234.5, 1_234.5))
        for bad in ((5, "rent"), (0, "salary"), (-1, "salary"), ("nan", "salary"), ("x", "salary")):
            self.income(*bad, status=400)
        self.income(month="2026-13", status=400)
        month = self.send("delete", f"month_income/{month['income'][0]['id']}")["selected"]
        self.assertEqual(month["received"], 234.5)
        self.send("delete", "month_income/999", status=404)

    def test_c6_5_and_6_closing_needs_every_check_and_locks_the_month(self):
        self.card("visa", [("2026-10-10", "COTO", -500)])
        income_id = self.income()["selected"]["income"][0]["id"]
        self.assertIn("BBVA Visa", {c["item"]: c["note"] for c in self.month("2026-11")["checks"]}["bills_paid"])
        self.check_all(items=CHECKS[:-1])
        self.send("put", "month_closings/2026-11", status=400)
        self.check_all()
        self.assertTrue(self.send("put", "month_closings/2026-11")["selected"]["closed_at"])
        self.income(status=400)
        self.bill(400, paid=True)
        self.bill(400, due_date="2026-12-01")
        self.send("delete", f"month_income/{income_id}", status=400)
        self.send("put", "month_checks", {"month": "2026-11", "item": CHECKS[0], "checked": False}, 400)
        self.assertIsNone(self.send("delete", "month_closings/2026-11")["selected"]["closed_at"])
        self.bill(paid=True)

    def test_a_bill_cannot_move_into_a_closed_month(self):
        self.card("visa", [("2026-10-10", "COTO", -500)])
        self.check_all("2026-12")
        self.send("put", "month_closings/2026-12")
        self.bill(400, due_date="2026-12-01")

    def test_c6_7_changes_after_closing_are_reported(self):
        self.card("visa", [("2026-10-10", "COTO", -500)])
        self.check_all()
        self.assertIsNone(self.send("put", "month_closings/2026-11")["selected"]["closed_with"])
        self.card("master", [("2026-10-10", "COTO", -300)], network="mastercard")
        month = self.month("2026-11")
        self.assertTrue(month["closed_at"])
        self.assertEqual((month["to_pay"], month["closed_with"]), (800, {"received": 0, "to_pay": 500}))

    def test_c6_8_house_loan_is_estimated_until_it_is_loaded(self):
        self.load("bank", [("2026-10-05", "587 DEBITO CUOTA 120-96-00000000", -900)], close="2026-10-31")
        self.assertEqual(self.month("2026-10")["house_loan"], {"amount": 900, "estimated_from": None,
                                                                "entered": False, "paid": False})
        self.assertEqual(self.month("2026-11")["house_loan"]["estimated_from"], "2026-10")
        month = self.send("put", "month_checks", {"month": "2026-11", "item": "house_loan_paid", "checked": True})
        self.assertEqual((month["selected"]["to_pay"], month["selected"]["pending"]), (900, 0))
        self.assertIsNone(self.month("2027-02")["house_loan"])

    def loan(self, amount, month="2026-11", status=200):
        return self.send("put", "month_loans", {"month": month, "amount": amount}, status)

    def test_c7_1_and_2_loan_is_entered_and_carried_forward(self):
        self.assertIsNone(self.month("2026-11")["house_loan"])
        month = self.loan(850_000.5)["selected"]
        self.assertEqual((month["to_pay"], month["pending"], month["house_loan"]["entered"]),
                         (850_000.5, 850_000.5, True))
        december = self.month("2026-12")["house_loan"]
        self.assertEqual((december["amount"], december["estimated_from"], december["entered"]),
                         (850_000.5, "2026-11", False))
        self.loan(900_000, "2026-12")
        self.assertEqual([self.month(m)["to_pay"] for m in ("2026-11", "2026-12")], [850_000.5, 900_000])
        for bad in (-1, "x", "nan", True):
            self.loan(bad, status=400)

    def test_c7_3_entered_loan_replaces_the_statement_until_removed(self):
        self.load("bank", [("2026-11-05", "587 DEBITO CUOTA 120-96-00000000", -900)])
        self.assertEqual(self.loan(700)["selected"]["to_pay"], 700)
        self.assertEqual(self.loan(None)["selected"]["to_pay"], 900)

    def test_c7_4_zero_means_no_loan_and_a_closed_month_is_locked(self):
        self.loan(500, "2026-10")
        month = self.loan(0)["selected"]
        self.assertEqual((month["to_pay"], month["checks"][2]["note"]), (0, None))
        self.check_all()
        self.send("put", "month_closings/2026-11")
        self.loan(500, status=400)

    def test_c8_1_reimbursement_adds_up_and_is_shown_apart(self):
        self.income()
        month = self.income(250, "reimbursement")["selected"]
        self.assertEqual((month["received"], month["reimbursed"]), (1_250, 250))

    def test_c8_2_migration_keeps_the_income_already_entered(self):
        self.income(700, "bonus")
        with db.fresh_connection() as conn:
            before = db.list_month_income(conn)
            conn.execute("DROP TABLE month_income")
            conn.execute("PRAGMA user_version = 14")
            db._migrate_v14_to_v15(conn)
            conn.execute("INSERT INTO month_income VALUES (:id, :month, :income_type, :amount, :note, :created_at)",
                         before[0])
            conn.commit()
            db.init_db(conn)
            self.assertEqual(db.list_month_income(conn), before)
        self.assertEqual(self.income(1, "reimbursement")["selected"]["received"], 701)

    def test_card_without_a_statement_this_month_is_named(self):
        self.card("visa", [("2026-10-10", "COTO", -500)])
        self.assertIn("BBVA Visa", self.month("2026-12")["checks"][0]["note"])

    def test_empty_database_and_invalid_month(self):
        self.assertEqual(self.month()["to_pay"], 0)
        self.send("get", "month_overview?month=2026-13", status=400)

    def test_migration_adds_rules_without_reclassifying(self):
        self.card("card", [("2026-10-10", "ZURICH VIDA", -5)])
        with db.fresh_connection() as conn:
            conn.executemany("DELETE FROM category_rules WHERE pattern = ?", [(r[0],) for r in db._OVERVIEW_RULES])
            conn.execute("UPDATE transactions SET category = 'Insurance', macro_group = '70% Needs/Fixed Pays'")
            conn.execute("PRAGMA user_version = 11")
            conn.commit()
            db.init_db(conn)
            rules = [r["category"] for r in db.list_category_rules(conn)]
            self.assertEqual(conn.execute("SELECT category FROM transactions").fetchone()[0], "Insurance")
        self.assertEqual(rules.count("Car Plan"), 1)
        self.client.post("/api/category_rules/apply", json={"uncategorized_only": False})
        with db.fresh_connection() as conn:
            self.assertEqual(conn.execute("SELECT category FROM transactions").fetchone()[0],
                             "Retirement & Life Insurance")


if __name__ == "__main__":
    unittest.main()
