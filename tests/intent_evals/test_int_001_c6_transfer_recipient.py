"""INT-001 c6: BBVA transfers are recognized by the recipient's tax ID (synthetic data only)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from data_load.categorize import categorize_single_transaction, reapply_category_rules
from data_load.extractor import extract_statement_data
from data_load.orchestrator import run_intake
from db import db

BROKER, OTHER = "30111111118", "30222222229"
ACCOUNT = "CA U$S 003-000303/4"


def statement(month, movements, annex, rejected=()):
    """movements: (concept, amount text); annex/rejected: (tax ID, amount text)."""
    value = lambda text: float(text.replace(".", "").replace(",", "."))
    total = sum(value(a) for _, a in movements)
    return "\n".join([
        "Movimientos en cuentas", f"{ACCOUNT} (Caja de Ahorros)",
        "FECHA ORIGEN CONCEPTO DÉBITO CRÉDITO SALDO",
        *(f"02/{month} 100 {concept} -{amount} 1,00" for concept, amount in movements),
        "SALDO AL 28 DE MES 1,00",
        "TOTAL MOVIMIENTOS -" + f"{total:,.2f}".translate(str.maketrans(",.", ".,")) + " 0,00",
        "(*) Ver Legales", "Transferencias",
        f"ENVIADAS ACEPTADAS  (información al: 28/{month}/2026)",
        "FECHA DOCUMENTO / APELLIDO NRO TRANSF REFERENCIA COTIZ.     MON IMPORTE CUENTA ORIGEN",
        *(f"02/{month} {tax_id} 0000000000 VARIOS      u$s {amount} {ACCOUNT}" for tax_id, amount in annex),
        "ENVIADAS RECHAZADAS",
        *(f"02/{month} {tax_id} 0000000000 VARIOS      u$s {amount} {ACCOUNT}" for tax_id, amount in rejected),
        "Legales y avisos",
    ])


class TestTransferRecipient(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db_path = str(Path(tmp.name) / "t.db")
        self.pdf = Path(tmp.name) / "s.pdf"
        self.pdf.write_bytes(b"%PDF-1.4")

    def reading(self, text):
        page = SimpleNamespace(extract_text=lambda: text)
        return mock.patch("data_load.extractor.PdfReader", return_value=SimpleNamespace(pages=[page]))

    def extract(self, *args, **kwargs):
        with self.reading(statement(*args, **kwargs)):
            return extract_statement_data(str(self.pdf), "bbva")["transactions"]

    def load(self, name, text, **kwargs):
        with self.reading(text), mock.patch(
            "data_load.orchestrator.identify_bank", return_value={"bank": "bbva"}
        ):
            return run_intake(str(self.pdf), file_id=name, filename=name, db_path=self.db_path, **kwargs)

    def rows(self):
        with db.fresh_connection(self.db_path) as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM transactions ORDER BY id")]

    def test_c6_1_movement_gets_the_tax_id_without_extra_rows(self):
        rows = self.extract("11", [("TRANSFERENCIA 8120", "4.550,00"), ("PAGO SERVICIO", "20,00")],
                            [(BROKER, "4.550,00"), (OTHER, "20,00")])
        self.assertEqual([r.get("counterparty_id") for r in rows], [BROKER, None])

    def test_c6_2_unclear_or_rejected_transfers_get_no_id(self):
        same = [("TRANSFERENCIA 1", "50,00"), ("TRANSFERENCIA 2", "50,00")]
        cases = {
            "different recipients": (same, [(BROKER, "50,00"), (OTHER, "50,00")], (), None),
            "one entry for two rows": (same, [(BROKER, "50,00")], (), None),
            "same recipient twice": (same, [(BROKER, "50,00")] * 2, (), BROKER),
            "rejected": (same[:1], [], [(BROKER, "50,00")], None),
        }
        for name, (movements, annex, rejected, expected) in cases.items():
            with self.subTest(name):
                rows = self.extract("11", movements, annex, rejected)
                self.assertEqual({r.get("counterparty_id") for r in rows}, {expected})

    def test_c6_3_rule_by_tax_id_covers_later_statements_only_for_that_recipient(self):
        with db.fresh_connection(self.db_path) as conn:
            db.init_db(conn)
            db.create_category_rule(conn, pattern=BROKER, match_type="keyword", category="Transfer",
                                    macro_group="Outside Budget", flow_type="transfer")
        self.load("dec", statement("12", [("TRANSFERENCIA 9", "300,00"), ("TRANSFERENCIA 10", "70,00")],
                                   [(BROKER, "300,00"), (OTHER, "70,00")]))
        self.assertEqual([(r["category"], r["flow_type"], r["excluded_from_budget"]) for r in self.rows()],
                         [("Transfer", "transfer", 1), ("Other/Uncategorized", "expense", 0)])

    def test_partial_number_never_matches_a_tax_id(self):
        for pattern, category in ((BROKER[:6], "Other/Uncategorized"), ("30-11111111-8", "Transfer")):
            rules = [{"pattern": pattern, "match_type": "keyword", "category": "Transfer",
                      "macro_group": None, "flow_type": "transfer", "priority": 1}]
            result = categorize_single_transaction("100 TRANSFERENCIA", amount=-1.0, account_type="savings",
                                                   rules=rules, counterparty_id=BROKER)
            self.assertEqual(result["category"], category)

    def test_c6_4_reprocessing_an_old_row_adds_only_the_id(self):
        text = statement("11", [("TRANSFERENCIA 1", "50,00"), ("TRANSFERENCIA 2", "60,00")],
                         [(BROKER, "50,00"), (BROKER, "60,00")])
        self.load("nov", text)
        with db.fresh_connection(self.db_path) as conn:
            db.update_transaction_override(conn, 1, category="Leisure", flow_type="expense")
            conn.execute("ALTER TABLE transactions DROP COLUMN counterparty_id")
            conn.execute("PRAGMA user_version = 10")
            conn.commit()
        with db.fresh_connection(self.db_path) as conn:
            db.init_db(conn)
        before = self.rows()
        self.assertEqual([r["counterparty_id"] for r in before], [None, None])
        self.assertEqual(self.load("nov", text, reprocess=True)["transactions_written"], 0)
        self.assertEqual(self.rows(), [{**r, "counterparty_id": BROKER} for r in before])

        with db.fresh_connection(self.db_path) as conn:
            db.create_category_rule(conn, pattern=BROKER, match_type="keyword", category="Transfer",
                                    macro_group="Outside Budget", flow_type="transfer")
            reapply_category_rules(conn, reembed=False)
        self.assertEqual([r["category"] for r in self.rows()], ["Leisure", "Transfer"])


if __name__ == "__main__":
    unittest.main()
