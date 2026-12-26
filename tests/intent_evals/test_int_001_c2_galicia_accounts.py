"""
tests/intent_evals/test_int_001_c2_galicia_accounts.py — Independent Verification for INT-001 (c2).

Verifies Banco Galicia deterministic account-statement identification & parsing,
own-account transfer classification (INV-03, INV-08), BBVA repeated continuation-header
hardening, statement balance_snapshots persistence (INV-07), and offline web upload (INV-09).
Uses ONLY synthetic, anonymized fixtures (zero PII).

Applicable invariants: INV-01, INV-03, INV-04, INV-05, INV-06, INV-07, INV-08, INV-09, INV-10, INV-11.
"""

from __future__ import annotations

import importlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from data_analysis.analysis import get_net_worth
from data_load import bank as bank_mod
from data_load import categorize as cat_mod
from data_load import extractor, run_intake
from db import db
from web_app import processor as web_processor

from .test_int_001_c2_bbva_accounts import _build_synthetic_pdf_bytes, _forbid_llm, _make_fake_pdf_reader


class TestGaliciaBankIdentification(unittest.TestCase):
    """INV-05: Labeled CBU BCRA prefix, legal-footer fallback, ignore unlabeled CBUs, fail on conflict."""

    def test_labeled_cbu_on_page_1_identifies_galicia(self):
        page1 = "Resumen de Caja de Ahorro\nCBU: 0070000000000000000001\nMovimientos"
        with (
            tempfile.NamedTemporaryFile(suffix=".pdf") as tmp_pdf,
            mock.patch.object(bank_mod, "PdfReader", return_value=_make_fake_pdf_reader([page1])),
        ):
            ident = bank_mod.identify_bank(tmp_pdf.name, filename="Resumen_enero.pdf")
            self.assertEqual(ident["bank"], "galicia")
            self.assertEqual(ident["file"], "Resumen_enero.pdf")

    def test_page_2_legal_footer_identifies_galicia_when_page_1_has_no_text_issuer(self):
        page1 = "Resumen de Caja de Ahorro\nTipo de cuenta: Caja de Ahorro\nMovimientos"
        page2 = "Banco de Galicia y Buenos Aires S.A.U. - www.bancogalicia.com"
        with (
            tempfile.NamedTemporaryFile(suffix=".pdf") as tmp_pdf,
            mock.patch.object(bank_mod, "PdfReader", return_value=_make_fake_pdf_reader([page1, page2])),
        ):
            ident = bank_mod.identify_bank(tmp_pdf.name, filename="estado_cuenta.pdf")
            self.assertEqual(ident["bank"], "galicia")

    def test_unlabeled_counterparty_cbu_in_description_is_ignored(self):
        page1 = (
            "Banco BBVA Argentina S.A.\n"
            "Movimientos en cuentas\n"
            "05/11 TRANSFERENCIA A 0070000000000000000002 -10.000,00 90.000,00"
        )
        with (
            tempfile.NamedTemporaryFile(suffix=".pdf") as tmp_pdf,
            mock.patch.object(bank_mod, "PdfReader", return_value=_make_fake_pdf_reader([page1])),
        ):
            ident = bank_mod.identify_bank(tmp_pdf.name, filename="Resumen.pdf")
            self.assertEqual(ident["bank"], "bbva")

    def test_conflicting_cbu_and_legal_footer_raises_value_error(self):
        page1 = "Resumen de Cuenta\nCBU: 0070000000000000000001\nMovimientos"
        page2 = "Banco BBVA Argentina S.A."
        with (
            tempfile.NamedTemporaryFile(suffix=".pdf") as tmp_pdf,
            mock.patch.object(bank_mod, "PdfReader", return_value=_make_fake_pdf_reader([page1, page2])),
        ):
            with self.assertRaises(ValueError):
                bank_mod.identify_bank(tmp_pdf.name, filename="ambiguous.pdf")


