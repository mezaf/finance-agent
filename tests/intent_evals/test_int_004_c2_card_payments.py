"""INT-004 c2: card payments reduce card debt exactly once."""

from __future__ import annotations

import itertools
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from data_analysis.analysis import get_debt_summary
from data_analysis.card_debt import get_card_balances
from data_load.orchestrator import run_intake
from db import db


class _Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.new_db()

    def new_db(self):
        self.db_path = str(Path(self._tmp.name) / f"{os.urandom(4).hex()}.db")

    def _load(self, account_type, close, movements, network=None, bank="santander", upcoming=None):
        rows = [
            {
                "bank": bank, "account_type": account_type, "account_name": None,
                "card_network": network, "close_date": close, "date": m[0], "description": m[1],
                "amount": float(m[2]), "currency": m[3] if len(m) > 3 else "ARS", "installment": None,
            }
            for m in movements
        ]
        name = f"{account_type}-{network}-{close}-{os.urandom(2).hex()}.pdf"
        with (
            patch("data_load.orchestrator.identify_bank", return_value={"bank": bank}),
            patch("data_load.orchestrator.extract_statement_data",
                  return_value={"close_date": close, "transactions": rows,
                                "upcoming_installments": upcoming or []}),
        ):
            run_intake("x.pdf", file_id=name, filename=name, db_path=self.db_path)
        return name

    def card(self, close, movements, network="visa", **kwargs):
        return self._load("tdc", close, movements, network, **kwargs)

    def account(self, close, movements, **kwargs):
        return self._load("account", close, movements, **kwargs)

    def status(self, as_of=None):
        with db.fresh_connection(self.db_path) as conn:
            return get_card_balances(conn, as_of)

    def unpaid(self, as_of=None):
        return {
            (c["card_network"], c["currency"]): c["unpaid"] for c in self.status(as_of)["cards"]
        }

    def july(self, *extra):
        return self.card("2026-07-20", [("2026-07-05", "MUEBLES", -300_000), *extra])


VISA = ("visa", "ARS")


class TestAcceptance(_Case):
    def test_c2_1_payment_reduces_debt_from_its_date(self):
        self.july()
        self.account("2026-08-31", [("2026-08-05", "PAGO TARJETA VISA", -300_000)])
        self.assertEqual(self.unpaid("2026-08-04")[VISA], 300_000)
        self.assertEqual(self.unpaid("2026-08-05")[VISA], 0)
        self.assertEqual(self.unpaid("2026-07-19"), {})
        with db.fresh_connection(self.db_path) as conn:
            self.assertEqual(get_debt_summary(conn)["total_debt"]["by_currency"], {})

    def test_c2_2_both_sides_of_a_payment_count_once_in_any_load_order(self):
        steps = (
            self.july,
            lambda: self.account("2026-08-31", [("2026-08-05", "PAGO TARJETA VISA", -300_000)]),
            lambda: self.card("2026-08-20", [
                ("2026-08-06", "SU PAGO EN PESOS", 300_000), ("2026-08-10", "KIOSCO", -50_000)]),
        )
        for order in itertools.permutations(steps):
            self.new_db()
            for step in order:
                step()
            self.assertEqual(self.unpaid(), {VISA: 50_000})
            self.assertEqual(self.status()["unallocated_payments"], [])

    def test_unlinked_sides_of_a_payment_still_count_once(self):
        self.july()
        self.account("2026-08-31", [("2026-08-05", "PAGO TARJETA VISA", -300_000)])
        self.card("2026-08-20", [("2026-08-06", "SU PAGO", 300_000), ("2026-08-10", "KIOSCO", -50_000)])
        with db.fresh_connection(self.db_path) as conn:
            conn.execute("UPDATE transactions SET transfer_pair_id = NULL")
            conn.commit()
        self.assertEqual(self.unpaid(), {VISA: 50_000})

    def test_c2_3_and_4_partial_payment_carries_over(self):
        self.july()
        self.account("2026-08-31", [("2026-08-05", "PAGO TARJETA VISA", -100_000)])
        self.assertEqual(self.unpaid(), {VISA: 200_000})
        self.card("2026-08-20", [("2026-08-10", "KIOSCO", -50_000)])
        card = self.status()["cards"][0]
        self.assertEqual((card["carried_balance"], card["statement_charges"]), (200_000, 50_000))
        self.assertEqual(card["unpaid"], 250_000)

    def test_c2_5_unclear_payment_is_unallocated(self):
        self.july()
        self.card("2026-07-20", [("2026-07-05", "LIBROS", -80_000)], network="mastercard")
        self.account("2026-08-31", [("2026-08-05", "PAGO TARJETA", -80_000)])
        self.assertEqual(self.unpaid(), {VISA: 300_000, ("mastercard", "ARS"): 80_000})
        (payment,) = self.status()["unallocated_payments"]
        self.assertEqual((payment["amount"], payment["reason"]), (80_000, "card_unclear"))
        self.assertTrue(payment["source_files"])
        # The next card statement identifies it
        self.card("2026-08-20", [("2026-08-05", "SU PAGO EN PESOS", 80_000)], network="mastercard")
        self.assertEqual(self.unpaid(), {VISA: 300_000, ("mastercard", "ARS"): 0})
        self.assertEqual(self.status()["unallocated_payments"], [])

    def test_c2_6_payment_only_reduces_its_own_currency(self):
        self.july(("2026-07-06", "STEAM", -100, "USD"))
        self.account("2026-08-31", [("2026-08-05", "PAGO TARJETA VISA", -300_000)])
        self.assertEqual(self.unpaid(), {VISA: 0, ("visa", "USD"): 100})

    def test_paying_usd_with_ars_is_left_unallocated(self):
        self.july(("2026-07-06", "STEAM", -100, "USD"))
        self.account("2026-08-31", [("2026-08-05", "PAGO TARJETA VISA", -450_000)])
        self.assertEqual(self.unpaid(), {VISA: 0, ("visa", "USD"): 100})
        (payment,) = self.status()["unallocated_payments"]
        self.assertEqual((payment["amount"], payment["reason"]), (150_000, "other_currency"))

    def test_c2_7_payment_leaves_installments_unchanged(self):
        self.card("2026-07-20", [("2026-07-05", "MUEBLES", -300_000)],
                  upcoming=[{"month": "2026-08", "amount": 90_000.0, "currency": "ARS",
                             "card_network": "visa", "statement_close_date": "2026-07-20"}])
        self.account("2026-08-31", [("2026-08-05", "PAGO TARJETA VISA", -300_000)])
        with db.fresh_connection(self.db_path) as conn:
            summary = get_debt_summary(conn)
        self.assertEqual(summary["upcoming_installments"]["by_currency"], {"ARS": 90_000})
        self.assertEqual(summary["total_debt"]["by_currency"], {"ARS": 90_000})


