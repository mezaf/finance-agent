"""INT-004 c3: paid statements and cards loaded without a network do not add debt."""

from __future__ import annotations

import unittest

from data_analysis.analysis import get_active_installment_ledger, get_debt_summary
from db import db
from tests.intent_evals import test_int_004_c2_card_payments as c2

VISA = ("visa", "ARS")


def cuota(month, amount, close, network=None):
    return {"month": month, "amount": float(amount), "currency": "ARS", "card_network": network,
            "statement_close_date": close}


class TestPaidAndRepeatedCards(c2._Case):
    def october(self, network=None):
        return self.card("2026-10-22", [("2026-10-05", "SOFA C.02/06", -400)], network, bank="bbva",
                         upcoming=[cuota("2026-11", 1_600, "2026-10-22", network)])

    def november(self, network="visa", close="2026-11-19"):
        return self.card(close, [("2026-11-05", "SOFA C.03/06", -400), ("2026-11-06", "SUPER", -100)],
                         network, bank="bbva", upcoming=[cuota("2026-12", 1_200, close, network)])

    def paid(self, network, close, due=None):
        with db.fresh_connection(self.db_path) as conn:
            db.save_card_bill_state(conn, "bbva", network, close, due_date=due, paid=True)
            conn.commit()

    def summary(self):
        with db.fresh_connection(self.db_path) as conn:
            return get_debt_summary(conn), get_active_installment_ledger(conn)["plans"]

    def test_c3_1_and_2_a_statement_without_network_is_the_same_card(self):
        self.october()
        self.november()
        self.account("2026-11-30", [("2026-11-02", "PAGO DE TARJETA VISA", -400)], bank="bbva")
        self.assertEqual(self.unpaid(), {VISA: 500})
        self.assertEqual(self.unpaid("2026-11-02"), {VISA: 0})
        summary, plans = self.summary()
        self.assertEqual(summary["upcoming_installments"]["by_currency"], {"ARS": 1_200})
        self.assertEqual([p["current_cuota"] for p in plans], [3])

    def test_the_order_of_loading_does_not_matter(self):
        self.november()
        self.october()
        self.assertEqual(self.unpaid(), {VISA: 900})

    def test_c3_3_close_dates_near_each_other_are_two_cards(self):
        self.october()
        self.november(close="2026-10-29")
        self.assertEqual(self.unpaid(), {(None, "ARS"): 400, VISA: 500})
        self.assertEqual(self.summary()[0]["upcoming_installments"]["by_currency"], {"ARS": 2_800})

    def test_a_bank_with_two_named_cards_is_not_guessed(self):
        self.october()
        self.november()
        self.november(network="mastercard")
        self.assertEqual(len(self.unpaid()), 3)

    def test_c3_4_a_statement_marked_as_paid_is_settled(self):
        self.october()
        self.paid("", "2026-10-22", "2026-11-03")
        self.assertEqual(self.unpaid("2026-11-02"), {(None, "ARS"): 400})
        self.assertEqual(self.unpaid("2026-11-03"), {(None, "ARS"): 0})
        self.assertTrue(self.status()["cards"][0]["marked_paid"])
        self.november()
        self.assertEqual(self.unpaid(), {VISA: 500})
        self.account("2026-11-30", [("2026-11-04", "PAGO DE TARJETA VISA", -400)], bank="bbva")
        self.assertEqual(self.unpaid(), {VISA: 500})

    def test_a_paid_mark_on_the_latest_statement_includes_what_it_carried(self):
        self.october("visa")
        self.november()
        self.paid("visa", "2026-11-19")
        self.assertEqual(self.unpaid(), {VISA: 0})
        self.assertEqual(self.summary()[0]["upcoming_installments"]["by_currency"], {"ARS": 1_200})


if __name__ == "__main__":
    unittest.main()