class TestGaliciaAccountParserAndBBVAContinuation(unittest.TestCase):
    """Deterministic Galicia multi-line/multi-currency parser + BBVA repeated continuation header."""

    def test_galicia_multipage_ars_savings_concatenated_period_and_total_reconciliation(self):
        page1 = "\n".join(
            [
                "Resumen de Caja de Ahorro",
                "Tipo de cuenta: Caja de Ahorro en Pesos",
                "Número de cuenta: 0000001-0 001-0",
                "Período de movimientos",
                "01/12/202631/12/2026",
                "Fecha Descripción Origen Crédito Débito Saldo",
                "02/12/26 INTERES CAPITALIZADO",
                "Sucursal Virtual",
                "500,00 100.500,00",
                "05/12/26 TRANSFERENCIA DE CUENTA PROPIA",
                "Canal Home Banking",
                "20.000,00 120.500,00",
                "Continúa en la página siguiente",
                "Página 1/2",
            ]
        )
        page2 = "\n".join(
            [
                "Resumen de Caja de Ahorro",
                "Página 2/2",
                "Movimientos",
                "Fecha Descripción Origen Crédito Débito Saldo",
                "10/12/26 PAGO TARJETA VISA",
                "Débito Automático",
                "-15.000,00 105.500,00",
                "12/12/26 PAGO TARJETA MASTER",
                "-5.500,00 100.000,00",
                "Total $ 20.500,00 -$ 20.500,00 $ 100.000,00",
            ]
        )

        saved_key = os.environ.pop("GEMINI_API_KEY", None)
        try:
            with (
                tempfile.NamedTemporaryFile(suffix=".pdf") as tmp_pdf,
                mock.patch.object(extractor, "PdfReader", return_value=_make_fake_pdf_reader([page1, page2])),
                mock.patch.object(extractor, "get_client", side_effect=_forbid_llm),
            ):
                result = extractor.extract_statement_data(tmp_pdf.name, "galicia")
        finally:
            if saved_key is not None:
                os.environ["GEMINI_API_KEY"] = saved_key

        self.assertEqual(result["close_date"], "2026-12-31")
        self.assertEqual(result["upcoming_installments"], [])
        self.assertEqual(len(result["transactions"]), 4)
        self.assertTrue(all(t["bank"] == "galicia" for t in result["transactions"]))
        self.assertTrue(all(t["account_type"] == "savings" for t in result["transactions"]))
        self.assertTrue(all(t["currency"] == "ARS" for t in result["transactions"]))
        self.assertEqual(len(result["balance_snapshots"]), 1)
        snap = result["balance_snapshots"][0]
        self.assertEqual(snap["account_name"], "Galicia CA $ 0000001-0 001-0")
        self.assertEqual(snap["balance"], 100000.0)
        self.assertEqual(snap["currency"], "ARS")
        self.assertEqual(snap["source"], "statement")

    def test_galicia_usd_checking_and_error_cases_and_tdc_fallback(self):
        usd_page = "\n".join(
            [
                "Resumen de Cuenta Corriente en Dólares",
                "Tipo de cuenta: Cuenta Corriente en Dólares",
                "Número de cuenta: 0000002-0 002-0",
                "Período de movimientos",
                "01/11/2026 30/11/2026",
                "Fecha Descripción Origen Crédito Débito Saldo",
                "10/11/26 DEPOSITO DOLARES 250,00 250,00",
                "20/11/26 PAGO TARJETA VISA -50,00 200,00",
                "Total U$S 250,00 -U$S 50,00 U$S 200,00",
            ]
        )
        mismatch_page = "\n".join(
            [
                "Resumen de Caja de Ahorro",
                "Período de movimientos 01/11/2026 30/11/2026",
                "Fecha Descripción Origen Crédito Débito Saldo",
                "10/11/26 DEPOSITO 100,00 100,00",
                "Total $ 999,00 $ 0,00 $ 100,00",
            ]
        )
        truncated_page = "\n".join(
            [
                "Resumen de Caja de Ahorro",
                "Período de movimientos 01/11/2026 30/11/2026",
                "Fecha Descripción Origen Crédito Débito Saldo",
                "10/11/26 DEPOSITO 100,00 100,00",
            ]
        )
        tdc_page = "Banco Galicia\nResumen de Tarjeta Visa\nPago Mínimo $ 50.000,00"

        with tempfile.NamedTemporaryFile(suffix=".pdf") as tmp_pdf:
            with (
                mock.patch.object(extractor, "PdfReader", return_value=_make_fake_pdf_reader([usd_page])),
                mock.patch.object(extractor, "get_client", side_effect=_forbid_llm),
            ):
                res = extractor.extract_statement_data(tmp_pdf.name, "galicia")
            self.assertEqual(res["close_date"], "2026-11-30")
            self.assertEqual(res["transactions"][0]["account_type"], "checking")
            self.assertEqual(res["transactions"][0]["currency"], "USD")
            self.assertEqual(res["balance_snapshots"][0]["balance"], 200.0)
            self.assertEqual(res["balance_snapshots"][0]["currency"], "USD")

            with mock.patch.object(extractor, "PdfReader", return_value=_make_fake_pdf_reader([mismatch_page])):
                with self.assertRaises(ValueError):
                    extractor._extract_galicia_account_statement(tmp_pdf.name)

            with mock.patch.object(extractor, "PdfReader", return_value=_make_fake_pdf_reader([truncated_page])):
                with self.assertRaises(ValueError):
                    extractor._extract_galicia_account_statement(tmp_pdf.name)

            with mock.patch.object(extractor, "PdfReader", return_value=_make_fake_pdf_reader([tdc_page])):
                self.assertIsNone(extractor._extract_galicia_account_statement(tmp_pdf.name))

    def test_bbva_repeated_continuation_account_header_preserves_running_totals(self):
        page1 = "\n".join(
            [
                "Banco BBVA Argentina S.A.",
                "información al: 30/11/2026",
                "Movimientos en cuentas",
                "CA $ 001-000101/2 (Caja de Ahorro)",
                "FECHA ORIGEN CONCEPTO DÉBITO CRÉDITO SALDO",
                "05/11 COMPRA A -10.000,00 90.000,00",
                "06/11 COMPRA B -10.000,00 80.000,00",
            ]
        )
        page2 = "\n".join(
            [
                "CA $ 001-000101/2 (Caja de Ahorro)",
                "FECHA ORIGEN CONCEPTO DÉBITO CRÉDITO SALDO",
                "12/11 104 PAGO DE TARJETA VISA -50.000,00 30.000,00",
                "20/11 ACREDITACION HABERES 200.000,00 230.000,00",
                "SALDO AL 30 DE NOVIEMBRE 230.000,00",
                "TOTAL MOVIMIENTOS -70.000,00 200.000,00",
            ]
        )
        with (
            tempfile.NamedTemporaryFile(suffix=".pdf") as tmp_pdf,
            mock.patch.object(extractor, "PdfReader", return_value=_make_fake_pdf_reader([page1, page2])),
            mock.patch.object(extractor, "get_client", side_effect=_forbid_llm),
        ):
            result = extractor.extract_statement_data(tmp_pdf.name, "bbva")
        self.assertEqual(len(result["transactions"]), 4)
        self.assertEqual(result["balance_snapshots"][0]["balance"], 230000.0)


