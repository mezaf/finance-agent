"""INT-001 c8: the Balanz statement gives the exact pesos received for the user's dollars."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from data_load.balanz import is_balanz_statement, parse_balanz_statement
from data_load.bank import identify_bank
from data_load.categorize import reapply_category_rules
from data_load.orchestrator import run_intake
from db import db

HEADER = """Cuenta Corriente por Concertación del 1/11/2026 al 30/11/2026
Comitente 000000 | ACME PERSONA
"""
FOOTER = "BALANZ CAPITAL VALORES SAU ALyC | Av. Falsa 123 | www.balanz.com"

# Same layout as the real statement, invented numbers
STATEMENT = HEADER + f"""
      Instrumentos
      BONO REP. ARGENTINA USD STEP UP 2030 - AL30 /5921
      Saldo Anterior                                                     0,00      0,0000000000
      Boleto / 101 / COMPRA / 0 / AL30 / usd       8000,00    8000,00 0,5000000000   4000,00   10,00   0,00   -4010,00   2/11/2026   2/11/2026
{FOOTER}
{HEADER}
      Monedas
       Descripción                      Cant. VN    Saldo     Precio    Neto    Fecha Co.   Fecha Li.
       Dólar MEP - usd
       Saldo Anterior                                                 0,0000000000                      10,00
       Recibo de Cobro / 11                         4610,00  0,0000000000   4600,00     0,00   4600,00   2/11/2026    2/11/2026
       Boleto / 101 / COMPRA / 0 / AL30 / usd       8000,00   600,00  0,5000000000  -4000,00   10,00   -4010,00   2/11/2026   2/11/2026
       Movimiento Manual / Conversión CV 7.000 a CV 10.000 (dólar mep)     900,00   0,0000000000   300,00   0,00   300,00   2/11/2026   4/11/2026
       Saldo al 2/11/2026                                                                               900,00
       Renta / XXC3O                                1000,00  0,0000000000   101,00   1,00   0,00   100,00   11/11/2026  11/11/2026
       Saldo al 30/11/2026                                            0,0000000000                      1000,00

       Pesos - $
       Saldo Anterior                                                 0,0000000000                      100,00
       Comprobante de Pago / 21                     -5.999.900,00  0,0000000000  -6.000.000,00  0,00  -6.000.000,00   2/11/2026    2/11/2026
       Boleto / 101 / COMPRA / 0 / AL30 / usd       8000,00   -6.000.000,00  0,5000000000  0,00   10,00   -100,00   2/11/2026  2/11/2026
{FOOTER}
{HEADER}
       Boleto / 102 / VENTA / 0 / AL30 / $          -8000,00  15.100,00  752,0000000000  6.016.000,00  900,00  6.015.100,00   2/11/2026  2/11/2026
       Saldo al 30/11/2026                                            0,0000000000                      15.100,00

       Dólares CV 7000 - U$ 7000
       Saldo Anterior                                                 0,0000000000                      300,00
       Movimiento Manual / Conversión CV 7.000 a CV 10.000 (dólar mep)     0,00   0,0000000000   -300,00   0,00   -300,00   2/11/2026   4/11/2026
       Saldo al 30/11/2026                                            0,0000000000                      0,00
