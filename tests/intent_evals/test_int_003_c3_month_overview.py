"""INT-003 c3: one month at a glance; card bills count in the month they are paid."""

from __future__ import annotations

import importlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from data_load.orchestrator import run_intake
from db import db

NOV_BILL = [
    ("2026-10-10", "ZURICH VIDA", -250_000), ("2026-10-12", "ZURICH RETIRO", -300_000),
    ("2026-10-12", "TOYOTA PLAN ARGENTINA", -400_000), ("2026-10-15", "COTO", -650_000),
    ("2026-10-20", "RAPPI", -200_000), ("2026-10-22", "FERRETERIA SUR", -1_500_000),
]
NOV_BANK = [
    ("2026-11-02", "HABERES ACME", 3_500_000), ("2026-11-05", "587 DEBITO CUOTA 120-96-00000000", -900_000),
    ("2026-11-06", "PAGO DE TARJETA VISA", -3_300_000),
]


class TestMonthOverview(unittest.TestCase):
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

    def get(self, month=None):
        response = self.client.get("/api/month_overview" + (f"?month={month}" if month else ""))
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()

    def totals(self, month):
        m = self.get(month)["selected"]
        self.assertAlmostEqual(m["received"] - m["spent"] - m["set_aside"], m["left_over"], places=1)
        self.assertAlmostEqual(sum(l["amount"] for l in m["cards"]["lines"]), m["cards"]["spent"], places=1)
        return m["received"], m["spent"], m["set_aside"]

    def full_november(self):
        self.rate("2026-11-03", 1450)
        self.load("bank", NOV_BANK)
        self.load("usd", [("2026-11-02", "TR.NE1 ACME", 4_600)], currency="USD")
        self.card("card", NOV_BILL)

    def test_c3_1_and_2_the_users_month(self):
        self.full_november()
        self.assertEqual(self.totals("2026-11"), (10_170_000, 3_250_000, 950_000))
        self.assertEqual(self.totals("2026-10"), (0, 0, 0))
        november = self.get()["selected"]
        self.assertEqual(november["month"], "2026-11")
        self.assertEqual(november["left_over"], 5_970_000)
        self.assertEqual((november["house_loan"], november["cards"]["bill"]), (900_000, 3_300_000))
        self.assertEqual({i["name"] for i in november["set_aside_items"]},
                         {"ZURICH VIDA", "ZURICH RETIRO", "TOYOTA PLAN ARGENTINA"})
        self.assertEqual(november["sources"], ["bank", "card", "usd"])

    def test_card_side_payment_credit_is_not_a_second_payment(self):
        self.full_november()
        self.card("next", [("2026-11-06", "SU PAGO EN PESOS", 3_300_000), ("2026-11-10", "COTO", -100)],
                  close="2026-11-27")
        self.assertEqual(self.totals("2026-11"), (10_170_000, 3_250_000, 950_000))
        # December is estimated until its account statement arrives (INT-003 c4)
        self.assertEqual(self.totals("2026-12"), (10_170_000, 900_100, 0))

    def test_c3_3_one_side_of_the_bill_is_enough(self):
        self.load("bank", NOV_BANK)
        self.assertEqual(self.totals("2026-11"), (3_500_000, 4_200_000, 0))
        self.assertEqual(self.get("2026-11")["selected"]["cards"]["status"], ["no_statement"])

        self.card("dec", NOV_BILL, close="2026-11-27")
        self.assertEqual(self.totals("2026-12"), (3_500_000, 3_250_000, 950_000))
        self.assertEqual(self.get("2026-12")["selected"]["cards"]["status"], ["estimated"])

    def test_c3_4_each_card_payment_uses_its_own_statement(self):
        self.card("visa", [("2026-10-10", "COTO", -100)])
        self.card("master", [("2026-10-11", "ZURICH VIDA", -40), ("2026-10-11", "RAPPI", -60)], network="mastercard")
        self.load("bank", [("2026-11-03", "PAGO TARJETA VISA", -100), ("2026-12-01", "PAGO TARJETA MASTERCARD", -100)])
        self.assertEqual(self.totals("2026-11"), (0, 100, 0))
        self.assertEqual(self.totals("2026-12"), (0, 60, 40))

    def test_payment_that_differs_from_the_statement_is_shown(self):
        self.card("visa", [("2026-10-10", "COTO", -100_000)])
        self.load("bank", [("2026-11-03", "PAGO TARJETA VISA", -30_000)])
        self.assertEqual(self.totals("2026-11"), (0, 30_000, 0))
        lines = {l["name"]: l["amount"] for l in self.get("2026-11")["selected"]["cards"]["lines"]}
        self.assertEqual(lines, {"Supermarket": 100_000, "Difference with the statement": -70_000})

    def test_c3_5_debit_card_is_left_out_but_reported(self):
        self.load("bank", [("2026-11-02", "HABERES ACME", 1_000), ("2026-11-04", "COMPRA DEBITO KIOSCO", -70),
                           ("2026-11-04", "TRANSFERENCIA A TERCEROS", -30)])
        self.assertEqual(self.totals("2026-11"), (1_000, 0, 0))
        self.assertEqual(self.get("2026-11")["selected"]["not_counted"], 100)

    def test_c3_6_each_month_keeps_its_own_rate(self):
        self.rate("2026-10-02", 1000)
        self.load("usd", [("2026-10-01", "TR ACME", 10), ("2026-11-02", "TR ACME", 10)], currency="USD")
        self.assertFalse(self.get("2026-11")["selected"]["fx"]["is_month_rate"])
        self.rate("2026-11-02", 2000)
        self.assertEqual([self.totals(m)[0] for m in ("2026-10", "2026-11")], [10_000, 20_000])

    def test_c3_7_opens_on_the_latest_month_with_bills(self):
        self.full_november()
        self.card("dec", [("2026-11-10", "COTO", -100)], close="2026-11-27")
        data = self.get()
        self.assertEqual((data["selected"]["month"], data["selected"]["status"]), ("2026-12", "provisional"))
        self.assertEqual(data["months"], ["2026-11", "2026-12"])

    def test_c3_8_missing_rate_is_reported(self):
        self.load("usd", [("2026-11-02", "TR ACME", 10)], currency="USD")
        month = self.get("2026-11")["selected"]
        self.assertTrue(month["fx_missing"])
        self.assertEqual((month["received"], month["received_items"][0]["native"]), (0, 10))

    def test_empty_database_and_invalid_month(self):
        self.assertEqual(self.get()["months"], [])
        self.assertEqual(self.client.get("/api/month_overview?month=2026-13").status_code, 400)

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
