"""INT-009: project costs from PDFs."""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from data_analysis.month_overview import get_month_overview
from data_load.project_invoices import parse_amount, suggest_from_text
from db import db
from web_app import processor
from web_app.app import app

PDF = b"%PDF-1.4 no readable text"


class TestReading(unittest.TestCase):
    def test_009_1_issue_date_and_final_total(self):
        text = "Vencimiento: 30/11/2026\nFecha de emision: 12/11/2026\nSubtotal 1.000.000,00\nTotal IVA 210.000,00\nTOTAL $ 1.210.000,00"
        self.assertEqual(suggest_from_text(text),
                         {"date": "2026-11-12", "amount": 1_210_000.0, "currency": "ARS", "has_text": True})

    def test_amount_formats_and_unreadable_values(self):
        self.assertEqual([parse_amount(t) for t in ("1.500", "1,500.50", "99,9")], [1500.0, 1500.5, 99.9])
        read = suggest_from_text("Presupuesto en USD, sin monto")
        self.assertEqual((read["date"], read["amount"], read["currency"]), (None, None, "USD"))


class TestExpenses(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / "t.db")
        for p in (patch.object(db, "DB_PATH", self.path),
                  patch.object(processor, "UPLOAD_FOLDER", Path(tmp.name) / "up")):
            p.start()
            self.addCleanup(p.stop)
        self.client = app.test_client()

    def read(self):
        return self.client.post("/api/projects/read", content_type="multipart/form-data",
                                data={"file": (io.BytesIO(PDF), "quote.pdf", "application/pdf")})

    def add(self, **fields):
        return self.client.post("/api/projects/expenses", json={
            "project": "Terrace", "date": "2026-11-03", "amount": 100, "currency": "ARS", **fields})

    def test_009_2_and_3_a_pdf_is_saved_once(self):
        read = self.read().get_json()
        self.assertEqual((read["amount"], read["date"]), (None, None))
        self.assertEqual(self.add(file=read["file"], file_name="quote.pdf").status_code, 200)
        self.assertEqual(self.client.get(f"/api/projects/file/{read['file']}").data, PDF)
        self.assertEqual(self.add(file=read["file"]).status_code, 400)

    def test_009_4_and_5_months_currencies_and_overview(self):
        self.add()
        self.add(amount=2, currency="USD")
        result = self.add(amount=50, date="2026-12-01", project="terrace").get_json()
        (project,) = result["projects"]
        self.assertEqual(project["total"], {"ARS": 150, "USD": 2})
        self.assertEqual([m["total"] for m in project["months"]], [{"ARS": 50}, {"ARS": 100, "USD": 2}])
        with db.fresh_connection(self.path) as conn:
            db.upsert_fx_rate(conn, "2026-11-01", 1_000)
            conn.commit()
            month = get_month_overview(conn, "2026-11")["selected"]
        self.assertEqual((month["projects"]["total"], month["to_pay"], month["base"]["total"]), (2_100, 0, 0))

    def test_c2_paid_and_not_paid(self):
        entry = self.add().get_json()["projects"][0]["expenses"][0]
        url = f"/api/projects/expenses/{entry['id']}"
        self.assertIsNone(entry["paid_date"])
        (project,) = self.client.patch(url, json={"paid_date": "2026-12-05"}).get_json()["projects"]
        self.assertEqual((project["expenses"][0]["paid_date"], project["unpaid"]), ("2026-12-05", {}))
        self.assertEqual(project["months"], [{"month": "2026-11", "total": {"ARS": 100}}])
        (project,) = self.client.patch(url, json={"paid_date": None}).get_json()["projects"]
        self.assertEqual((project["expenses"][0]["paid_date"], project["unpaid"]), (None, {"ARS": 100}))
        for body in ({}, {"paid_date": "05/12/2026"}):
            self.assertEqual(self.client.patch(url, json=body).status_code, 400, body)
        self.assertEqual(self.client.patch("/api/projects/expenses/999", json={"paid_date": None}).status_code, 404)

    def test_c2_4_expenses_from_before_are_kept_as_not_paid(self):
        with db.fresh_connection(self.path) as conn:
            db.init_db(conn)
            db.create_project_expense(conn, "Terrace", "2026-11-03", 100, "ARS")
            conn.execute("ALTER TABLE project_expenses DROP COLUMN paid_date")
            conn.execute("PRAGMA user_version = 18")
            conn.commit()
            db.init_db(conn)
            self.assertEqual([e["paid_date"] for e in db.list_project_expenses(conn)], [None])

    def test_invalid_values_and_removal(self):
        for fields in ({"amount": 0}, {"project": " "}, {"currency": "EUR"}, {"file": "../x"}):
            self.assertEqual(self.add(**fields).status_code, 400, fields)
        entry = self.add().get_json()["projects"][0]["expenses"][0]
        self.assertEqual(self.client.delete(f"/api/projects/expenses/{entry['id']}").get_json(), {"projects": []})
        self.assertEqual(self.client.delete(f"/api/projects/expenses/{entry['id']}").status_code, 404)


if __name__ == "__main__":
    unittest.main()
