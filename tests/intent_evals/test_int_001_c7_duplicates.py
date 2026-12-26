"""INT-001 c7: copies of a card movement from different files are removed once, reversibly."""

from __future__ import annotations

import importlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from data_load.orchestrator import run_intake
from db import db

PAYMENT = ("2026-10-05", "SU PAGO EN PESOS", 1000)
BILL = [PAYMENT, ("2026-10-10", "COTO SUC 12", -300), ("2026-10-11", "TV C.03/12", -50),
        ("2026-10-12", "NETFLIX", -20), ("2026-10-13", "FARMACITY", -70)]


class TestDuplicates(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(db, "DB_PATH", str(Path(tmp.name) / "t.db"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = importlib.import_module("web_app.app").app.test_client()

    def load(self, name, movements, *, close="2026-10-29", network="visa", bank="bbva", upcoming=(), clean=True, reprocess=False):
        rows = [
            {"bank": bank, "account_type": "tdc", "account_name": None, "card_network": network,
             "close_date": close, "date": date, "description": text, "amount": float(amount),
             "currency": "ARS", "installment": None}
            for date, text, amount in movements
        ]
        off = mock.patch("data_load.orchestrator.clean_duplicates", return_value=0)
        with (
            mock.patch("data_load.orchestrator.identify_bank", return_value={"bank": bank}),
            mock.patch("data_load.orchestrator.extract_statement_data", return_value={
                "close_date": close, "transactions": rows, "upcoming_installments": list(upcoming)}),
        ):
            if clean:
                return run_intake("x.pdf", file_id=name, filename=name, db_path=db.DB_PATH, reprocess=reprocess)
            with off:
                return run_intake("x.pdf", file_id=name, filename=name, db_path=db.DB_PATH)

    def rows(self):
        with db.fresh_connection() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM transactions ORDER BY id")]

    def report(self):
        return self.client.get("/api/duplicates").get_json()

    def post(self, path, body=None, status=200):
        response = self.client.post(f"/api/duplicates{path}", json=body or {})
        self.assertEqual(response.status_code, status, response.get_json())
        return response.get_json()

    def assert_nothing_flagged(self, count):
        self.assertEqual(len(self.rows()), count)
        self.assertEqual(self.report(), {"certain": [], "unclear": [], "removed": []})

    def test_c7_1_second_copy_of_a_bill_is_removed(self):
        self.load("a", BILL)
        reworded = [("2026-10-05", "SU PAGO", 1000), ("2026-10-10", "Coto Suc. 12", -300), *BILL[2:]]
        for name, movements, options in (
            ("reworded", reworded, {}), ("no network", BILL, {"network": None}),
            ("other close", BILL, {"close": "2026-10-30"}),
        ):
            with self.subTest(name):
                result = self.load(name, movements, **options)
                self.assertGreater(result["transfers"]["duplicates_removed"], 0)
                self.assertEqual({r["source_file_id"] for r in self.rows()}, {"a"})
                self.assertEqual(len(self.rows()), len(BILL))

    def test_copy_with_a_known_network_is_kept(self):
        self.load("a", BILL, network=None)
        self.load("b", [("2026-10-05", "SU PAGO", 1000), *BILL[1:]])
        self.assertEqual(len(self.rows()), len(BILL))
        self.assertEqual({r["card_network"] for r in self.rows()}, {"visa"})

    def test_c7_2_payment_in_two_consecutive_bills_counts_once(self):
        self.load("oct", [PAYMENT, ("2026-10-10", "COTO", -300)])
        self.load("nov", [("2026-10-05", "SU PAGO", 1000), ("2026-11-10", "RAPPI", -80)], close="2026-11-28")
        self.assertEqual([r["description"] for r in self.rows()], ["SU PAGO EN PESOS", "COTO", "RAPPI"])

    def test_payment_on_an_unknown_card_is_only_listed(self):
        self.load("a", [PAYMENT, ("2026-10-10", "COTO", -300)])
        self.load("b", [PAYMENT, ("2026-10-11", "RAPPI", -80)], network=None)
        self.assertEqual(len(self.rows()), 4)
        self.assertEqual(len(self.report()["unclear"]), 1)

    def test_reprocessing_a_removed_copy_is_stable(self):
        self.load("a", BILL)
        self.load("b", BILL, close="2026-10-30")
        for name, close in (("b", "2026-10-30"), ("a", "2026-10-29")):
            self.load(name, BILL, close=close, reprocess=True)
            self.assertEqual({r["source_file_id"] for r in self.rows()}, {"a"})
            self.assertEqual(len(self.rows()), len(BILL))
            self.assertEqual(len(self.report()["removed"]), len(BILL))

    def test_upgrade_from_v12(self):
        self.load("a", BILL)
        with db.fresh_connection() as conn:
            conn.execute("DROP TABLE removed_duplicates")
            conn.execute("DROP TABLE duplicate_exceptions")
            conn.execute("PRAGMA user_version = 12")
            conn.commit()
        self.assert_nothing_flagged(len(BILL))

    def test_c7_3_repeated_purchases_in_one_bill_stay(self):
        twice = [("2026-10-10", "UBER", -5), ("2026-10-10", "UBER", -5), *BILL]
        self.load("a", twice)
        self.load("b", twice, close="2026-10-30")
        self.assertEqual(sum(r["description"] == "UBER" for r in self.rows()), 2)
        self.assertEqual(len(self.rows()), len(twice))

    def test_c7_4_installments_of_different_months_stay(self):
        self.load("oct", [("2026-08-01", "TV C.03/12", -50), ("2026-08-02", "SILLA 1/6", -9)])
        self.load("nov", [("2026-08-01", "TV C.04/12", -50), ("2026-08-02", "SILLA 2/6", -9)], close="2026-11-28")
        self.assert_nothing_flagged(4)

    def test_c7_5_other_cards_and_banks_stay(self):
        self.load("a", BILL)
        self.load("b", BILL, network="mastercard")
        self.load("c", BILL, bank="galicia")
        self.assert_nothing_flagged(3 * len(BILL))

    def test_c7_6_unclear_pair_waits_for_the_user(self):
        self.load("oct", BILL)
        other = [("2026-10-12", "NETFLIX", -20), ("2026-11-02", "RAPPI", -8), ("2026-11-03", "CINE", -9)]
        self.load("nov", other, close="2026-11-28")
        self.assertEqual(len(self.rows()), len(BILL) + 3)
        pair = self.report()["unclear"][0]
        ids = {"keep_id": pair["keep"]["id"], "extra_id": pair["extra"]["id"]}
        self.assertEqual(self.post("/resolve", {"action": "keep", **ids})["unclear"], [])
        self.post("/resolve", {"action": "remove", **ids}, status=404)
        self.post("/resolve", {"action": "other"}, status=400)
        self.assertEqual(len(self.rows()), len(BILL) + 3)

    def test_unclear_pair_can_be_removed(self):
        self.load("oct", BILL)
        self.load("nov", [("2026-10-12", "NETFLIX", -20), ("2026-11-02", "RAPPI", -8)], close="2026-11-28")
        pair = self.report()["unclear"][0]
        data = self.post("/resolve", {"action": "remove", "keep_id": pair["keep"]["id"], "extra_id": pair["extra"]["id"]})
        self.assertEqual((data["unclear"], len(data["removed"])), ([], 1))

    def test_same_amount_with_unrelated_wording_is_not_removed(self):
        self.load("a", BILL)
        self.load("b", [*BILL[:4], ("2026-10-13", "ZAPATOS", -70)], close="2026-10-30")
        self.assertLessEqual({"FARMACITY", "ZAPATOS"}, {r["description"] for r in self.rows()})
        self.assertEqual(len(self.report()["unclear"]), 1)

    def test_c7_7_user_changes_survive_on_stored_duplicates(self):
        self.load("a", BILL)
        self.load("b", BILL, close="2026-10-30", clean=False)
        self.assertEqual(len(self.rows()), 2 * len(BILL))
        extra = next(r for r in self.rows() if r["source_file_id"] == "b" and r["description"] == "NETFLIX")
        self.client.patch(f"/api/transactions/{extra['id']}", json={"category": "Leisure", "notes": "mine"})
        self.assertEqual(self.post("/clean")["removed_count"], len(BILL))
        kept = next(r for r in self.rows() if r["description"] == "NETFLIX")
        self.assertEqual((kept["source_file_id"], kept["category"], kept["notes"], kept["manual_override"]),
                         ("a", "Leisure", "mine", 1))

    def test_different_manual_changes_need_review(self):
        self.load("a", BILL)
        self.load("b", BILL, close="2026-10-30", clean=False)
        for row, category in zip([r for r in self.rows() if r["description"] == "NETFLIX"], ("Leisure", "Utilities")):
            self.client.patch(f"/api/transactions/{row['id']}", json={"category": category})
        data = self.post("/clean")
        self.assertEqual((data["removed_count"], len(data["unclear"])), (len(BILL) - 1, 1))

    def test_c7_8_restored_movement_stays(self):
        self.load("a", BILL)
        self.load("b", BILL, close="2026-10-30")
        removed = self.report()["removed"]
        self.assertEqual(len(removed), len(BILL))
        item = next(r for r in removed if r["transaction"]["description"] == "NETFLIX")
        self.post(f"/{item['id']}/restore")
        self.post(f"/{item['id']}/restore", status=404)
        self.load("c", [("2026-10-20", "KIOSCO", -1)])
        self.assertEqual(sum(r["description"] == "NETFLIX" for r in self.rows()), 2)
        self.assertEqual(self.report()["certain"], [])

    def test_upcoming_installments_are_not_forecast_twice(self):
        forecast = [{"month": "2026-12", "amount": 50.0, "currency": "ARS"}]
        self.load("a", BILL, upcoming=forecast)
        self.load("b", BILL, network=None, upcoming=forecast)
        with db.fresh_connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM upcoming_installments").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
