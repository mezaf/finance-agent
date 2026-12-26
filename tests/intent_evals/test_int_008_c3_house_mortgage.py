"""INT-008 c3: a house and its mortgage are entered in one place."""

from __future__ import annotations

import importlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from db import db

STATIC = Path(__file__).resolve().parents[2] / "web_app" / "frontend_static"


class TestHouseMortgage(unittest.TestCase):
    def test_house_form_offers_to_add_the_mortgage(self):
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        house_fields = html.split('id="invRealEstateFieldsGroup"')[1].split('id="invNotesInput"')[0]
        self.assertIn("addMortgageForHouse()", house_fields)
        self.assertIn("openInvestmentModal(null, 'real_estate')", html)
        original = html.split('id="debtOriginalPrincipalInput"')[1].split("/>")[0]
        self.assertNotIn("required", original)

    def test_house_stored_first_can_be_linked_later(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(db, "DB_PATH", str(Path(tmp) / "t.db")):
            client = importlib.import_module("web_app.app").app.test_client()

            def send(method, path, body):
                response = getattr(client, method)(f"/api/{path}", json=body)
                self.assertIn(response.status_code, (200, 201), response.get_json())
                return response.get_json()

            house = send("post", "investments", {"name": "House", "vehicle_type": "real_estate", "currency": "USD",
                                                 "cost_basis": 150_000, "current_value": 185_000})["investment"]
            debt = send("post", "debts", {"name": "Mortgage", "lender": "ACME", "debt_type": "uva_loan",
                                          "principal_unit": "UVA", "original_principal": 60_000,
                                          "principal_remaining": 60_000})["debt"]
            send("post", "fx_rates", {"as_of_date": "2026-12-01", "ars_per_usd_mep": 1600})
            send("post", "uva_rates", {"as_of_date": "2026-12-01", "ars_per_uva": 2000})
            send("patch", f"investments/{house['id']}", {"linked_debt_id": debt["id"]})
            stored = client.get("/api/investments/summary").get_json()["holdings"][0]
        self.assertEqual((stored["linked_debt"]["amount_in_holding_currency"], stored["net_equity"]),
                         (75_000, 110_000))


if __name__ == "__main__":
    unittest.main()
