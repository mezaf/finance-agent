"""INT-003 c10, INT-004 c4, INT-007 c5: one meaning for savings plans, card bills, and categories."""

from __future__ import annotations

import re
from pathlib import Path

from data_analysis import analysis
from data_analysis.assistant import _CATEGORY_ES, _parse, answer_question
from data_analysis.card_debt import get_card_balances
from data_load.categorize import CATEGORY_TO_MACRO_GROUP, SAVINGS_PLAN_CATEGORIES
from db import db
from tests.intent_evals import test_int_003_c6_month_close as month_close

STATE_JS = (Path(__file__).resolve().parents[2] / "web_app/frontend_static/js/state.js").read_text(encoding="utf-8")


class OneMeaningTest(month_close.TestMonthClose):
    """Uses the helpers of the month closing evals, not their tests."""

    def run_sql(self, sql, *params):
        with db.fresh_connection() as conn:
            conn.execute(sql, params)
            conn.commit()

    def query(self, function, *args, **kwargs):
        with db.fresh_connection() as conn:
            return function(conn, *args, **kwargs)

    def load_month_with_plans(self):
        self.load("bank", [("2026-10-01", "ACME HABERES", 5000)])
        self.card("visa", [("2026-10-05", "COTO", -1000), ("2026-10-06", "ZURICH VIDA", -200),
                           ("2026-10-07", "TOYOTA PLAN", -300)])

    # INT-003 c10
    def test_c10_1_plans_are_savings_not_expenses(self):
        self.load_month_with_plans()
        flow = self.query(analysis.get_cash_flow_summary, month="2026-10")["totals"]["by_currency"]["ARS"]
        self.assertEqual((flow["income"], flow["expenses"], flow["net_savings"], flow["savings_rate"]),
                         (5000.0, 1000.0, 4000.0, 80.0))
        macros = {m["macro_group"]: m["actual"]
                  for m in self.query(analysis.get_budget_status, month="2026-10")["macro_groups"]}
        self.assertEqual(macros["20% Savings & Invest"], 500.0)
        self.assertEqual(macros["70% Needs/Fixed Pays"], 1000.0)

    def test_c10_2_the_bill_and_the_base_still_include_them(self):
        self.load_month_with_plans()
        month = self.month("2026-11")
        self.assertEqual(month["to_pay"], 1500.0)
        base = {i["name"]: i["amount"] for i in month["base"]["items"]}
        self.assertEqual((base["Retirement plans"], base["Toyota Plan"]), (200.0, 300.0))

    def test_c10_3_chart_and_assistant_give_the_same_total(self):
        self.load_month_with_plans()
        chart = self.query(analysis.get_monthly_expenses, month="2026-10")
        self.assertIn("1000.0", str(chart))
        self.assertNotIn("1500.0", str(chart))
        reply = self.query(answer_question, "How much did I spend in October 2026?")["reply"]
        self.assertIn("You spent ARS 1,000.00", reply)
        self.assertIn("leaves out ARS 500.00", reply)
        reply = self.query(answer_question, "¿Cuánto gasté en seguro de vida en octubre 2026?")["reply"]
        self.assertIn("ARS 200.00", reply)

    # INT-004 c5: a card's own payment credit is a neutral payment, never a refund or Triage item
    def test_int_004_c5_1_payment_credit_is_neutral_with_or_without_the_bank_debit(self):
        from data_load.categorize import categorize_single_transaction
        paid = categorize_single_transaction("SU PAGO", amount=117519.40, account_type="tdc")
        self.assertEqual((paid["category"], paid["flow_type"], paid["excluded_from_budget"]),
                         ("Payment", "transfer", True))
        usd = categorize_single_transaction("SU PAGO EN USD", amount=19.99, account_type="tdc")
        self.assertEqual(usd["category"], "Payment")
        refund = categorize_single_transaction("DEVOLUCION COMPRA", amount=500, account_type="tdc")
        self.assertEqual(refund["flow_type"], "refund")

        self.card("visa", [("2026-10-05", "COTO", -1000), ("2026-10-20", "SU PAGO", 400)])
        flow = self.query(analysis.get_cash_flow_summary, month="2026-10")["totals"]["by_currency"]["ARS"]
        self.assertEqual(flow["expenses"], 1000.0)  # the payment does not reduce spending
        with db.fresh_connection() as conn:
            triage = conn.execute(
                "SELECT COUNT(*) FROM transactions WHERE category = 'Other/Uncategorized' "
                "AND description = 'SU PAGO'"
            ).fetchone()[0]
        self.assertEqual(triage, 0)

    def test_int_004_c5_2_payments_stored_before_the_rule_are_fixed(self):
        from data_load.transfers import reconcile_transfers
        self.card("visa", [("2026-10-05", "COTO", -1000), ("2026-10-20", "SU PAGO", 400)])
        self.run_sql("UPDATE transactions SET category='Other/Uncategorized', flow_type='refund', "
                     "excluded_from_budget=0, macro_group='10% Leisure & Others' WHERE description='SU PAGO'")
        with db.fresh_connection() as conn:
            reconcile_transfers(conn)
            conn.commit()
            row = conn.execute("SELECT category, flow_type, excluded_from_budget FROM transactions "
                               "WHERE description='SU PAGO'").fetchone()
        self.assertEqual(tuple(row), ("Payment", "transfer", 1))

    # INT-003 c11: dollars are not income; the ARS that lands from a dollar sale is
    def test_c11_1_dollar_credits_are_not_income(self):
        self.load("bank", [("2026-10-01", "ACME HABERES", 5000), ("2026-10-02", "ACME FREELANCE", 300)])
        self.load("usd", [("2026-10-03", "ACME USD", 200)], currency="USD")
        flow = self.query(analysis.get_cash_flow_summary, month="2026-10")["totals"]["by_currency"]
        self.assertEqual(flow["ARS"]["income"], 5300.0)
        self.assertEqual(flow.get("USD", {}).get("income", 0.0), 0.0)

    # INT-004 c4
    def test_int_004_c4_1_a_statement_without_network_is_the_same_card(self):
        self.card("old", [("2026-09-20", "COTO", -700)], close="2026-10-01", network=None)
        self.card("new", [("2026-10-20", "COTO", -900)], close="2026-10-29")
        october, november = self.month("2026-10"), self.month("2026-11")
        self.assertEqual([b["name"] for b in october["bills"] + november["bills"]], ["BBVA Visa"] * 2)
        notes = {c["item"]: c["note"] for c in november["checks"]}
        self.assertIsNone(notes["statements_loaded"])

    def test_int_004_c4_2_a_paid_mark_on_it_still_reaches_the_debt(self):
        self.card("old", [("2026-09-20", "COTO", -700)], close="2026-10-01", network=None)
        self.card("new", [("2026-10-20", "COTO", -900)], close="2026-10-29")
        bill = self.month("2026-10")["bills"][0]
        self.assertEqual(bill["id"], "bbva||2026-10-01")  # marks saved before keep working
        self.send("patch", "card_bills", {"id": bill["id"], "paid": True})
        self.assertTrue(self.month("2026-10")["bills"][0]["paid"])
        self.assertEqual(self.unpaid(), {"ARS": 900.0})

    def test_int_004_c4_3_two_cards_that_close_together_stay_apart(self):
        self.card("a", [("2026-10-20", "COTO", -700)], close="2026-10-27", network=None)
        self.card("b", [("2026-10-20", "COTO", -900)], close="2026-10-29")
        self.assertEqual(sorted(b["name"] for b in self.month("2026-11")["bills"]), ["BBVA Visa", "BBVA card"])

    def test_int_004_c4_4_both_screens_add_up_the_same_rows(self):
        self.card("visa", [("2026-10-05", "COTO", -1000), ("2026-10-06", "FARMACIA", -300),
                           ("2026-10-07", "KIOSCO", 800)])
        self.run_sql("UPDATE transactions SET excluded_from_budget = 1 WHERE description = 'FARMACIA'")
        self.run_sql("UPDATE transactions SET category = 'Payment', flow_type = 'expense' "
                     "WHERE description = 'KIOSCO'")
        self.assertEqual(self.month("2026-11")["to_pay"], 1300.0)
        with db.fresh_connection() as conn:
            balances = get_card_balances(conn, as_of_date="2026-10-30")
        self.assertEqual({b["statement_charges"] for b in balances["cards"]}, {1300.0})

    def unpaid(self):
        with db.fresh_connection() as conn:
            balances = get_card_balances(conn, as_of_date="2026-12-30")
        return {b["currency"]: b["unpaid"] for b in balances["cards"]}

    # INT-007 c5
    def test_int_007_c5_1_every_module_knows_every_category(self):
        def names(start):
            block = STATE_JS.split(start, 1)[1].split("};", 1)[0]
            return re.findall(r'^\s*"([^"]+)":\s*(.+?),?$', block, re.M)

        colors = dict(names("const CATEGORY_COLORS = {"))
        self.assertEqual(set(colors), set(CATEGORY_TO_MACRO_GROUP))
        spending = [colors[c] for c in CATEGORY_TO_MACRO_GROUP if c not in ("Salary", "Transfer")]
        self.assertEqual(len(set(spending)), len(spending), "two categories share a color")
        groups = {name: "Outside Budget" if value == "OUTSIDE_BUDGET_GROUP" else value.strip('"')
                  for name, value in names("let categoryToMacroMap = {")}
        self.assertEqual(groups, CATEGORY_TO_MACRO_GROUP)
        self.assertLessEqual(set(SAVINGS_PLAN_CATEGORIES), set(CATEGORY_TO_MACRO_GROUP))
        self.assertEqual(set(CATEGORY_TO_MACRO_GROUP) - set(_CATEGORY_ES), {"Salary", "Transfer"})

    def test_int_007_c5_2_a_target_without_spending_is_in_its_group(self):
        with db.fresh_connection() as conn:
            for name in ("House Loan", "Car Plan"):
                db.upsert_budget_target(conn, scope_type="category", scope_name=name, target_amount=100)
            conn.commit()
        rows = self.query(analysis.get_budget_status, month="2026-10")["categories"]
        self.assertEqual({r["category"]: r["macro_group"] for r in rows},
                         {c: CATEGORY_TO_MACRO_GROUP[c] for c in ("House Loan", "Car Plan")})

    def test_int_007_c5_3_the_assistant_understands_them_without_movements(self):
        for text, category in (
            ("How much on house loan", "House Loan"), ("¿Cuánto gasté en hipoteca?", "House Loan"),
            ("How much on Car Plan", "Car Plan"), ("¿Cuánto gasté en Toyota?", "Car Plan"),
            ("¿Cuánto gasté en plan de ahorro?", "Car Plan"),
            ("How much on Retirement & Life Insurance", "Retirement & Life Insurance"),
            ("¿Cuánto gasté en Zurich?", "Retirement & Life Insurance"),
        ):
            parsed = _parse(text, {})
            self.assertEqual((parsed.categories, parsed.unknown), ([category], []), text)
        self.assertEqual(_parse("¿Cuánto gasté en seguros?", {}).categories, ["Insurance"])


# Only this file's tests run here; the inherited ones run in their own file
for _name in [n for n in dir(month_close.TestMonthClose) if n.startswith("test_")]:
    setattr(OneMeaningTest, _name, None)
