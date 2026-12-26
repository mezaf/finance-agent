"""INT-003 c4: each month is a pay cycle, provisional until its statements are loaded."""

from __future__ import annotations

import unittest
from unittest import mock

from data_load.orchestrator import run_intake
from db import db
from tests.intent_evals import test_int_003_c3_month_overview as c3

NOV_BANK, NOV_BILL = c3.NOV_BANK, c3.NOV_BILL


class _Helpers(unittest.TestCase):
    setUp, load, card, rate, get, totals = (
        getattr(c3.TestMonthOverview, name) for name in ("setUp", "load", "card", "rate", "get", "totals")
    )

    def balanz(self, name, exchanges, close="2026-11-30", movements=()):
        payload = {
            "close_date": close,
            "transactions": [
                {"bank": "balanz", "account_type": "broker", "account_name": f"Balanz {currency}",
                 "card_network": None, "close_date": None, "date": day, "description": text,
                 "amount": float(amount), "currency": currency, "installment": None}
                for day, text, amount, currency in movements
            ],
            "currency_exchanges": [
                {"reference": f"balanz:{name}{i}", "date": day, "usd_amount": usd, "ars_amount": ars,
                 "instrument": "AL30"}
                for i, (day, usd, ars) in enumerate(exchanges)
            ],
            "balance_snapshots": [{"account_type": "broker", "account_name": "Balanz USD", "currency": "USD",
                                   "as_of_date": close, "balance": 1.0, "source": "statement"}],
        }
        with (
            mock.patch("data_load.orchestrator.identify_bank", return_value={"bank": "balanz"}),
            mock.patch("data_load.orchestrator.extract_statement_data", return_value=payload),
        ):
            run_intake("x.pdf", file_id=name, filename=name, db_path=db.DB_PATH)

    def missing(self, month):
        return {i["name"]: i["reasons"] for i in self.get(month)["selected"]["missing"]}

    def income(self, month):
        """{(what, currency): entry} over all accounts, without transfers from Balanz."""
        return {
            (i["name"], a["currency"]): i
            for a in self.get(month)["selected"]["accounts"] for i in a["items"]
            if i["name"] in ("Salary", "Bonus", "Other income")
        }

    def november(self, usd=(("2026-11-02", "TR ACME", 4_600),)):
        self.load("bank", NOV_BANK)
        self.load("usd", usd, currency="USD")
        self.card("card", NOV_BILL)