"""


class TestBalanzParser(unittest.TestCase):
    def test_c8_1_exchange_and_cash_movements(self):
        data = parse_balanz_statement(STATEMENT)
        self.assertEqual(data["currency_exchanges"], [{
            "reference": "balanz:101", "date": "2026-11-02", "usd_amount": 4010.0,
            "ars_amount": 6_015_000.0, "instrument": "AL30",
        }])
        self.assertEqual(
            [(t["description"], t["currency"], t["amount"]) for t in data["transactions"]],
            [("Recibo de Cobro / 11", "USD", 4600.0), ("Comprobante de Pago / 21", "ARS", -6_000_000.0),
             ("Renta / XXC3O", "USD", 100.0)],
        )
        self.assertEqual([(b["currency"], b["balance"]) for b in data["balance_snapshots"]],
                         [("ARS", 15_100.0), ("USD", 1000.0)])

    def test_c8_2_anything_that_does_not_add_up_stops_the_load(self):
        for old, new in (
            ("4600,00   2/11/2026", "4500,00   2/11/2026"),  # wrong amount
            ("1000,00  0,0000000000   101,00", "0,0000000000   1000,00  101,00"),  # shifted columns
            ("Pesos - $", "Euro - EUR"),  # currency not supported
            ("1000,00\n\n       Pesos", "1001,00\n\n       Pesos"),  # wrong closing balance
        ):
            with self.subTest(new):
                self.assertEqual(STATEMENT.count(old), 1)
                with self.assertRaises(ValueError):
                    parse_balanz_statement(STATEMENT.replace(old, new))

    def test_bond_kept_as_an_investment_is_not_an_exchange(self):
        text = STATEMENT.replace("Boleto / 102 / VENTA / 0 / AL30 / $", "Boleto / 102 / VENTA / 0 / GD30 / $")
        data = parse_balanz_statement(text)
        self.assertEqual(data["currency_exchanges"], [])
        self.assertEqual(sum("Boleto" in t["description"] for t in data["transactions"]), 3)

    def test_a_bank_statement_that_mentions_balanz_is_not_balanz(self):
        self.assertTrue(is_balanz_statement(STATEMENT))
        with mock.patch("data_load.bank.extract_first_page_text",
                        return_value="BBVA Argentina\nTRANSF BALANZ CAPITAL VALORES SAU"):
            self.assertEqual(identify_bank("x.pdf")["bank"], "bbva")
        with mock.patch("data_load.bank.extract_first_page_text", return_value=STATEMENT):
            self.assertEqual(identify_bank("x.pdf")["bank"], "balanz")


class TestBalanzIntake(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / "t.db")

    def run_file(self, name, payload, bank):
        with (
            mock.patch("data_load.orchestrator.identify_bank", return_value={"bank": bank}),
            mock.patch("data_load.orchestrator.extract_statement_data", return_value=payload),
        ):
            return run_intake("x.pdf", file_id=name, filename=name, db_path=self.path)

    def bank_rows(self, movements):
        return {"close_date": "2026-11-30", "transactions": [
            {"bank": "bbva", "account_type": "savings", "account_name": f"BBVA {currency}", "card_network": None,
             "close_date": "2026-11-30", "date": date, "description": text, "amount": amount,
             "currency": currency, "installment": None}
            for date, text, amount, currency in movements
        ]}

    def rows(self):
        with db.fresh_connection(self.path) as conn:
            return {r["description"]: dict(r) for r in conn.execute("SELECT * FROM transactions")}

    def test_c8_3_transfers_with_the_banks_are_neither_income_nor_spending(self):
        bank = self.bank_rows([
            ("2026-11-02", "TRANSF INMEDIATA ENVIADA", -4600.0, "USD"),
            ("2026-11-03", "CREDITO INMEDIATO RECIBIDO", 6_000_000.0, "ARS"),
            ("2026-11-03", "CREDITO INMEDIATO OTRO", 6_100_000.0, "ARS"),
        ])
        for order in ((("bank", bank, "bbva"), ("balanz", None, "balanz")),
                      (("balanz", None, "balanz"), ("bank", bank, "bbva"))):
            with self.subTest(order[0][0]):
                self.path = self.path + "x"
                for name, payload, kind in order:
                    self.run_file(name, payload or parse_balanz_statement(STATEMENT), kind)
                for _ in range(2):  # re-evaluating the rules must not undo it
                    flows = {k: r["flow_type"] for k, r in self.rows().items()}
                    self.assertEqual(flows["TRANSF INMEDIATA ENVIADA"], "transfer")
                    self.assertEqual(flows["CREDITO INMEDIATO RECIBIDO"], "transfer")
                    self.assertEqual(flows["CREDITO INMEDIATO OTRO"], "income")
                    self.assertEqual(flows["Recibo de Cobro / 11"], "transfer")
                    self.assertEqual(flows["Comprobante de Pago / 21"], "transfer")
                    self.assertEqual(flows["Renta / XXC3O"], "income")
                    with db.fresh_connection(self.path) as conn:
                        reapply_category_rules(conn, uncategorized_only=False, reembed=False)

    def test_bank_side_named_as_investment_is_paired(self):
        self.run_file("balanz", parse_balanz_statement(STATEMENT), "balanz")
        self.run_file("bank", self.bank_rows([("2026-11-02", "BALANZ CAPITAL VALORES", -4600.0, "USD"),
                                              ("2026-11-02", "BALANZ CAPITAL", -77.0, "USD")]), "bbva")
        rows = self.rows()
        self.assertEqual(rows["BALANZ CAPITAL VALORES"]["flow_type"], "transfer")
        self.assertEqual(rows["BALANZ CAPITAL"]["flow_type"], "investment_move")

    def test_c8_4_overlapping_statements_do_not_repeat_anything(self):
        self.run_file("a", parse_balanz_statement(STATEMENT), "balanz")
        second = self.run_file("b", parse_balanz_statement(STATEMENT.replace("al 30/11/2026\n", "al 28/11/2026\n")), "balanz")
        self.assertEqual((second["transactions_written"], second["transactions_skipped"]), (0, 3))
        with db.fresh_connection(self.path) as conn:
            self.assertEqual(len(db.list_currency_exchanges(conn)), 1)

    def test_upgrade_from_v13(self):
        with db.fresh_connection(self.path) as conn:
            db.init_db(conn)
            conn.execute("DROP TABLE currency_exchanges")
            conn.execute("PRAGMA user_version = 13")
            conn.commit()
            db.init_db(conn)
            self.assertEqual(db.list_currency_exchanges(conn), [])


if __name__ == "__main__":
    unittest.main()
