"""
tests/intent_evals/test_int_001_c2_bbva_accounts.py — Independent Verification for INT-001 (c2).

Verifies BBVA Argentina deterministic account-statement parsing, statement balance_snapshots
persistence, copy-suffix filename resilience, and SHA-256 content-hash local ingestion.
Uses ONLY synthetic, anonymized fixtures (zero PII).

Applicable invariants: INV-01, INV-03, INV-04, INV-05, INV-06, INV-07, INV-09, INV-10, INV-11.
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

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

import main as intake_main
from data_analysis.analysis import get_net_worth
from data_load import bank as bank_mod
from data_load import extractor, local_client, run_intake
from db import db
from web_app import processor as web_processor


def _make_fake_pdf_reader(pages: list[str]):
    """Create a lightweight PdfReader stub yielding synthetic page text."""
    return SimpleNamespace(
        pages=[SimpleNamespace(extract_text=lambda t=text: t) for text in pages]
    )


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _build_synthetic_pdf_bytes(pages: list[list[str]]) -> bytes:
    """Build a valid minimal PDF with extractable Helvetica text using pypdf (zero PII)."""
    writer = PdfWriter()
    for lines in pages:
        page = writer.add_blank_page(width=612, height=792)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        font_ref = writer._add_object(font)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
        )
        commands = ["BT", "/F1 9 Tf", "12 TL", "36 760 Td"]
        for idx, line in enumerate(lines):
            # Encode Latin-1 compatible string for standard Helvetica Type1 font
            safe_line = line.encode("latin-1", errors="ignore").decode("latin-1")
            if idx == 0:
                commands.append(f"({_pdf_escape(safe_line)}) Tj")
            else:
                commands.append(f"T* ({_pdf_escape(safe_line)}) Tj")
        commands.append("ET")
        stream = DecodedStreamObject()
        stream.set_data("\n".join(commands).encode("latin-1"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _forbid_llm(*_args, **_kwargs):
    raise AssertionError("Gemini LLM client must NOT be called for deterministic BBVA accounts!")


class TestBBVAAccountParserDeterministic(unittest.TestCase):
    """Deterministic local BBVA account parser: INV-01, INV-03, INV-04, INV-05, INV-06, INV-09."""

    def test_multipage_ca_ars_with_annex_loan_skip_repeated_transfers_and_card_payment(self):
        page1 = "\n".join(
            [
                "Banco BBVA Argentina S.A.",
                "Resumen — Cuentas y paquetes",
                "información al: 30/11/2026",
                "Movimientos en cuentas",
                "CA $ 001-000101/2 (Caja de Ahorro)",
                "FECHA ORIGEN CONCEPTO DÉBITO CRÉDITO SALDO",
                "SALDO ANTERIOR 100.000,00",
                "05/11 TRANSF.PROPIA CUENTA -10.000,00 90.000,00",
                "05/11 TRANSF.PROPIA CUENTA -10.000,00 80.000,00",
            ]
        )
        page2 = "\n".join(
            [
                "FECHA ORIGEN CONCEPTO DÉBITO CRÉDITO SALDO",
                "12/11 104 PAGO DE TARJETA VISA -50.000,00 30.000,00",
                "20/11 ACREDITACION HABERES 200.000,00 230.000,00",
                "SALDO AL 30 DE NOVIEMBRE 230.000,00",
                "TOTAL MOVIMIENTOS -70.000,00 200.000,00",
                "(*) Ver Legales",
                "Transferencias",
                "RECIBIDAS",
                "20/11 999 DUPLICATE ANNEX ENTRY 200.000,00 230.000,00",
                "ENVIADAS ACEPTADAS",
                "05/11 999 DUPLICATE SENT ENTRY -10.000,00 90.000,00",
                "Otros productos",
                "Préstamos y adelantos - Próximos vencimientos",
                "15/12 PRESTAMO PERSONAL CUOTA 1/12 -45.000,00 0,00",
            ]
        )

        saved_key = os.environ.pop("GEMINI_API_KEY", None)
        try:
            with (
                tempfile.NamedTemporaryFile(suffix=".pdf") as tmp_pdf,
                mock.patch.object(extractor, "PdfReader", return_value=_make_fake_pdf_reader([page1, page2])),
                mock.patch.object(extractor, "get_client", side_effect=_forbid_llm),
            ):
                result = extractor.extract_statement_data(tmp_pdf.name, "bbva")
        finally:
            if saved_key is not None:
                os.environ["GEMINI_API_KEY"] = saved_key

        self.assertEqual(result["close_date"], "2026-11-30")
        self.assertEqual(result["upcoming_installments"], [])
        self.assertEqual(len(result["transactions"]), 4)
        # Annex duplicates and loan rows must NOT appear
        descs = [t["description"] for t in result["transactions"]]
        self.assertFalse(any("DUPLICATE" in d for d in descs))
        self.assertFalse(any("PRESTAMO" in d for d in descs))
        # Both identical same-day transfers preserved
        self.assertEqual(descs.count("TRANSF.PROPIA CUENTA"), 2)
        # Single statement closing balance snapshot
        self.assertEqual(len(result["balance_snapshots"]), 1)
        snap = result["balance_snapshots"][0]
        self.assertEqual(snap["account_name"], "BBVA CA $ 001-000101/2")
        self.assertEqual(snap["as_of_date"], "2026-11-30")
        self.assertEqual(snap["balance"], 230000.0)
        self.assertEqual(snap["currency"], "ARS")
        self.assertEqual(snap["source"], "statement")

    def test_multi_account_cc_zero_movements_and_ca_usd_statement(self):
        page1 = "\n".join(
            [
                "Banco BBVA Argentina S.A.",
                "Resumen — Cuentas y paquetes",
                "0000202611300DIGITAL",
                "Movimientos en cuentas",
                "CC $ 002-000202/3 (Cuenta Corriente)",
                "FECHA ORIGEN CONCEPTO DÉBITO CRÉDITO SALDO",
                "00/00 SIN MOVIMIENTOS",
                "SALDO AL 30 DE NOVIEMBRE 0,00",
                "TOTAL MOVIMIENTOS 0,00 0,00",
                "CA U$S 003-000303/4 (Caja de Ahorro Dolares)",
                "FECHA ORIGEN CONCEPTO DÉBITO CRÉDITO SALDO",
                "10/11 DEPOSITO DOLARES 500,00 500,00",
                "15/11 104 PAGO DE TARJETA VISA -120,50 379,50",
                "20/11 TRANSFERENCIA EXTERNA -50,00 329,50",
                "SALDO AL 30 DE NOVIEMBRE 329,50",
                "TOTAL MOVIMIENTOS -170,50 500,00",
            ]
        )

        with (
            tempfile.NamedTemporaryFile(suffix=".pdf") as tmp_pdf,
            mock.patch.object(extractor, "PdfReader", return_value=_make_fake_pdf_reader([page1])),
            mock.patch.object(extractor, "get_client", side_effect=_forbid_llm),
        ):
            result = extractor.extract_statement_data(tmp_pdf.name, "bbva")

        self.assertEqual(result["close_date"], "2026-11-30")
        self.assertEqual(len(result["transactions"]), 3)
        self.assertTrue(all(t["currency"] == "USD" for t in result["transactions"]))
        self.assertTrue(all(t["account_name"] == "BBVA CA U$S 003-000303/4" for t in result["transactions"]))
        self.assertEqual(len(result["balance_snapshots"]), 2)
        snaps_by_acct = {s["account_name"]: s for s in result["balance_snapshots"]}
        self.assertEqual(snaps_by_acct["BBVA CC $ 002-000202/3"]["balance"], 0.0)
        self.assertEqual(snaps_by_acct["BBVA CC $ 002-000202/3"]["currency"], "ARS")
        self.assertEqual(snaps_by_acct["BBVA CA U$S 003-000303/4"]["balance"], 329.5)
        self.assertEqual(snaps_by_acct["BBVA CA U$S 003-000303/4"]["currency"], "USD")

    def test_close_date_saldo_fallback_and_dec_to_jan_year_wraparound(self):
        page1 = "\n".join(
            [
                "Banco BBVA Argentina S.A.",
                "VENCIMIENTO 10/01/2026",
                "Movimientos en cuentas",
                "CA $ 004-000404/5",
                "FECHA ORIGEN CONCEPTO DÉBITO CRÉDITO SALDO",
                "29/12 COMPRA DEBITO FIN DE ANIO -5.000,00 45.000,00",
                "03/01 TRANSFERENCIA ENERO 10.000,00 55.000,00",
                "SALDO AL 05 DE ENERO 55.000,00",
                "TOTAL MOVIMIENTOS -5.000,00 10.000,00",
            ]
        )

        with (
            tempfile.NamedTemporaryFile(suffix=".pdf") as tmp_pdf,
            mock.patch.object(extractor, "PdfReader", return_value=_make_fake_pdf_reader([page1])),
            mock.patch.object(extractor, "get_client", side_effect=_forbid_llm),
        ):
            result = extractor.extract_statement_data(tmp_pdf.name, "bbva")

        self.assertEqual(result["close_date"], "2026-01-05")
        dates = [t["date"] for t in result["transactions"]]
        self.assertEqual(dates, ["2025-12-29", "2026-01-03"])

    def test_reconciliation_mismatch_missing_close_date_malformed_line_and_tdc_fallback(self):
        mismatch_page = "\n".join(
            [
                "información al: 30/11/2026",
                "Movimientos en cuentas",
                "CA $ 001-000101/2",
                "FECHA ORIGEN CONCEPTO DÉBITO CRÉDITO SALDO",
                "05/11 COMPRA -10.000,00 90.000,00",
                "TOTAL MOVIMIENTOS -99.000,00 0,00",
            ]
        )
        missing_date_page = "\n".join(
            [
                "Movimientos en cuentas",
                "CA $ 001-000101/2",
                "FECHA ORIGEN CONCEPTO DÉBITO CRÉDITO SALDO",
                "05/11 COMPRA -10.000,00 90.000,00",
            ]
        )
        malformed_page = "\n".join(
            [
                "información al: 30/11/2026",
                "Movimientos en cuentas",
                "CA $ 001-000101/2",
                "FECHA ORIGEN CONCEPTO DÉBITO CRÉDITO SALDO",
                "05/11 LINE WITHOUT AMOUNTS",
            ]
        )
        tdc_page = "Banco BBVA Argentina\nRESUMEN DE TARJETA VISA\nPAGO MINIMO 50.000,00"

        with tempfile.NamedTemporaryFile(suffix=".pdf") as tmp_pdf:
            with mock.patch.object(extractor, "PdfReader", return_value=_make_fake_pdf_reader([mismatch_page])):
                with self.assertRaises(ValueError):
                    extractor._extract_bbva_account_statement(tmp_pdf.name)

            with mock.patch.object(extractor, "PdfReader", return_value=_make_fake_pdf_reader([missing_date_page])):
                with self.assertRaises(ValueError):
                    extractor._extract_bbva_account_statement(tmp_pdf.name)

            with mock.patch.object(extractor, "PdfReader", return_value=_make_fake_pdf_reader([malformed_page])):
                with self.assertRaises(ValueError):
                    extractor._extract_bbva_account_statement(tmp_pdf.name)

            # BBVA credit-card statement returns None so caller falls back to LLM extraction
            with mock.patch.object(extractor, "PdfReader", return_value=_make_fake_pdf_reader([tdc_page])):
                self.assertIsNone(extractor._extract_bbva_account_statement(tmp_pdf.name))


class TestAtomicPersistenceTransferTaggingAndNetWorth(unittest.TestCase):
    """INV-03, INV-06, INV-07: Distinct accounts, statement snapshots, card transfers & rollback."""

    def test_orchestrator_persists_separate_accounts_transfers_snapshots_and_rollback(self):
        page1 = "\n".join(
            [
                "Banco BBVA Argentina S.A.",
                "Resumen — Cuentas y paquetes",
                "información al: 30/11/2026",
                "Movimientos en cuentas",
                "CA $ 001-000101/2",
                "FECHA ORIGEN CONCEPTO DÉBITO CRÉDITO SALDO",
                "05/11 TRANSF.PROPIA CUENTA -10.000,00 90.000,00",
                "05/11 TRANSF.PROPIA CUENTA -10.000,00 80.000,00",
                "12/11 104 PAGO DE TARJETA VISA -50.000,00 30.000,00",
                "SALDO AL 30 DE NOVIEMBRE 30.000,00",
                "TOTAL MOVIMIENTOS -70.000,00 0,00",
                "CC $ 002-000202/3",
                "FECHA ORIGEN CONCEPTO DÉBITO CRÉDITO SALDO",
                "00/00 SIN MOVIMIENTOS",
                "SALDO AL 30 DE NOVIEMBRE 0,00",
                "TOTAL MOVIMIENTOS 0,00 0,00",
                "CA U$S 003-000303/4",
                "FECHA ORIGEN CONCEPTO DÉBITO CRÉDITO SALDO",
                "15/11 104 PAGO DE TARJETA VISA -25,00 175,00",
                "SALDO AL 30 DE NOVIEMBRE 175,00",
                "TOTAL MOVIMIENTOS -25,00 0,00",
                "Otros productos",
                "Préstamos y adelantos - Próximos vencimientos",
                "20/12 PRESTAMO UVAS -300.000,00 0,00",
            ]
        )

        with tempfile.TemporaryDirectory() as td:
            db_path = str(Path(td) / "int_001_c2.db")
            pdf_path = str(Path(td) / "synthetic_bbva.pdf")
            Path(pdf_path).write_bytes(b"%PDF-1.4\n%%EOF\n")

            saved_key = os.environ.pop("GEMINI_API_KEY", None)
            try:
                with (
                    mock.patch.object(extractor, "PdfReader", return_value=_make_fake_pdf_reader([page1])),
                    mock.patch.object(bank_mod, "PdfReader", return_value=_make_fake_pdf_reader([page1])),
                    mock.patch.object(extractor, "get_client", side_effect=_forbid_llm),
                ):
                    out = run_intake(pdf_path, file_id="sha256:synth1", filename="Resumen (1).pdf", db_path=db_path)
            finally:
                if saved_key is not None:
                    os.environ["GEMINI_API_KEY"] = saved_key

            self.assertEqual(out["status"], "committed")
            self.assertEqual(out["transactions_written"], 4)
            self.assertEqual(out["balance_snapshots_written"], 3)

            with db.fresh_connection(db_path) as conn:
                accts = db.list_accounts(conn)
                names = {a["name"] for a in accts}
                self.assertEqual(
                    names,
                    {"BBVA CA $ 001-000101/2", "BBVA CC $ 002-000202/3", "BBVA CA U$S 003-000303/4"},
                )
                self.assertTrue(all(a["asset_class"] == "liquid" for a in accts))

                # Both ARS and USD 104 PAGO DE TARJETA VISA debits tagged transfer & excluded
                card_pays = conn.execute(
                    "SELECT currency, flow_type, excluded_from_budget FROM transactions WHERE description LIKE '%PAGO DE TARJETA VISA%'"
                ).fetchall()
                self.assertEqual(len(card_pays), 2)
                for row in card_pays:
                    self.assertEqual(row["flow_type"], "transfer")
                    self.assertEqual(row["excluded_from_budget"], 1)

                # Both identical same-day transfers persisted
                dups = conn.execute(
                    "SELECT COUNT(*) FROM transactions WHERE description = 'TRANSF.PROPIA CUENTA'"
                ).fetchone()[0]
                self.assertEqual(dups, 2)

                # Zero loan rows in transactions or upcoming_installments
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM upcoming_installments").fetchone()[0], 0)
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM transactions WHERE description LIKE '%PRESTAMO%'").fetchone()[0],
                    0,
                )

                # Statement snapshots visible in Net Worth
                nw = get_net_worth(conn)
                self.assertEqual(nw["liquid_assets"]["by_currency"], {"ARS": 30000.0, "USD": 175.0})
                self.assertEqual(len(nw["accounts_latest"]), 3)

            # Invalid snapshot causes full atomic rollback in fresh DB (wrapped in RuntimeError)
            rollback_db = str(Path(td) / "rollback.db")
            with self.assertRaises(RuntimeError) as ctx:
                db.write_intake_payload(
                    file_name="bad_snap.pdf",
                    bank="bbva",
                    transactions=[
                        {
                            "account_type": "savings",
                            "account_name": "BBVA CA $ 999",
                            "date": "2026-11-10",
                            "description": "TEST TXN",
                            "amount": -1000.0,
                            "currency": "ARS",
                            "category": "Other/Uncategorized",
                            "macro_group": "10% Leisure & Others",
                            "flow_type": "expense",
                            "excluded_from_budget": False,
                            "embedding": [0.1] * 384,
                        }
                    ],
                    balance_snapshots=[
                        {
                            "account_type": "savings",
                            "account_name": "BBVA CA $ 999",
                            "as_of_date": "2026-11-30",
                            "balance": 5000.0,
                            "currency": "EUR",  # invalid -> triggers rollback
                            "source": "statement",
                        }
                    ],
                    file_id="sha256:bad_snap",
                    db_path=rollback_db,
                )
            self.assertIn("EUR", str(ctx.exception))

            with db.fresh_connection(rollback_db) as conn:
                db.init_db(conn)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM balance_snapshots").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM processed_files").fetchone()[0], 0)


class TestCopySuffixAndContentHashLocalIngestion(unittest.TestCase):
    """Copy-suffix stripping, audit filename preservation, and SHA-256 local ingestion (INV-05, INV-06)."""

    def test_strip_copy_suffix_and_identify_bank_preserves_original_filename(self):
        self.assertEqual(bank_mod.strip_copy_suffix("Resumen (1).pdf"), "Resumen.pdf")
        self.assertEqual(bank_mod.strip_copy_suffix("Resumen_(2).pdf"), "Resumen.pdf")
        self.assertEqual(bank_mod.strip_copy_suffix("Resumen-(3).pdf"), "Resumen.pdf")
        self.assertEqual(bank_mod.strip_copy_suffix("Resumen (1) (2).pdf"), "Resumen.pdf")

        with (
            tempfile.NamedTemporaryFile(suffix=".pdf") as tmp_pdf,
            mock.patch.object(bank_mod, "PdfReader", return_value=_make_fake_pdf_reader(["generic empty text"])),
        ):
            ident = bank_mod.identify_bank(tmp_pdf.name, filename="BBVA_(2).pdf")
            self.assertEqual(ident["bank"], "bbva")
            self.assertEqual(ident["file"], "BBVA_(2).pdf")

    def test_sha256_file_id_distinguishes_different_pdfs_and_deduplicates_renamed_copy(self):
        pdf_a_bytes = _build_synthetic_pdf_bytes(
            [
                [
                    "Banco BBVA Argentina S.A.",
                    "informacion al: 30/10/2026",
                    "Movimientos en cuentas",
                    "CA $ 001-000101/2",
                    "FECHA ORIGEN CONCEPTO DEBITO CREDITO SALDO",
                    "10/10 DEPOSITO OCTUBRE 10.000,00 10.000,00",
                    "SALDO AL 30 DE OCTUBRE 10.000,00",
                    "TOTAL MOVIMIENTOS 0,00 10.000,00",
                ]
            ]
        )
        pdf_b_bytes = _build_synthetic_pdf_bytes(
            [
                [
                    "Banco BBVA Argentina S.A.",
                    "informacion al: 30/11/2026",
                    "Movimientos en cuentas",
                    "CA $ 001-000101/2",
                    "FECHA ORIGEN CONCEPTO DEBITO CREDITO SALDO",
                    "10/11 DEPOSITO NOVIEMBRE 20.000,00 30.000,00",
                    "SALDO AL 30 DE NOVIEMBRE 30.000,00",
                    "TOTAL MOVIMIENTOS 0,00 20.000,00",
                ]
            ]
        )

        with tempfile.TemporaryDirectory() as td:
            in_dir = Path(td) / "local_input"
            proc_dir = Path(td) / "local_processed"
            db_path = str(Path(td) / "local_mode.db")
            in_dir.mkdir()
            proc_dir.mkdir()

            orig_in = local_client.LOCAL_INPUT_DIR
            orig_proc = local_client.LOCAL_PROCESSED_DIR
            orig_main_in = intake_main.LOCAL_INPUT_DIR
            orig_main_proc = intake_main.LOCAL_PROCESSED_DIR
            orig_data_source = intake_main.DATA_SOURCE
            orig_db = db.DB_PATH

            local_client.LOCAL_INPUT_DIR = str(in_dir)
            local_client.LOCAL_PROCESSED_DIR = str(proc_dir)
            intake_main.LOCAL_INPUT_DIR = str(in_dir)
            intake_main.LOCAL_PROCESSED_DIR = str(proc_dir)
            intake_main.DATA_SOURCE = "local"
            db.DB_PATH = db_path
            saved_key = os.environ.pop("GEMINI_API_KEY", None)

            try:
                (in_dir / "Resumen.pdf").write_bytes(pdf_a_bytes)
                (in_dir / "Resumen (1).pdf").write_bytes(pdf_b_bytes)

                files = local_client.list_input_files()
                self.assertEqual(len(files), 2)
                self.assertTrue(all(f["id"].startswith("sha256:") for f in files))
                self.assertNotEqual(files[0]["id"], files[1]["id"])

                with mock.patch.object(extractor, "get_client", side_effect=_forbid_llm):
                    for fmeta in files:
                        intake_main.process_single_file(None, fmeta)

                    # Re-drop identical pdf_a renamed "Resumen (99).pdf" -> must skip idempotently
                    renamed_path = in_dir / "Resumen (99).pdf"
                    renamed_path.write_bytes(pdf_a_bytes)
                    dup_files = local_client.list_input_files()
                    self.assertEqual(len(dup_files), 1)
                    self.assertEqual(dup_files[0]["id"], next(f["id"] for f in files if f["name"] == "Resumen.pdf"))
                    intake_main.process_single_file(None, dup_files[0])

                    # Simulate collision in local_processed/: drop a 3rd distinct PDF named "Resumen.pdf"
                    pdf_c_bytes = _build_synthetic_pdf_bytes(
                        [
                            [
                                "Banco BBVA Argentina S.A.",
                                "informacion al: 31/12/2026",
                                "Movimientos en cuentas",
                                "CA $ 001-000101/2",
                                "FECHA ORIGEN CONCEPTO DEBITO CREDITO SALDO",
                                "10/12 DEPOSITO DICIEMBRE 5.000,00 35.000,00",
                                "SALDO AL 31 DE DICIEMBRE 35.000,00",
                                "TOTAL MOVIMIENTOS 0,00 5.000,00",
                            ]
                        ]
                    )
                    (in_dir / "Resumen.pdf").write_bytes(pdf_c_bytes)
                    third_meta = next(f for f in local_client.list_input_files() if f["name"] == "Resumen.pdf")
                    intake_main.process_single_file(None, third_meta)

                # All 3 distinct PDFs exist safely in local_processed/ without overwriting
                processed_pdfs = sorted(p.name for p in proc_dir.glob("*.pdf"))
                self.assertEqual(len(processed_pdfs), 3)
                self.assertIn("Resumen.pdf", processed_pdfs)
                self.assertIn("Resumen (1).pdf", processed_pdfs)
                self.assertTrue(any(name.startswith("Resumen_") and name.endswith(".pdf") for name in processed_pdfs))

                with db.fresh_connection(db_path) as conn:
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM processed_files").fetchone()[0], 3)
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0], 3)
            finally:
                local_client.LOCAL_INPUT_DIR = orig_in
                local_client.LOCAL_PROCESSED_DIR = orig_proc
                intake_main.LOCAL_INPUT_DIR = orig_main_in
                intake_main.LOCAL_PROCESSED_DIR = orig_main_proc
                intake_main.DATA_SOURCE = orig_data_source
                db.DB_PATH = orig_db
                if saved_key is not None:
                    os.environ["GEMINI_API_KEY"] = saved_key


class TestWebUploadBBVAAccountEndToEnd(unittest.TestCase):
    """End-to-end Flask upload & processing of a synthetic 'Resumen (1).pdf' with GEMINI_API_KEY unset."""

    def test_upload_and_process_resumen_copy_suffix_without_gemini(self):
        pdf_bytes = _build_synthetic_pdf_bytes(
            [
                [
                    "Banco BBVA Argentina S.A.",
                    "Resumen - Cuentas y paquetes",
                    "informacion al: 30/11/2026",
                    "Movimientos en cuentas",
                    "CA $ 005-000505/6",
                    "FECHA ORIGEN CONCEPTO DEBITO CREDITO SALDO",
                    "10/11 ACREDITACION SUELDO 100.000,00 100.000,00",
                    "15/11 104 PAGO DE TARJETA VISA -40.000,00 60.000,00",
                    "SALDO AL 30 DE NOVIEMBRE 60.000,00",
                    "TOTAL MOVIMIENTOS -40.000,00 100.000,00",
                ]
            ]
        )

        with tempfile.TemporaryDirectory() as td:
            tmp_root = Path(td)
            db_path = str(tmp_root / "web_c2.db")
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
                    data={"file": (io.BytesIO(pdf_bytes), "Resumen (1).pdf", "application/pdf")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(r_up.status_code, 200)
                file_id = r_up.get_json()["fileId"]

                with mock.patch.object(extractor, "get_client", side_effect=_forbid_llm):
                    r_proc = client.post(f"/api/process_upload/{file_id}")

                self.assertEqual(r_proc.status_code, 200)
                body = r_proc.get_json()
                self.assertIs(body["success"], True)
                self.assertEqual(body["transactions_written"], 2)
                self.assertEqual(body["result"]["balance_snapshots_written"], 1)

                r_nw = client.get("/api/net_worth")
                self.assertEqual(r_nw.status_code, 200)
                self.assertEqual(r_nw.get_json()["liquid_assets"]["by_currency"], {"ARS": 60000.0})

                with db.fresh_connection(db_path) as conn:
                    pay_row = conn.execute(
                        "SELECT flow_type, excluded_from_budget FROM transactions WHERE description LIKE '%PAGO DE TARJETA VISA%'"
                    ).fetchone()
                    self.assertEqual(pay_row["flow_type"], "transfer")
                    self.assertEqual(pay_row["excluded_from_budget"], 1)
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