class TestEdgeCases(_Case):
    def test_payment_of_a_statement_that_was_never_loaded_is_ignored(self):
        self.july(("2026-07-03", "SU PAGO EN PESOS", 999_000))
        self.account("2026-07-31", [("2026-07-03", "PAGO TARJETA VISA", -999_000)])
        self.assertEqual(self.unpaid(), {VISA: 300_000})

    def test_early_payment_reduces_the_next_statement(self):
        self.july()
        self.account("2026-08-31", [
            ("2026-08-05", "PAGO TARJETA VISA", -300_000), ("2026-08-15", "PAGO TARJETA VISA", -20_000)])
        self.card("2026-08-20", [("2026-08-10", "KIOSCO", -50_000)])
        self.assertEqual(self.unpaid(), {VISA: 30_000})

    def test_missing_statement_restarts_the_balance_and_is_reported(self):
        self.july()
        self.card("2026-09-20", [("2026-09-10", "KIOSCO", -50_000)])
        card = self.status()["cards"][0]
        self.assertEqual((card["unpaid"], card["missing_statement_after"]), (50_000, "2026-07-20"))

    def test_other_bank_other_network_and_own_transfers_do_not_reduce_the_card(self):
        self.july()
        self.account("2026-08-31", [("2026-08-05", "PAGO TARJETA VISA", -300_000)], bank="galicia")
        self.account("2026-08-31", [
            ("2026-08-05", "PAGO TARJETA MASTERCARD", -300_000),
            ("2026-08-05", "TRANSFERENCIA A CUENTA PROPIA", -300_000)])
        self.assertEqual(self.unpaid(), {VISA: 300_000})
        self.assertEqual(
            [p["reason"] for p in self.status()["unallocated_payments"]], ["card_not_loaded"] * 2
        )

    def test_balances_list_their_statement_and_payment_sources(self):
        statement = self.july()
        bank = self.account("2026-08-31", [("2026-08-05", "PAGO TARJETA VISA", -300_000)])
        (card,) = self.status()["cards"]
        self.assertEqual(card["source_files"], [statement])
        self.assertEqual(card["payments"][0]["source_files"], [bank])
        self.assertEqual(card["payments"][0]["applied"], 300_000)


if __name__ == "__main__":
    unittest.main()
