"""INT-005 c2: Net Worth uses the debt known on each date."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from data_analysis.analysis import get_net_worth
from data_load.orchestrator import run_intake
from db import db


class _Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = str(Path(self._tmp.name) / "t.db")
        with self.connect() as conn:
            db.init_db(conn)
            self.cash_id = db.create_account(
                conn, name="Cash", bank="santander", account_type="savings", currency="ARS"
            )["id"]

    def connect(self):
        return db.fresh_connection(self.db_path)

    def cash(self, date, balance):
        with self.connect() as conn:
            db.upsert_balance_snapshot(
                conn, account_id=self.cash_id, as_of_date=date, balance=balance, currency="ARS"
            )

    def load(self, account_type, close, movements, upcoming=None):
        name = os.urandom(4).hex()
        rows = [
            {
                "bank": "santander", "account_type": account_type, "account_name": None,
                "card_network": "visa" if account_type == "tdc" else None, "close_date": close,
                "date": date, "description": description, "amount": float(amount),
                "currency": "ARS", "installment": None,
            }
            for date, description, amount in movements
        ]
        with (
            patch("data_load.orchestrator.identify_bank", return_value={"bank": "santander"}),
            patch("data_load.orchestrator.extract_statement_data",
                  return_value={"close_date": close, "transactions": rows,
                                "upcoming_installments": [
                                    {"month": month, "amount": float(amount), "currency": "ARS",
                                     "card_network": "visa", "statement_close_date": close}
                                    for month, amount in upcoming or []
                                ]}),
        ):
            run_intake("x.pdf", file_id=name, filename=name, db_path=self.db_path)

    def loan(self, updated_at="2026-09-30 12:00:00", **fields):
        values = {
            "name": "Loan", "lender": "BNA", "debt_type": "personal_loan",
            "original_principal": 1_000.0, "principal_remaining": 1_000.0, "principal_unit": "ARS",
            "interest_rate_tna": 0.0, **fields,
        }
        with self.connect() as conn:
            loan_id = db.create_debt(conn, **values)["id"]
            conn.execute("UPDATE debts SET updated_at = ? WHERE id = ?", (updated_at, loan_id))
            conn.commit()
        return loan_id

    def pay(self, loan_id, date, reduced, updated_at="2026-09-30 12:00:00"):
        with self.connect() as conn:
            db.record_debt_payment(
                conn, loan_id, payment_date=date, amount_units=500.0, principal_reduced_units=reduced
            )
            conn.execute("UPDATE debts SET updated_at = ? WHERE id = ?", (updated_at, loan_id))
            conn.commit()

    def net_worth(self, as_of=None, **kwargs):
        with self.connect() as conn:
            return get_net_worth(conn, as_of_date=as_of, **kwargs)

    def value(self, as_of=None):
        return self.net_worth(as_of)["net_worth"]["by_currency"]["ARS"]

    def debts(self, as_of=None):
        return {
            t["month"]: (t["total_debt"]["by_currency"].get("ARS", 0), t["estimated"])
            for t in self.net_worth(as_of)["timeline"]
        }


class TestCards(_Case):
    def _july_statement(self):
        self.load("tdc", "2026-07-20", [("2026-07-05", "MUEBLES", -300_000)], [("2026-08", 90_000)])

    def test_c2_1_paying_a_card_does_not_change_net_worth(self):
        self.load("tdc", "2026-07-20", [("2026-07-05", "MUEBLES", -300_000)])
        self.cash("2026-07-31", 1_000_000)
        self.assertEqual(self.value(), 700_000)
        self.load("account", "2026-08-31", [("2026-08-05", "PAGO TARJETA VISA", -300_000)])
        self.cash("2026-08-05", 700_000)
        self.assertEqual(self.value(), 700_000)
        self.assertEqual(self.value("2026-08-04"), 700_000)

    def test_c2_2_july_statement_does_not_change_june(self):
        self.cash("2026-06-30", 500_000)
        self.cash("2026-07-31", 500_000)
        before = self.net_worth()["timeline"][0]
        self._july_statement()
        after = self.net_worth()
        self.assertEqual(after["timeline"][0], before)
        self.assertEqual(self.debts(), {"2026-06": (0, False), "2026-07": (390_000, False)})
        self.assertEqual(self.value("2026-06-30"), 500_000)

    def test_c2_3_august_data_does_not_change_june_or_july(self):
        self._july_statement()
        for date in ("2026-06-30", "2026-07-31", "2026-08-31"):
            self.cash(date, 1_000_000)
        before = self.net_worth()["timeline"][:2]
        self.load("account", "2026-08-31", [("2026-08-05", "PAGO TARJETA VISA", -300_000)])
        self.load("tdc", "2026-08-20",
                  [("2026-08-05", "SU PAGO EN PESOS", 300_000), ("2026-08-10", "KIOSCO", -50_000)],
                  [("2026-09", 10_000)])
        after = self.net_worth()
        self.assertEqual(after["timeline"][:2], before)
        self.assertEqual(self.debts()["2026-08"], (60_000, False))
        self.assertEqual(after["net_worth"], after["timeline"][-1]["net_worth"])


class TestLoans(_Case):
    def setUp(self):
        super().setUp()
        for date in ("2026-06-30", "2026-07-31", "2026-08-31", "2026-09-30"):
            self.cash(date, 5_000)

    def test_c2_4_loan_without_payment_history_is_estimated_in_past_months(self):
        self.loan()
        self.assertEqual(self.debts(), {
            "2026-06": (1_000, True), "2026-07": (1_000, True), "2026-08": (1_000, True),
            "2026-09": (1_000, False),
        })
        body = self.net_worth()
        self.assertEqual((body["estimated"], body["timeline"][0]["estimated_loans"]), (False, ["Loan"]))

    def test_complete_payment_history_rebuilds_exact_balances(self):
        loan_id = self.loan()
        self.pay(loan_id, "2026-07-10", 100.0)
        self.pay(loan_id, "2026-09-10", 200.0)
        self.assertEqual(self.debts(), {
            "2026-06": (1_000, False), "2026-07": (900, False), "2026-08": (900, False),
            "2026-09": (700, False),
        })

    def test_partial_history_is_exact_only_from_the_first_logged_payment(self):
        loan_id = self.loan(principal_remaining=600.0)
        self.pay(loan_id, "2026-08-10", 100.0)
        self.assertEqual(self.debts(), {
            "2026-06": (600, True), "2026-07": (600, True), "2026-08": (500, False),
            "2026-09": (500, False),
        })

    def test_payment_without_principal_detail_makes_earlier_months_estimated(self):
        loan_id = self.loan()
        self.pay(loan_id, "2026-07-10", 100.0)
        self.pay(loan_id, "2026-09-10", None)
        self.assertEqual([e for _, e in self.debts().values()], [True, True, True, False])

    def test_loan_is_absent_before_it_started(self):
        loan_id = self.loan(start_date="2026-08-01")
        self.pay(loan_id, "2026-09-10", 100.0)
        self.assertEqual([d for d, _ in self.debts().values()], [0, 0, 1_000, 900])

    def test_uva_loan_uses_the_rate_of_each_month_or_is_estimated(self):
        with self.connect() as conn:
            db.upsert_uva_rate(conn, as_of_date="2026-07-31", ars_per_uva=10.0)
            db.upsert_uva_rate(conn, as_of_date="2026-09-30", ars_per_uva=12.0)
        loan_id = self.loan(debt_type="uva_loan", is_uva_indexed=True, principal_unit="UVA")
        self.pay(loan_id, "2026-09-10", 100.0)
        debts = self.debts()
        self.assertEqual(debts["2026-08"], (10_000, False))
        self.assertEqual(debts["2026-09"], (10_800, False))
        self.assertTrue(debts["2026-06"][1])

    def test_c2_5_linked_mortgage_counts_only_in_total_scope(self):
        loan_id = self.loan(name="Mortgage")
        with self.connect() as conn:
            db.create_investment(
                conn, name="House", vehicle_type="real_estate", currency="ARS", cost_basis=9_000,
                current_value=9_000, linked_debt_id=loan_id, as_of_date="2026-06-15",
            )
        total, liquid = self.net_worth(), self.net_worth(scope="liquid")
        self.assertEqual(total["net_worth"]["by_currency"]["ARS"], 13_000)
        self.assertEqual(total["wealth_tiers"]["real_estate_net_equity"]["by_currency"]["ARS"], 8_000)
        self.assertEqual(liquid["net_worth"]["by_currency"]["ARS"], 5_000)
        self.assertFalse(any(t["estimated"] for t in liquid["timeline"]))


if __name__ == "__main__":
    unittest.main()
