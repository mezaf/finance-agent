"""INT-003 c2: investment principal is neither spending nor income."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from data_analysis.analysis import get_budget_status, get_cash_flow_summary
from data_load.categorize import categorize_single_transaction, reapply_category_rules
from data_load.orchestrator import run_intake
from db import db

SAVINGS = "20% Savings & Invest"
MONTH = [
    ("ACREDITAMIENTO HABERES", 2_000_000),
    ("ALQUILER", -1_000_000),
    ("TRANSFERENCIA BALANZ CAPITAL", -600_000),
    ("SUSCRIPCION FCI FIMA", -300_000),
    ("RESCATE FCI FIMA", 300_000),
]


class _Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = str(Path(self._tmp.name) / "t.db")

    def load(self, movements, currency="ARS"):
        rows = [
            {
                "bank": "santander", "account_type": "account", "account_name": None,
                "card_network": None, "close_date": "2026-07-31", "date": "2026-07-10",
                "description": description, "amount": float(amount), "currency": currency,
                "installment": None,
            }
            for description, amount in movements
        ]
        name = os.urandom(4).hex()
        with (
            patch("data_load.orchestrator.identify_bank", return_value={"bank": "santander"}),
            patch("data_load.orchestrator.extract_statement_data",
                  return_value={"close_date": "2026-07-31", "transactions": rows}),
        ):
            run_intake("x.pdf", file_id=name, filename=name, db_path=self.db_path)

    def connect(self):
        return db.fresh_connection(self.db_path)

    def totals(self, currency="ARS"):
        with self.connect() as conn:
            return get_cash_flow_summary(conn, month="2026-07")["totals"]["by_currency"].get(currency, {})

    def savings(self, currency="ARS", **kwargs):
        with self.connect() as conn:
            groups = get_budget_status(conn, month="2026-07", **kwargs)["macro_groups"]
        return next(g["actual"] for g in groups if g["macro_group"] == SAVINGS and g["currency"] == currency)

    def triage(self):
        with self.connect() as conn:
            return {r["description"]: r["id"] for r in db.list_transactions(conn, uncategorized_only=True)}


class TestCashFlowAndBudget(_Case):
    def test_c2_1_and_2_moves_do_not_touch_income_or_expenses(self):
        self.load(MONTH)
        totals = self.totals()
        self.assertEqual((totals["income"], totals["expenses"]), (2_000_000, 1_000_000))
        self.assertEqual(totals["savings_rate"], 50.0)
        self.assertEqual(self.savings(), 600_000)

    def test_c2_3_redemptions_above_contributions_show_zero(self):
        self.load(MONTH + [("RESCATE FCI FIMA 2", 900_000)])
        self.assertEqual(self.savings(), 0)
        self.assertEqual(self.totals()["income"], 2_000_000)

    def test_c2_4_costs_and_yields_keep_their_meaning(self):
        self.load([("COMISION BALANZ", -5_000), ("DIVIDENDOS BALANZ", 20_000)])
        totals = self.totals()
        self.assertEqual((totals["income"], totals["expenses"]), (20_000, 5_000))
        self.assertEqual(self.savings(), 0)

    def test_standalone_events_net_against_bank_rows(self):
        self.load(MONTH)
        with self.connect() as conn:
            holding = db.create_investment(
                conn, name="Fund", vehicle_type="stock", currency="ARS", cost_basis=500_000,
                current_value=500_000,
            )
            for kind, amount in (("contribution", 100_000), ("withdrawal", 250_000)):
                db.record_investment_event(
                    conn, investment_id=holding["id"], event_date="2026-07-15",
                    event_type=kind, amount=amount,
                )
            conn.commit()
        self.assertEqual(self.savings(), 450_000)

    def test_c2_8_currencies_stay_separate_and_conversion_shows_the_rate(self):
        self.load(MONTH)
        self.load([("TRANSFERENCIA BALANZ", -100), ("ACREDITAMIENTO HABERES", 1_000)], currency="USD")
        self.assertEqual((self.savings("ARS"), self.savings("USD")), (600_000, 100))
        self.assertEqual(self.totals("USD").get("expenses", 0), 0)  # no USD income or spend in this month
        with self.connect() as conn:
            db.upsert_fx_rate(conn, as_of_date="2026-07-31", ars_per_usd_mep=1000.0)
            conn.commit()
            status = get_budget_status(conn, month="2026-07", convert_to="USD")
        self.assertEqual(self.savings("USD", convert_to="USD"), 700)
        self.assertEqual(status["fx_applied"]["rate"], 1000.0)
        self.assertIn("2026-07-31", str(status["fx_applied"]))


class TestClassification(unittest.TestCase):
    def flow(self, description, amount, account_type="savings"):
        return categorize_single_transaction(
            description, amount=amount, account_type=account_type
        )["flow_type"]

    def test_direction_and_exceptions(self):
        for description, amount, expected in (
            ("CONSTITUCION PLAZO FIJO", -1, "investment_move"),
            ("VENCIMIENTO PLAZO FIJO CAPITAL E INTERESES", 1, "investment_move"),
            ("ACREDITACION INTERESES PLAZO FIJO", 1, "income"),
            ("DEVOLUCION SUSCRIPCION FCI", 1, "investment_move"),
            ("DIVIDENDOS BALANZ CAPITAL", 1, "income"),
            ("CUPÓN BONOS AL30", 1, "income"),
            ("IMPUESTO LEY 25413 BALANZ", -1, "expense"),
            ("COMISIÓN RESCATE FCI", -1, "expense"),
            ("BONIFICACION COMISION BALANZ", 1, "refund"),
            ("CAUCION SEGUROS ZURICH", -1, "expense"),
        ):
            for account_type in ("savings", "wallet"):
                with self.subTest(description=description, account_type=account_type):
                    self.assertEqual(self.flow(description, amount, account_type), expected)

    def test_card_charges_are_not_investment_moves(self):
        self.assertEqual(self.flow("IOL SUSCRIPCION", -1, "tdc"), "expense")
        self.assertEqual(self.flow("IOL SUSCRIPCION", 1, "tdc"), "refund")


class TestTriage(_Case):
    def setUp(self):
        super().setUp()
        self.load(MONTH)
        from web_app import app as app_module

        patcher = patch.object(db, "DB_PATH", self.db_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = app_module.app.test_client()

    def _holding(self):
        with self.connect() as conn:
            holding = db.create_investment(
                conn, name="Fund", vehicle_type="stock", currency="ARS",
                cost_basis=1_000_000, current_value=1_000_000,
            )
            conn.commit()
        return holding["id"]

    def _value(self, holding_id):
        with self.connect() as conn:
            return db.get_investment_by_id(conn, holding_id)["current_value"]

    def test_c2_5_and_6_confirm_or_link_leaves_triage_and_keeps_credit(self):
        queue = self.triage()
        broker, fund_in, fund_out = (d for d, _ in MONTH[2:])
        self.assertLessEqual({broker, fund_in, fund_out}, set(queue))

        holding = self._holding()
        for description, body in (
            (broker, {"flow_type": "investment_move"}),
            (fund_in, {"investment_id": holding}),
            (fund_out, {"investment_id": holding}),
        ):
            response = self.client.patch(f"/api/transactions/{queue[description]}", json=body)
            self.assertEqual(response.status_code, 200, response.get_json())
            self.assertNotIn(description, self.triage())
            self.assertEqual(self.savings(), 600_000)

    def test_linking_a_redemption_reduces_the_holding(self):
        holding, txn_id = self._holding(), self.triage()["RESCATE FCI FIMA"]
        for _ in range(2):
            self.client.patch(f"/api/transactions/{txn_id}", json={"investment_id": holding})
            self.assertEqual(self._value(holding), 700_000)
        self.client.patch(f"/api/transactions/{txn_id}", json={"investment_id": None})
        self.assertEqual(self._value(holding), 1_000_000)


class TestExistingDatabase(_Case):
    def _downgrade_to_v9(self, edited_priority=None):
        """Rebuild the state a v9 user has: original rules and rows classified by them."""
        with self.connect() as conn:
            conn.execute("DELETE FROM category_rules WHERE priority IN (65, 66)")
            conn.execute("UPDATE category_rules SET flow_type = NULL WHERE priority IN (70, 75)")
            if edited_priority:
                conn.execute(
                    "UPDATE category_rules SET category = 'Savings' WHERE priority = ?", (edited_priority,)
                )
            conn.execute(
                "UPDATE transactions SET flow_type = CASE WHEN amount > 0 THEN 'income' ELSE 'expense' END"
            )
            conn.execute("PRAGMA user_version = 9")
            conn.commit()

    def _rules(self):
        with self.connect() as conn:
            return [
                tuple(r) for r in conn.execute(
                    "SELECT pattern, match_type, category, macro_group, flow_type, priority "
                    "FROM category_rules ORDER BY priority, id"
                )
            ]

    def _migrate_and_reapply(self):
        with self.connect() as conn:
            db.init_db(conn)
            reapply_category_rules(conn, uncategorized_only=False, reembed=False)

    def test_upgraded_rules_equal_a_fresh_install_and_history_changes_only_on_request(self):
        self.load(MONTH)
        self._downgrade_to_v9()
        with self.connect() as conn:
            db.init_db(conn)
        self.assertEqual(self._rules(), sorted(db.DEFAULT_CATEGORY_RULES, key=lambda r: r[5]))
        self.assertEqual(self.totals()["expenses"], 1_900_000)
        self._migrate_and_reapply()
        self.assertEqual(self.totals()["expenses"], 1_000_000)

    def test_c2_7_edited_rule_and_override_survive(self):
        self.load(MONTH)
        self._downgrade_to_v9(edited_priority=75)
        with self.connect() as conn:
            txn_id = conn.execute(
                "SELECT id FROM transactions WHERE description = 'SUSCRIPCION FCI FIMA'"
            ).fetchone()["id"]
            db.update_transaction_override(conn, txn_id, category="Leisure", flow_type="expense")
            before = db.get_transaction_by_id(conn, txn_id)
        edited = [r for r in self._rules() if r[5] == 75]
        self._migrate_and_reapply()
        self.assertEqual([r for r in self._rules() if r[5] == 75], edited)
        with self.connect() as conn:
            self.assertEqual(db.get_transaction_by_id(conn, txn_id), before)


if __name__ == "__main__":
    unittest.main()