class TestOwnAccountTransfersAndWebUploadGalicia(unittest.TestCase):
    """INV-03, INV-07, INV-08, INV-09: Own-account transfer guard, manual_override, Net Worth, web upload."""

    def test_own_account_transfers_default_rules_legacy_empty_rules_and_manual_override(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = str(Path(td) / "rules_check.db")
            with db.fresh_connection(db_path) as conn:
                db.init_db(conn)
                default_rules = db.list_category_rules(conn, enabled_only=True)

            # With default DB rules
            t_in = cat_mod.categorize_single_transaction(
                "TRANSFERENCIA DE CUENTA PROPIA",
                amount=50000.0,
                account_type="savings",
                rules=default_rules,
            )
            self.assertEqual(t_in["flow_type"], "transfer")
            self.assertTrue(t_in["excluded_from_budget"])

            # With legacy empty rules=[] (fallback _OWN_ACCOUNT_TRANSFER_RE guard)
            t_legacy = cat_mod.categorize_single_transaction(
                "TRANSFERENCIA DESDE CTA. PROPIA",
                amount=25000.0,
                account_type="checking",
                rules=[],
            )
            self.assertEqual(t_legacy["flow_type"], "transfer")
            self.assertTrue(t_legacy["excluded_from_budget"])

            # Card payments tagged transfer; INTERES CAPITALIZADO tagged income
            t_visa = cat_mod.categorize_single_transaction(
                "PAGO TARJETA VISA",
                amount=-15000.0,
                account_type="savings",
                rules=default_rules,
            )
            t_master = cat_mod.categorize_single_transaction(
                "PAGO TARJETA MASTER",
                amount=-5500.0,
                account_type="savings",
                rules=default_rules,
            )
            t_int = cat_mod.categorize_single_transaction(
                "INTERES CAPITALIZADO",
                amount=500.0,
                account_type="savings",
                rules=default_rules,
            )
            self.assertEqual(t_visa["flow_type"], "transfer")
            self.assertEqual(t_master["flow_type"], "transfer")
            self.assertEqual(t_int["flow_type"], "income")
            self.assertFalse(t_int["excluded_from_budget"])

            # manual_override=1 is strictly preserved (INV-08)
            with db.fresh_connection(db_path) as conn:
                txn = db.create_manual_transaction(
                    conn,
                    date="2026-12-05",
                    description="TRANSFERENCIA DE CUENTA PROPIA",
                    amount=10000.0,
                    currency="ARS",
                    flow_type="income",
                    category="Income",
                    macro_group="20% Savings & Invest",
                    account_type="savings",
                )
                db.update_transaction_override(
                    conn,
                    txn["id"],
                    category="Income",
                    macro_group="20% Savings & Invest",
                    flow_type="income",
                    excluded_from_budget=False,
                )
                summary = cat_mod.reapply_category_rules(conn, uncategorized_only=False)
                self.assertEqual(summary["updated"], 0)
                persisted = db.get_transaction_by_id(conn, txn["id"])
                self.assertEqual(persisted["flow_type"], "income")
                self.assertEqual(persisted["excluded_from_budget"], 0)
                self.assertEqual(persisted["manual_override"], 1)

    def test_web_upload_and_process_galicia_account_pdf_offline(self):
        pdf_bytes = _build_synthetic_pdf_bytes(
            [
                [
                    "Resumen de Caja de Ahorro",
                    "Tipo de cuenta: Caja de Ahorro en Pesos",
                    "Numero de cuenta: 0000009-0 009-0",
                    "CBU: 0070000000000000000009",
                    "Periodo de movimientos",
                    "01/12/202631/12/2026",
                    "Fecha Descripcion Origen Credito Debito Saldo",
                    "02/12/26 INTERES CAPITALIZADO 500,00 100.500,00",
                    "05/12/26 TRANSFERENCIA DE CUENTA PROPIA 20.000,00 120.500,00",
                    "10/12/26 PAGO TARJETA VISA -20.500,00 100.000,00",
                    "Total $ 20.500,00 -$ 20.500,00 $ 100.000,00",
                ],
                [
                    "Banco de Galicia y Buenos Aires S.A.U. - bancogalicia.com",
                ],
            ]
        )

        with tempfile.TemporaryDirectory() as td:
            tmp_root = Path(td)
            db_path = str(tmp_root / "web_galicia.db")
            upload_dir = tmp_root / "uploads"
            processed_dir = upload_dir / "processed"
            upload_dir.mkdir()
            processed_dir.mkdir()

            orig_db = db.DB_PATH
            orig_env_db = os.environ.get("FINANCE_DB_PATH")
            orig_proc_up = web_processor.UPLOAD_FOLDER
            orig_proc_pr = web_processor.PROCESSED_FOLDER

            db.DB_PATH = db_path
            os.environ["FINANCE_DB_PATH"] = db_path
            web_processor.UPLOAD_FOLDER = upload_dir
            web_processor.PROCESSED_FOLDER = processed_dir

            app_mod = importlib.import_module("web_app.app")
            orig_app_up = app_mod.UPLOAD_FOLDER
            orig_app_pr = app_mod.PROCESSED_FOLDER
            orig_cfg_up = app_mod.app.config.get("UPLOAD_FOLDER")

            app_mod.UPLOAD_FOLDER = upload_dir
            app_mod.PROCESSED_FOLDER = processed_dir
            app_mod.app.config["UPLOAD_FOLDER"] = str(upload_dir)
            app_mod.app.config["TESTING"] = True
            saved_key = os.environ.pop("GEMINI_API_KEY", None)

            try:
                with db.fresh_connection(db_path) as conn:
                    db.init_db(conn)
                client = app_mod.app.test_client()

                r_up = client.post(
                    "/api/upload",
                    data={"file": (io.BytesIO(pdf_bytes), "resumen_diciembre (1).pdf", "application/pdf")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(r_up.status_code, 200)
                file_id = r_up.get_json()["fileId"]

                with mock.patch.object(extractor, "get_client", side_effect=_forbid_llm):
                    r_proc = client.post(f"/api/process_upload/{file_id}")

                self.assertEqual(r_proc.status_code, 200)
                body = r_proc.get_json()
                self.assertIs(body["success"], True)
                self.assertEqual(body["transactions_written"], 3)
                self.assertEqual(body["result"]["balance_snapshots_written"], 1)

                r_nw = client.get("/api/net_worth")
                self.assertEqual(r_nw.status_code, 200)
                self.assertEqual(r_nw.get_json()["liquid_assets"]["by_currency"], {"ARS": 100000.0})

                with db.fresh_connection(db_path) as conn:
                    rows = conn.execute(
                        "SELECT description, flow_type, excluded_from_budget FROM transactions ORDER BY date, id"
                    ).fetchall()
                    by_desc = {r["description"]: (r["flow_type"], r["excluded_from_budget"]) for r in rows}
                    self.assertEqual(by_desc["INTERES CAPITALIZADO"], ("income", 0))
                    self.assertEqual(by_desc["TRANSFERENCIA DE CUENTA PROPIA"], ("transfer", 1))
                    self.assertEqual(by_desc["PAGO TARJETA VISA"], ("transfer", 1))
            finally:
                db.DB_PATH = orig_db
                if orig_env_db is None:
                    os.environ.pop("FINANCE_DB_PATH", None)
                else:
                    os.environ["FINANCE_DB_PATH"] = orig_env_db
                web_processor.UPLOAD_FOLDER = orig_proc_up
                web_processor.PROCESSED_FOLDER = orig_proc_pr
                app_mod.UPLOAD_FOLDER = orig_app_up
                app_mod.PROCESSED_FOLDER = orig_app_pr
                app_mod.app.config["UPLOAD_FOLDER"] = orig_cfg_up
                if saved_key is not None:
                    os.environ["GEMINI_API_KEY"] = saved_key


if __name__ == "__main__":
    unittest.main()
