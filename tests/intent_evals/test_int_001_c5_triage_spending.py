"""INT-001 c5: Triage opens on spending; Transfer and Salary categories set the flow type."""

from __future__ import annotations

import importlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from data_analysis.analysis import get_budget_status, get_cash_flow_summary
from data_load.categorize import categorize_single_transaction
from data_load.orchestrator import run_intake
from db import db

EMPLOYER = "ACME SOFTWARE"


class TestTriageSpending(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = str(Path(self._tmp.name) / "t.db")
        patcher = mock.patch.object(db, "DB_PATH", self.db_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = importlib.import_module("web_app.app").app.test_client()

    def load(self, *movements, account_type="account"):
        rows = [
            {
                "bank": "santander", "account_type": account_type, "account_name": None,
                "card_network": "visa" if account_type == "tdc" else None, "close_date": "2026-07-31",
                "date": "2026-07-10", "description": description, "amount": float(amount),
                "currency": "ARS", "installment": None,
            }
            for description, amount in movements
        ]
        name = os.urandom(4).hex()
        with (
            mock.patch("data_load.orchestrator.identify_bank", return_value={"bank": "santander"}),
            mock.patch("data_load.orchestrator.extract_statement_data",
                       return_value={"close_date": "2026-07-31", "transactions": rows}),
        ):
            run_intake("x.pdf", file_id=name, filename=name, db_path=self.db_path)

    def triage(self):
        rows = self.client.get("/api/transactions?uncategorized=true&limit=500").get_json()
        groups = {"spending": {}, "other": {}}
        for row in rows:
            groups[row["triage_group"]][row["description"]] = row["id"]
        return groups

    def stored(self, description):
        with db.fresh_connection() as conn:
            return dict(conn.execute(
                "SELECT * FROM transactions WHERE description = ?", (description,)).fetchone())

    def totals(self):
        with db.fresh_connection() as conn:
            totals = get_cash_flow_summary(conn, month="2026-07")["totals"]["by_currency"].get("ARS", {})
        return totals.get("income", 0), totals.get("expenses", 0)

    def patch(self, txn_id, **body):
        return self.client.patch(f"/api/transactions/{txn_id}", json=body)

    def rule(self, **body):
        return self.client.post("/api/category_rules", json={"match_type": "keyword", **body})

    def test_c5_1_only_spending_is_in_the_first_list(self):
        self.load(("KIOSCO", -100), ("TRANSFERENCIA A TERCEROS", -500), ("TRANSFERENCIA RECIBIDA", 700),
                  ("ACREDITAMIENTO VARIOS", 50), ("SUSCRIPCION FCI FIMA", -300),
                  ("COMISION TRANSFERENCIA", -5), ("REINTEGRO PROMO", 10))
        self.load(("TRANSFER HOTEL", -80), account_type="tdc")
        groups = self.triage()
        self.assertEqual(set(groups["spending"]),
                         {"KIOSCO", "COMISION TRANSFERENCIA", "REINTEGRO PROMO", "TRANSFER HOTEL"})
        self.assertEqual(set(groups["other"]), {"TRANSFERENCIA A TERCEROS", "TRANSFERENCIA RECIBIDA",
                                                "ACREDITAMIENTO VARIOS", "SUSCRIPCION FCI FIMA"})
        self.assertEqual(self.totals(), (750, 675))  # hiding a row changes no total

    def test_c5_2_and_6_transfer_category_leaves_the_budget_and_can_be_undone(self):
        self.load(("TRANSFERENCIA A TERCEROS", -500), ("TRANSFERENCIA RECIBIDA", 700))
        for txn_id in self.triage()["other"].values():
            self.assertEqual(self.patch(txn_id, category="Transfer").status_code, 200)
        self.assertEqual(self.triage(), {"spending": {}, "other": {}})
        self.assertEqual(self.totals(), (0, 0))
        with db.fresh_connection() as conn:
            self.assertTrue(all(g["actual"] == 0 for g in get_budget_status(conn, month="2026-07")["macro_groups"]))
        row = self.stored("TRANSFERENCIA A TERCEROS")
        self.assertEqual((row["flow_type"], row["excluded_from_budget"]), ("transfer", 1))
        self.assertEqual(self.patch(row["id"], category="Housing/Rent").status_code, 200)
        self.assertEqual(self.totals(), (0, 500))

    def test_c5_3_transfer_rule_applies_to_existing_rows_but_not_overrides(self):
        self.load(("TRANSFERENCIA A TERCEROS PEREZ", -500), ("TRANSF A PEREZ ALQUILER X", -900))
        kept = self.stored("TRANSF A PEREZ ALQUILER X")["id"]
        self.patch(kept, category="Leisure", flow_type="expense")
        response = self.rule(pattern="perez", category="Transfer", apply_to_existing=True, on_conflict="keep_both")
        self.assertIn(response.status_code, (200, 201), response.get_json())
        self.assertEqual(self.stored("TRANSFERENCIA A TERCEROS PEREZ")["flow_type"], "transfer")
        self.assertEqual(self.totals(), (0, 900))

    def test_c5_4_transfer_with_another_flow_type_is_rejected(self):
        self.load(("TRANSFERENCIA A TERCEROS", -500))
        txn_id = self.triage()["other"]["TRANSFERENCIA A TERCEROS"]
        for response in (self.patch(txn_id, category="Transfer", flow_type="expense"),
                         self.rule(pattern="terceros", category="Transfer", flow_type="expense")):
            self.assertEqual(response.status_code, 400)
            self.assertIn("Transfer", response.get_json()["error"])

    def test_c5_5_salary_rule_covers_every_payment_from_an_employer(self):
        first = [(f"TRANSFERENCIA DE {EMPLOYER} SA", 1_000), (f"REINTEGRO {EMPLOYER}", 20)]
        self.load(*first)
        response = self.rule(pattern=EMPLOYER, category="Salary", apply_to_existing=True)
        self.assertIn(response.status_code, (200, 201), response.get_json())
        self.load((f"CREDITO INMEDIATO {EMPLOYER} 123", 300))
        self.assertEqual(self.triage(), {"spending": {}, "other": {}})
        self.assertEqual(self.totals(), (1_320, 0))
        self.assertEqual(self.stored(f"REINTEGRO {EMPLOYER}")["category"], "Salary")

    def test_salary_paid_out_stays_visible_as_an_expense(self):
        rules = [{"pattern": EMPLOYER, "match_type": "keyword", "category": "Salary",
                  "macro_group": None, "flow_type": None, "priority": 1, "enabled": 1}]
        for amount, flow in ((100.0, "income"), (-100.0, "expense")):
            result = categorize_single_transaction(
                f"TRANSF {EMPLOYER}", amount=amount, account_type="savings", rules=rules)
            self.assertEqual((result["category"], result["flow_type"]), ("Salary", flow))


if __name__ == "__main__":
    unittest.main()