class TestPayCycle(_Helpers):
    def test_c4_1_salary_uses_the_pesos_really_received(self):
        self.november()
        self.rate("2026-11-03", 9_999)  # an entered rate never replaces a real exchange
        self.balanz("b", [("2026-11-02", 4_000, 6_000_000), ("2026-11-04", 1_000, 1_600_000)],
                    movements=[("2026-11-02", "Recibo de Cobro / 1", 4_600, "USD"),
                               ("2026-11-02", "Comprobante de Pago / 2", -7_000_000, "ARS"),
                               ("2026-11-11", "Renta / XX", 90, "USD")])
        self.assertEqual(self.totals("2026-11"), (3_500_000 + 7_000_000, 3_250_000, 950_000))
        month = self.get("2026-11")["selected"]
        self.assertEqual(self.missing("2026-11"), {
            "Statement of the account that received pesos from Balanz": ["where the pesos went"]})
        self.assertEqual(month["balanz"], {
            "sent_usd": 4600, "exchanged_usd": 5000, "exchanged_ars": 7_600_000, "other_usd": 400,
            "other_ars": 640_000, "returned_ars": 7_000_000, "interest_usd": 90,
        })

    def test_c4_2_a_bonus_on_another_day_has_its_own_line(self):
        self.november([("2026-11-02", "TR ACME", 4_600), ("2026-11-17", "TR ACME", 4_000)])
        self.balanz("b", [("2026-11-02", 4_600, 6_900_000), ("2026-11-18", 4_000, 6_800_000)])
        income = self.income("2026-11")
        self.assertEqual(income[("Salary", "USD")]["amount"], 4_600)
        self.assertEqual(income[("Bonus", "USD")]["amount"], 4_000)

    def test_c4_3_early_month_is_provisional_with_labelled_estimates(self):
        self.november([("2026-11-02", "TR ACME", 4_600), ("2026-11-17", "TR ACME", 4_000)])
        self.balanz("b", [("2026-11-02", 4_600, 6_900_000), ("2026-11-18", 4_000, 6_900_000)])
        self.card("dec", [("2026-11-10", "COTO", -100)], close="2026-11-27")
        month = self.get()["selected"]
        self.assertEqual((month["month"], month["status"]), ("2026-12", "provisional"))
        self.assertEqual(month["house_loan_estimated_from"], "2026-11")
        income = self.income("2026-12")
        self.assertEqual(set(income), {("Salary", "ARS"), ("Salary", "USD")})  # the bonus is not repeated
        self.assertEqual({i["estimated_from"] for i in income.values()}, {"2026-11"})
        self.assertEqual(self.missing("2026-12"), {
            "BBVA account statement": ["salary in pesos", "salary in dollars", "house loan", "card payment"],
            "Balanz statement": ["pesos received for your dollars"],
        })

        self.load("bank-dec", [("2026-12-01", "HABERES ACME", 4_000_000), ("2026-12-04", "DEBITO CUOTA", -910_000),
                               ("2026-12-05", "PAGO TARJETA VISA", -100)], close="2026-12-30")
        self.load("usd-dec", [("2026-12-01", "TR ACME", 4_700)], currency="USD", close="2026-12-30")
        self.balanz("c", [("2026-12-02", 4_700, 8_000_000)], close="2026-12-31",
                    movements=[("2026-12-03", "Comprobante de Pago / 9", -8_000_000, "ARS")])
        self.load("galicia-dec", [("2026-12-03", "TRANSFERENCIA RECIBIDA", 8_000_000)], close="2026-12-30",
                  bank="galicia")
        self.assertEqual(self.totals("2026-12"), (12_000_000, 910_100, 0))
        self.assertEqual(self.get("2026-12")["selected"]["status"], "complete")

    def test_c4_4_a_loaded_statement_without_a_salary_is_not_estimated(self):
        self.november()
        self.load("bank-dec", [("2026-12-05", "PAGO TARJETA VISA", -100)], close="2026-12-30")
        self.load("usd-dec", [("2026-12-10", "INTERESES", 1)], currency="USD", close="2026-12-30")
        self.assertEqual({k[0] for k in self.income("2026-12")}, {"Other income"})
        self.assertEqual(self.get("2026-12")["selected"]["house_loan"], 0)
        self.card("jan", [("2026-12-10", "COTO", -100)], close="2026-12-29")
        self.assertEqual(self.income("2027-01"), {})  # an income that ended is not carried forward

    def test_c4_5_dollars_without_the_balanz_statement(self):
        self.rate("2026-11-03", 1450)
        self.november()
        self.assertEqual(self.totals("2026-11")[0], 10_170_000)
        self.assertEqual(self.missing("2026-11"), {"Balanz statement": ["pesos received for your dollars"]})
        self.balanz("b", [("2026-11-02", 4_000, 6_000_000)])  # USD 600 stay in dollars
        month = self.get("2026-11")["selected"]
        self.assertEqual((month["status"], month["received"]), ("complete", 3_500_000))  # no pesos have reached an account

    def test_c4_6_history_compares_only_complete_months(self):
        self.november()
        self.balanz("b", [("2026-11-02", 4_600, 6_900_000)])
        self.card("oct", [("2026-09-10", "COTO", -100)], close="2026-09-27")
        self.card("dec", [("2026-11-10", "COTO", -100)], close="2026-11-27")
        self.assertEqual([(h["month"], h["status"]) for h in self.get()["history"]],
                         [("2026-11", "complete"), ("2026-12", "provisional")])

    def test_c4_7_a_second_card_not_loaded_yet_is_named(self):
        self.november()
        self.card("master", [("2026-10-10", "COTO", -10)], network="mastercard")
        self.card("dec", [("2026-11-10", "COTO", -100)], close="2026-11-27")
        self.assertIn("BBVA Mastercard statement", self.missing("2026-12"))


