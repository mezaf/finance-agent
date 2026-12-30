"""INT-007 c2: the assistant answers the question asked, from the dashboard's own numbers."""

from __future__ import annotations

import importlib
import os
import re
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from data_analysis.analysis import (
    answer_chat_query,
    get_budget_status,
    get_cash_flow_summary,
    get_debt_summary,
    get_net_worth,
)
from data_analysis.assistant import _parse
from data_load.categorize import CATEGORY_TO_MACRO_GROUP
from db import db

AMOUNT = re.compile(r"\d[\d,]*\.\d{2}")


def _txn(date, description, amount, category, account_type="tdc", currency="ARS", flow=None):
    return {
        "account_type": account_type, "card_network": "visa" if account_type == "tdc" else None,
        "close_date": f"{date[:8]}28", "date": date, "description": description, "amount": float(amount),
        "currency": currency, "installment": None, "category": category,
        "macro_group": CATEGORY_TO_MACRO_GROUP.get(category, "70% Needs/Fixed Pays"),
        "flow_type": flow or ("expense" if amount < 0 else "refund"),
        "excluded_from_budget": False, "embedding": [0.1] * 384,
    }


class _Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = str(Path(self._tmp.name) / "t.db")
        # c2-8: Gemini is configured, but any use of it fails the test
        for patcher in (
            mock.patch.object(db, "DB_PATH", self.db_path),
            mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
            mock.patch("data_load.extractor.genai", mock.Mock(**{"Client.side_effect": AssertionError("Gemini was called")})),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        with db.fresh_connection(self.db_path) as conn:
            db.init_db(conn)
        self.client = importlib.import_module("web_app.app").app.test_client()

    def load(self, name, bank, *transactions, upcoming=()):
        db.write_intake_payload(
            file_name=name, bank=bank, file_id=name, transactions=list(transactions),
            upcoming_installments=list(upcoming), db_path=self.db_path,
        )

    def ask(self, question, *earlier):
        with db.fresh_connection(self.db_path) as conn:
            return answer_chat_query(conn, question, [{"role": "user", "text": text} for text in earlier])

    def compute(self, function, **kwargs):
        with db.fresh_connection(self.db_path) as conn:
            return function(conn, **kwargs)

    def assert_no_total(self, question, *earlier):
        body = self.ask(question, *earlier)
        self.assertNotRegex(body["reply"], AMOUNT, question)
        self.assertEqual(body["supporting_data"], [], question)
        return body


class TestSteamOnly(_Case):
    def setUp(self):
        super().setUp()
        self.load("steam.pdf", "bbva",
                  _txn("2026-07-03", "STEAM", -100_000, "Leisure"),
                  _txn("2026-07-04", "STEAM", -100, "Leisure", currency="USD"),
                  _txn("2026-07-05", "STEAM", 50_000, "Leisure"))

    def test_c2_1_missing_category_never_shows_another_amount(self):
        body = self.assert_no_total("¿Cuánto gasté en supermercado en julio 2026?")
        self.assertIn("No encontré gastos de Supermercado en julio de 2026", body["reply"])
        self.assertNotIn("STEAM", body["reply"].upper())

    def test_c2_7_fallback_route_nets_refunds_and_separates_currencies(self):
        for prompt in ("How much did I spend?", "gastos", "Which leisure spends are easier to remove?",
                       "Show me my spending", "¿Cuánto gasté en ocio?"):
            response = self.client.post("/api/analysis_query", json={"prompt": prompt})
            self.assertEqual(response.status_code, 200)
            body = response.get_json()
            self.assertIn("ARS 50,000.00", body["answer_summary"], prompt)
            self.assertIn("USD 100.00", body["answer_summary"], prompt)
            text = response.get_data(as_text=True).replace(",", "")
            for wrong in ("100100", "150100", "150000"):
                self.assertNotIn(wrong, text, prompt)

    def test_fallback_route_rejects_empty_prompts(self):
        for payload in ({}, [], {"prompt": 5}, {"prompt": " "}):
            self.assertEqual(self.client.post("/api/analysis_query", json=payload).status_code, 400)

    def test_largest_charge_is_reported_per_currency(self):
        reply = self.ask("What is my largest expense in July 2026?")["reply"]
        self.assertIn("STEAM, ARS 100,000.00", reply)
        self.assertIn("STEAM, USD 100.00", reply)


class TestAllTopics(_Case):
    def setUp(self):
        super().setUp()
        self.load("visa.pdf", "bbva",
                  _txn("2026-07-02", "COTO", -50_000, "Supermarket"),
                  _txn("2026-07-08", "NETFLIX", -9_000, "Streaming"),
                  upcoming=[{"month": "2026-08", "amount": 12_000.0}])
        self.load("bank.pdf", "mercado_pago",
                  _txn("2026-07-02", "DIA", -30_000, "Supermarket", "checking"),
                  _txn("2026-07-06", "VET", -7_000, "Mascotas", "account"),
                  _txn("2026-07-01", "HABERES", 1_000_000, "Income", "checking", flow="income"))
        with db.fresh_connection(self.db_path) as conn:
            account = db.create_account(conn, name="Caja", bank="santander", account_type="savings",
                                        currency="ARS")
            for date, balance in (("2026-06-30", 400_000), ("2026-07-31", 900_000)):
                db.upsert_balance_snapshot(conn, account_id=account["id"], as_of_date=date,
                                           balance=balance, currency="ARS")

    def test_c2_2_spending_covers_all_accounts_and_can_be_limited(self):
        question = "¿Cuánto gasté en supermercado en julio 2026?"
        body = self.ask(question)
        self.assertIn("ARS 80,000.00", body["reply"])
        self.assertIn("todas las cuentas", body["reply"])
        self.assertEqual(body["sources"], ["bank.pdf", "visa.pdf"])
        cards = self.ask("solo con tarjeta", question)
        self.assertIn("ARS 50,000.00", cards["reply"])
        self.assertIn("tarjetas de crédito", cards["reply"])
        self.assertIn("ARS 30,000.00", self.ask("How much did I spend on groceries at Mercado Pago?")["reply"])
        self.assertIn("ARS 30,000.00", self.ask("How much did I spend from my checking account?")["reply"])
        self.assertIn("ARS 37,000.00", self.ask("How much did I spend from my bank accounts?")["reply"])

    def test_spending_matches_the_dashboard(self):
        flow = self.compute(get_cash_flow_summary, month="2026-07")
        body = self.ask("How much did I spend in July 2026?")
        self.assertEqual(body["supporting_data"]["totals"][0]["total"],
                         flow["totals"]["by_currency"]["ARS"]["expenses"])

    def test_c2_3_debt_matches_the_dashboard(self):
        total = self.compute(get_debt_summary)["total_debt"]["by_currency"]
        self.assertGreater(total["ARS"], 0)
        body = self.ask("¿Cuánto debo en total?")
        self.assertEqual(body["supporting_data"]["total_debt"], total)
        self.assertIn(f"ARS {total['ARS']:,.2f}", body["reply"])
        self.assertIn("ARS 12,000.00", self.ask("¿Cuánto debo en cuotas?")["reply"])

    def test_c2_4_net_worth_matches_the_dashboard_in_both_languages(self):
        for as_of, suffix_es, suffix_en in ((None, "", ""), ("2026-06-30", " en junio 2026", " in June 2026")):
            value = self.compute(get_net_worth, as_of_date=as_of)["net_worth"]["by_currency"]
            spanish = self.ask(f"¿Cuál es mi patrimonio neto{suffix_es}?")
            english = self.ask(f"What is my net worth{suffix_en}?")
            for body, language, word in ((spanish, "es", "patrimonio neto"), (english, "en", "net worth")):
                self.assertEqual(body["supporting_data"]["net_worth"], value)
                self.assertIn(f"ARS {value['ARS']:,.2f}", body["reply"])
                self.assertIn(word, body["reply"])
                self.assertEqual(body["language"], language)

    def test_c2_5_budget_matches_the_dashboard(self):
        status = self.compute(get_budget_status, month="2026-07")
        for question in ("¿Cuánto me queda del presupuesto?", "How much is left of my budget in July 2026?"):
            body = self.ask(question)
            self.assertEqual(body["supporting_data"]["month"], "2026-07")
            self.assertIn("2026", body["reply"])
            for group in status["macro_groups"]:
                self.assertIn(f"ARS {group['remaining']:,.2f}", body["reply"])

    def test_income_and_savings_match_the_dashboard(self):
        totals = self.compute(get_cash_flow_summary, month="2026-07")["totals"]["by_currency"]["ARS"]
        self.assertIn(f"ARS {totals['income']:,.2f}", self.ask("¿Cuánto gané en julio 2026?")["reply"])
        self.assertIn(f"ARS {totals['net_savings']:,.2f}", self.ask("How much did I save in July 2026?")["reply"])

    def test_c2_6_unknown_words_are_named_and_give_no_total(self):
        self.assertIn("xyz", self.assert_no_total("¿Cuánto gasté en xyz?")["reply"])
        for question in (
            "¿Cuánto gasté sin supermercado?", "How much did I spend on average per month?",
            "How much did I spend a month ago?", "How much did I spend from June?",
            "How much did I spend on July 15?", "How much did I spend on 2026-07-15?",
            "gastos de los últimos 3 meses", "gastos con tarjeta de débito", "What is the weather tomorrow?",
            "patrimoino", "yes",
        ):
            self.assert_no_total(question)
        self.assert_no_total("¿Y en julio?", "¿Cuánto gasté en xyz?")

    def test_filters_a_topic_cannot_apply_are_explained_and_give_no_total(self):
        for question in (
            "¿Cuánto debo en Mercado Pago?", "What is my net worth in 2026?", "ingresos con tarjeta",
            "¿Cuánto gasté hoy?", "¿Cuánto gasté en dólares?", "ingresos y deudas",
            "gastos de junio y julio 2026", "¿Cuánto debo en julio?", "¿Cuánto pagué de tarjeta?",
            "How much do I have in savings?", "¿Cuánto gasté en cuotas?",
        ):
            self.assert_no_total(question)

    def test_every_canonical_category_is_understood_by_name_and_in_spanish(self):
        spanish = {
            "Supermarket": "supermercado", "Utilities": "servicios", "Insurance": "seguros",
            "Housing/Rent": "alquiler", "Health": "salud", "Taxes/Fees": "impuestos", "Leisure": "ocio",
            "Streaming": "streaming", "Food Delivery": "delivery", "Other/Uncategorized": "sin categoría",
            "House Loan": "hipoteca", "Retirement & Life Insurance": "seguro de vida",
            "Car Plan": "plan de ahorro",
        }
        for category in set(CATEGORY_TO_MACRO_GROUP) - {"Salary", "Transfer"}:  # not spending
            for name in {category, spanish.get(category, category)}:
                parsed = _parse(f"How much on {name}", {})
                self.assertEqual(parsed.unknown, [], name)
                if category in spanish:
                    self.assertIn(category, parsed.categories, name)
                else:
                    self.assertTrue(parsed.topics, name)
        self.assertEqual(_parse("streaming", {}).categories, ["Streaming"])
        self.assertIn("ARS 7,000.00", self.ask("¿Cuánto gasté en mascotas?")["reply"])

    def test_follow_ups_keep_the_topic_and_language(self):
        first = "¿Cuánto gasté en streaming en julio 2026?"
        body = self.ask("¿Y en supermercado?", first, "solo con tarjeta")
        self.assertIn("ARS 50,000.00", body["reply"])
        self.assertTrue(body["conversation_context_used"])
        self.assertEqual(self.ask("2026-06", first)["language"], "es")
        # A complete new question does not inherit the previous filters
        body = self.ask("How much did I spend on supermarket?", first, "solo con tarjeta")
        self.assertIn("ARS 80,000.00", body["reply"])
        self.assertFalse(body["conversation_context_used"])

    def test_language_of_short_questions(self):
        for text, language in (("Tengo deudas?", "es"), ("gastos julio", "es"), ("deuda total", "es"),
                               ("cuanto llevo gastado", "es"), ("budget", "en"), ("July expenses", "en"),
                               ("Do I have any debt?", "en")):
            self.assertEqual(_parse(text, {}).language, language, text)

    def test_month_without_year_is_the_most_recent_one(self):
        with mock.patch("data_analysis.assistant.datetime") as clock:
            clock.now.return_value = datetime(2027, 1, 10)
            self.assertEqual(_parse("gastos de julio", {}).periods, ["2026-07"])
            self.assertEqual(_parse("gastos de enero", {}).periods, ["2027-01"])
            self.assertEqual(_parse("gastos del mes pasado", {}).periods, ["2026-12"])

    def test_chat_endpoint_answers_without_gemini(self):
        body = self.client.post("/api/chat", json={"message": "¿Cuánto debo en total?"}).get_json()
        self.assertIn("Debes ARS", body["reply"])


if __name__ == "__main__":
    unittest.main()