class TestMoneyByAccount(_Helpers):
    """INT-003 c5: money into each account against the bill of each card."""

    def accounts(self, month):
        return {a["name"]: a for a in self.get(month)["selected"]["accounts"]}

    def items(self, month, name):
        return {i["name"]: i["amount"] for i in self.accounts(month)[name]["items"]}

    def test_c5_1_pesos_count_once_in_the_account_they_reach(self):
        self.load("bank", [*NOV_BANK, ("2026-11-03", "CREDITO INMEDIATO", 5_000_000)])
        self.load("usd", [("2026-11-02", "TR ACME", 4_600), ("2026-11-02", "TRANSF ENVIADA", -4_600)], currency="USD")
        # The bank does not say it is a transfer, and does not name Balanz
        self.load("gal", [("2026-11-03", "ACREDITACION VARIOS", 2_000_000)], bank="galicia")
        self.card("card", NOV_BILL)
        self.balanz("b", [("2026-11-02", 4_600, 7_100_000)], movements=[
            ("2026-11-02", "Recibo de Cobro / 1", 4_600, "USD"),
            ("2026-11-02", "Comprobante de Pago / 2", -5_000_000, "ARS"),
            ("2026-11-02", "Comprobante de Pago / 3", -2_000_000, "ARS")])
        self.assertEqual(self.items("2026-11", "BBVA Account ARS"), {"Salary": 3_500_000, "From Balanz": 5_000_000})
        self.assertEqual(self.items("2026-11", "Galicia Account ARS"), {"From Balanz": 2_000_000})
        dollars = self.accounts("2026-11")["BBVA Account USD"]
        self.assertEqual((dollars["amount"], dollars["to_balanz"]), (4_600, 4_600))
        self.assertEqual(self.totals("2026-11")[0], 10_500_000)
        self.assertEqual(self.get("2026-11")["selected"]["status"], "complete")

    def test_c5_2_moves_between_own_banks_are_shown_but_count_once(self):
        with db.fresh_connection() as conn:
            db.create_owner_identity(conn, "name", "ANA GOMEZ")
            conn.commit()
        self.load("bank", [*NOV_BANK, ("2026-11-03", "TRANSFERENCIA ANA GOMEZ", -900_000)])
        self.load("gal", [("2026-11-03", "TRANSFERENCIA ANA GOMEZ", 900_000)], bank="galicia")
        self.assertEqual(self.items("2026-11", "Galicia Account ARS"), {"From your other accounts": 900_000})
        month = self.get("2026-11")["selected"]
        self.assertEqual((month["received"], month["moved_between_accounts"]), (3_500_000, 900_000))

    def test_c5_3_each_card_has_its_bill_and_dates(self):
        self.november()
        self.card("master", [("2026-10-10", "COTO", -700), ("2026-10-11", "RAPPI", -300)], network="mastercard",
                  close="2026-10-30")
        self.card("gal", [("2026-10-10", "COTO", -50)], bank="galicia", close="2026-10-25")
        bills = {b["name"]: b for b in self.get("2026-11")["selected"]["cards"]["bills"]}
        self.assertEqual({k: (b["amount"], b["set_aside"], b["paid"], b["due"]) for k, b in bills.items()}, {
            "BBVA Visa": (3_300_000, 950_000, ["2026-11-06"], None),
            "BBVA Mastercard": (1_000, 0, [], "2026-11-09"),
            "Galicia Visa": (50, 0, [], "2026-11-04"),
        })
        self.assertEqual(list(bills), ["Galicia Visa", "BBVA Visa", "BBVA Mastercard"])  # by date

    def test_c5_4_pesos_to_come_only_until_they_arrive(self):
        self.rate("2026-11-03", 1_000)
        self.november()
        self.assertEqual(self.get("2026-11")["selected"]["pesos_to_come"], 4_600_000)
        self.load("gal", [("2026-11-04", "TRANSF BALANZ CAPITAL", 4_000_000)], bank="galicia")
        month = self.get("2026-11")["selected"]
        self.assertEqual((month["pesos_to_come"], month["received"]), (600_000, 8_100_000))


if __name__ == "__main__":
    unittest.main()
