"""INT-001 c4: lossless cross-account intake, own transfers, and card payments across files."""

from __future__ import annotations

import io
import itertools
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from data_analysis.analysis import get_cash_flow_summary
from data_load.orchestrator import run_intake
from data_load.transfers import matches_owner_identity, reconcile_transfers
from db import db


def movement(account_type, date, description, amount, **extra):
    return {
        "account_type": account_type,
        "account_name": None,
        "card_network": None,
        "close_date": "2026-07-31",
        "date": date,
        "description": description,
        "amount": float(amount),
        "currency": "ARS",
        "installment": None,
        **extra,
    }


class _IntakeCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.new_db()

    def new_db(self):
        self.db_path = str(Path(self._tmp.name) / f"{os.urandom(4).hex()}.db")

    def load(self, file_id, bank, movements, **kwargs):
        """Run the real five-step intake with only bank ID and PDF reading replaced."""
        with (
            patch("data_load.orchestrator.identify_bank", return_value={"bank": bank}),
            patch(
                "data_load.orchestrator.extract_statement_data",
                return_value={
                    "close_date": "2026-07-31",
                    "transactions": [dict(m, bank=bank) for m in movements],
                },
            ),
        ):
            return run_intake("x.pdf", file_id=file_id, filename=file_id, db_path=self.db_path, **kwargs)

    def rows(self):
        with db.fresh_connection(self.db_path) as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM transactions ORDER BY id")]

    def flows(self):
        return {r["description"]: r["flow_type"] for r in self.rows()}

    def triage(self):
        with db.fresh_connection(self.db_path) as conn:
            return {r["description"] for r in db.list_transactions(conn, uncategorized_only=True)}

    def totals(self):
        with db.fresh_connection(self.db_path) as conn:
            return get_cash_flow_summary(conn)["totals"]["by_currency"].get("ARS")

    def override(self, description, **fields):
        with db.fresh_connection(self.db_path) as conn:
            txn_id = conn.execute(
                "SELECT id FROM transactions WHERE description = ?", (description,)
            ).fetchone()["id"]
            db.update_transaction_override(conn, txn_id, **fields)
            reconcile_transfers(conn)

    def add_identity(self, kind, value):
        with db.fresh_connection(self.db_path) as conn:
            db.init_db(conn)
            db.create_owner_identity(conn, kind, value)
            reconcile_transfers(conn)


class TestLosslessDeduplication(_IntakeCase):
    FEE = ("2026-07-31", "COMISION MANTENIMIENTO", -5000)

    def test_c4_1_equal_movements_in_different_accounts_all_persist(self):
        self.load("ca", "galicia", [movement("savings", *self.FEE, account_name="Galicia CA $ 1")])
        self.load("cc", "galicia", [movement("checking", *self.FEE, account_name="Galicia CC $ 2")])
        self.load("sa", "santander", [movement("account", *self.FEE)])
        self.assertEqual(len(self.rows()), 3)

    def test_same_movement_in_two_currencies_persists_twice(self):
        self.load("s", "santander", [
            movement("account", "2026-07-10", "COMPRA", -10),
            movement("account", "2026-07-10", "COMPRA", -10, currency="USD"),
        ])
        self.assertEqual(len(self.rows()), 2)

    def test_c4_2_reloading_a_statement_adds_nothing_and_reports_skips(self):
        rows = [movement("savings", *self.FEE), movement("savings", "2026-07-02", "KIOSCO", -10)]
        self.assertEqual(self.load("a", "galicia", rows)["transactions_written"], 2)
        for file_id in ("a", "another-id"):
            result = self.load(file_id, "galicia", rows)
            self.assertEqual(result["transactions_written"], 0)
            self.assertEqual(result["transactions_skipped"], 2)
        self.assertEqual(len(self.rows()), 2)

    def test_c4_3_identical_same_day_charges_both_persist(self):
        self.load("a", "bbva", [movement("tdc", "2026-07-02", "UBER", -5000, card_network="visa")] * 2)
        self.assertEqual(len(self.rows()), 2)

    def test_statement_first_stored_under_a_generic_account_is_not_duplicated(self):
        base = [("2026-07-01", "KIOSCO", -10), ("2026-07-02", "KIOSCO", -20)]
        self.load("old", "bbva", [movement("account", *m) for m in base])
        self.override("KIOSCO", notes="mine")
        result = self.load("new", "bbva", [movement("savings", *m, account_name="BBVA CA $ 1") for m in base])
        self.assertEqual((result["transactions_written"], result["transactions_skipped"]), (0, 2))
        rows = self.rows()
        self.assertEqual({r["account_type"] for r in rows}, {"savings"})
        self.assertEqual([r["notes"] for r in rows], ["mine", None])

    def test_generic_statement_that_only_partly_matches_is_left_alone(self):
        self.load("old", "bbva", [
            movement("account", *self.FEE), movement("account", "2026-07-03", "OTRO", -7),
        ])
        self.load("new", "bbva", [movement("savings", *self.FEE, account_name="BBVA CA $ 1")])
        self.assertEqual(len(self.rows()), 3)


class TestMigrationAndReprocess(_IntakeCase):
    def _make_v8(self):
        with db.fresh_connection(self.db_path) as conn:
            for name in sorted(n for n in dir(db) if n.startswith("_migrate_v") and n < "_migrate_v8"):
                getattr(db, name)(conn)
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 8)
            account = db.get_or_create_account(conn, "galicia", "savings", name="CA 1")
            base = {"close_date": "2026-07-31", "date": "2026-07-05", "description": "UBER", "amount": -10.0}
            for index, (category, override) in enumerate([("Leisure", 1), ("Other/Uncategorized", 0)]):
                conn.execute(
                    """INSERT INTO transactions (source_file_id, file_name, bank, account_type, account_id,
                       close_date, date, description, amount, currency, category, macro_group, flow_type,
                       manual_override, duplicate_key)
                       VALUES ('f','f','galicia','savings',?,?,?,?,?,'ARS',?,'10% Leisure & Others','expense',?,?)""",
                    (account, *base.values(), category, override,
                     db.transaction_duplicate_key(base, occurrence_index=index)),
                )
            db.mark_file_processed(conn, "f", "f", "galicia")
            conn.commit()

    def test_c4_4_v8_migration_keeps_every_row_and_override(self):
        self._make_v8()
        columns = ("id", "category", "flow_type", "manual_override", "description", "amount")
        before = [tuple(r[c] for c in columns) for r in self.rows()]
        with db.fresh_connection(self.db_path) as conn:
            db.init_db(conn)
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION)
        self.assertEqual([tuple(r[c] for c in columns) for r in self.rows()], before)

    def test_c4_5_reprocess_after_migration_adds_only_the_missing_row(self):
        self._make_v8()
        rows = [movement("savings", "2026-07-05", "UBER", -10, account_name="CA 1")] * 2
        rows.append(movement("savings", "2026-07-06", "PERDIDO", -30, account_name="CA 1"))
        result = self.load("f", "galicia", rows, reprocess=True)
        self.assertEqual((result["transactions_written"], result["transactions_skipped"]), (1, 2))
        self.assertEqual([r["manual_override"] for r in self.rows()], [1, 0, 0])
        self.assertEqual(self.load("f", "galicia", rows, reprocess=True)["transactions_written"], 0)

    def test_reprocess_tolerates_a_reworded_description(self):
        self.load("f", "bna", [movement("account", "2026-07-05", "HIPER RODO 08/18", -10)])
        result = self.load("f", "bna", [
            movement("account", "2026-07-05", "HIPER RODO  08/18 01921", -10),
            movement("account", "2026-07-05", "HIPER OTRO", -10),
        ], reprocess=True)
        self.assertEqual((result["transactions_written"], result["transactions_skipped"]), (1, 1))


GALICIA = [
    movement("savings", "2026-07-01", "ACREDITAMIENTO HABERES", 2_000_000),
    movement("savings", "2026-07-03", "ALQUILER", -800_000),
    movement("savings", "2026-07-10", "TRANSFERENCIA A TERCEROS JUAN PEREZ", -500_000),
]
BBVA = [movement("savings", "2026-07-10", "TRANSFERENCIA RECIBIDA JUAN PEREZ", 500_000)]


class TestOwnTransfers(_IntakeCase):
    def test_c4_6_cross_bank_transfer_is_neutral_in_any_load_order(self):
        for order in itertools.permutations([("g", "galicia", GALICIA), ("b", "bbva", BBVA)]):
            self.new_db()
            for args in order:
                self.load(*args)
            totals = self.totals()
            self.assertEqual((totals["income"], totals["expenses"]), (2_000_000, 800_000))
            self.assertEqual(totals["savings_rate"], 60.0)

    def test_c4_7_single_leg_matching_an_identity_is_a_transfer(self):
        self.load("g", "galicia", GALICIA)
        self.assertEqual(self.flows()["TRANSFERENCIA A TERCEROS JUAN PEREZ"], "expense")
        self.add_identity("name", "Juan Pérez")
        self.assertEqual(self.flows()["TRANSFERENCIA A TERCEROS JUAN PEREZ"], "transfer")
        with db.fresh_connection(self.db_path) as conn:
            db.delete_owner_identity(conn, db.list_owner_identities(conn)[0]["id"])
            reconcile_transfers(conn)
        self.assertEqual(self.flows()["TRANSFERENCIA A TERCEROS JUAN PEREZ"], "expense")

    def test_salary_and_fees_naming_the_owner_are_not_transfers(self):
        self.add_identity("name", "Juan Perez")
        self.load("g", "galicia", [
            movement("savings", "2026-07-01", "TRANSF HABERES JUAN PEREZ", 900),
            movement("savings", "2026-07-01", "COMISION TRANSFERENCIA JUAN PEREZ", -9),
        ])
        self.assertEqual(set(self.flows().values()), {"income", "expense"})

    def test_c4_8_equal_amounts_alone_do_not_pair(self):
        self.load("a", "bbva", [movement("savings", "2026-07-10", "COMPRA LOCAL", -42_000)])
        self.load("b", "galicia", [movement("savings", "2026-07-10", "REINTEGRO", 42_000)])
        self.assertEqual(self.flows(), {"COMPRA LOCAL": "expense", "REINTEGRO": "refund"})

    def test_pairs_need_same_currency_and_at_most_three_days(self):
        for extra, date in (({"currency": "USD"}, "2026-07-10"), ({}, "2026-07-14")):
            self.new_db()
            self.load("a", "bbva", [movement("savings", "2026-07-10", "TRANSFERENCIA X", -100)])
            self.load("b", "galicia", [movement("savings", date, "TRANSFERENCIA Y", 100, **extra)])
            self.assertEqual(self.flows(), {"TRANSFERENCIA X": "expense", "TRANSFERENCIA Y": "income"})

    def _load_ambiguous(self, order):
        files = {
            "out": ("galicia", [movement("savings", "2026-07-10", "TRANSFERENCIA OUT", -100)]),
            "in1": ("bbva", [movement("savings", "2026-07-10", "TRANSFERENCIA IN1", 100)]),
            "in2": ("santander", [movement("account", "2026-07-11", "TRANSFERENCIA IN2", 100)]),
        }
        for file_id in order:
            self.load(file_id, *files[file_id])

    def test_c4_9_ambiguous_matches_go_to_triage_in_any_load_order(self):
        for order in itertools.permutations(("out", "in1", "in2")):
            self.new_db()
            self._load_ambiguous(order)
            self.assertNotIn("transfer", self.flows().values(), order)
            self.assertEqual(sum(r["transfer_candidate"] for r in self.rows()), 3)
            self.assertEqual(len(self.triage()), 3)

    def test_confirming_one_side_resolves_the_ambiguity(self):
        self._load_ambiguous(("out", "in1", "in2"))
        self.override("TRANSFERENCIA IN1", flow_type="transfer")
        self.assertEqual(self.flows(), {
            "TRANSFERENCIA OUT": "transfer", "TRANSFERENCIA IN1": "transfer", "TRANSFERENCIA IN2": "income",
        })
        self.assertEqual(sum(r["transfer_candidate"] for r in self.rows()), 0)

    def test_c4_11_manual_leg_keeps_its_classification(self):
        self.load("g", "galicia", GALICIA)
        self.load("b", "bbva", BBVA)
        self.override("TRANSFERENCIA A TERCEROS JUAN PEREZ", flow_type="expense")
        flows = self.flows()
        self.assertEqual(flows["TRANSFERENCIA A TERCEROS JUAN PEREZ"], "expense")
        # The user said the money left: the other side is no longer its counterpart
        self.assertEqual(flows["TRANSFERENCIA RECIBIDA JUAN PEREZ"], "income")

    def test_reconcile_is_idempotent(self):
        self._load_ambiguous(("out", "in1", "in2"))
        with db.fresh_connection(self.db_path) as conn:
            self.assertEqual(reconcile_transfers(conn)["changed"], 0)

    def test_identity_matching(self):
        def match(kind, value, text):
            _, _, normalized = db._normalize_identity(kind, value)
            return matches_owner_identity(text, [{"kind": kind, "normalized": normalized}])

        self.assertTrue(match("name", "Juan Pérez", "TRANSF PEREZ JUAN 123"))
        self.assertFalse(match("name", "Juan Perez", "TRANSF JUANA PEREZ"))
        self.assertTrue(match("cuit", "20-12345678-3", "TRANSF 20123456783"))
        self.assertTrue(match("cuit", "20123456783", "TRANSF 20-12345678-3 VAR"))
        self.assertFalse(match("cuit", "20123456783", "TRANSF 9920123456783"))
        self.assertTrue(match("alias", "juan.perez.mp", "TRANSF JUAN.PEREZ.MP"))
        self.assertFalse(match("alias", "juan.perez", "TRANSF JUAN.PEREZ.MP"))
        for kind, bad in (("name", "Juan"), ("cuit", "123"), ("cbu", "123"), ("x", "y"), ("alias", None)):
            with self.assertRaises(ValueError):
                db._normalize_identity(kind, bad)


class TestCardPaymentsAcrossFiles(_IntakeCase):
    BANK = [movement("checking", "2026-07-10", "DEB AUT VISA 1234", -200_000)]
    CARD = [movement("tdc", "2026-07-10", "SU PAGO EN PESOS", 200_000, card_network="visa")]

    def test_c4_10_separate_files_pair_in_any_order(self):
        for order in itertools.permutations([("acc", "bbva", self.BANK), ("card", "bbva", self.CARD)]):
            self.new_db()
            for args in order:
                self.load(*args)
            rows = self.rows()
            self.assertEqual({r["flow_type"] for r in rows}, {"transfer"})
            self.assertEqual({r["transfer_pair_id"] for r in rows}, {r["id"] for r in rows})
            self.assertIsNone(self.totals())

    def test_c4_11_manual_debit_is_kept(self):
        self.load("acc", "bbva", self.BANK)
        self.override("DEB AUT VISA 1234", flow_type="expense")
        self.load("card", "bbva", self.CARD)
        self.assertEqual(self.flows()["DEB AUT VISA 1234"], "expense")

    def test_other_bank_other_network_or_refund_do_not_pair(self):
        for bank, card in (
            ("galicia", self.CARD[0]),
            ("bbva", {**self.CARD[0], "card_network": "mastercard"}),
            ("bbva", {**self.CARD[0], "description": "REINTEGRO PROMO"}),
        ):
            self.new_db()
            self.load("acc", "bbva", self.BANK)
            self.load("card", bank, [card])
            self.assertEqual(self.flows()["DEB AUT VISA 1234"], "expense")

    def test_explicit_payment_wins_over_an_unrelated_equal_debit(self):
        self.load("acc", "bbva", [
            movement("checking", "2026-07-10", "PAGO TARJETA VISA", -200_000),
            movement("checking", "2026-07-10", "COMPRA MUEBLES", -200_000),
        ])
        self.load("card", "bbva", self.CARD)
        self.assertEqual(self.flows()["COMPRA MUEBLES"], "expense")
        self.assertEqual(sum(r["transfer_candidate"] for r in self.rows()), 0)

    def test_reapplying_rules_keeps_the_pair(self):
        from data_load.categorize import reapply_category_rules

        self.load("acc", "bbva", self.BANK)
        self.load("card", "bbva", self.CARD)
        for uncategorized_only in (True, False):
            with db.fresh_connection(self.db_path) as conn:
                reapply_category_rules(conn, uncategorized_only=uncategorized_only, reembed=False)
            self.assertEqual(set(self.flows().values()), {"transfer"})


class TestApi(_IntakeCase):
    def setUp(self):
        super().setUp()
        from web_app import app as app_module
        from web_app import processor

        uploads = Path(self._tmp.name) / "uploads"
        (uploads / "processed").mkdir(parents=True)
        for target, name, value in (
            (db, "DB_PATH", self.db_path),
            (processor, "UPLOAD_FOLDER", uploads),
            (processor, "PROCESSED_FOLDER", uploads / "processed"),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = app_module.app.test_client()

    def _intake_patches(self, rows):
        return (
            patch("data_load.orchestrator.identify_bank", return_value={"bank": "galicia"}),
            patch("data_load.orchestrator.extract_statement_data",
                  return_value={"close_date": "2026-07-31", "transactions": rows}),
        )

    def test_upload_reports_skips_and_reprocess_recovers_missing_rows(self):
        upload = self.client.post("/api/upload", data={"file": (io.BytesIO(b"%PDF-1.4"), "g.pdf")})
        file_id = upload.get_json()["fileId"]
        url = f"/api/statements/{file_id}/reprocess"
        self.assertEqual(self.client.post(url).status_code, 404)

        first, second = self._intake_patches(GALICIA[:2])
        with first, second:
            self.client.post(f"/api/process_upload/{file_id}")
        self.assertTrue(self.client.get("/api/statements").get_json()["statements"][0]["can_reprocess"])

        first, second = self._intake_patches(GALICIA)
        with first, second:
            body = self.client.post(url).get_json()
        self.assertEqual((body["transactions_written"], body["transactions_skipped"]), (1, 2))
        self.assertIn("2 skipped", body["message"])
        self.assertEqual(self.client.post("/api/statements/bad..id/reprocess").status_code, 400)

    def test_identity_endpoints_reclassify_without_logging_values(self):
        self.load("g", "galicia", GALICIA)
        with self.assertLogs(level="DEBUG") as logs:
            created = self.client.post("/api/owner_identities", json={"kind": "name", "value": "Juan Perez"})
            bad = self.client.post("/api/owner_identities", json={"kind": "cuit", "value": "999"})
            self.client.get("/api/owner_identities")
        self.assertEqual((created.status_code, bad.status_code), (201, 400))
        self.assertNotRegex("\n".join(logs.output).lower(), "juan|999")
        self.assertEqual(self.flows()["TRANSFERENCIA A TERCEROS JUAN PEREZ"], "transfer")

        identity_id = created.get_json()["identity"]["id"]
        self.assertEqual(self.client.delete(f"/api/owner_identities/{identity_id}").status_code, 200)
        self.assertEqual(self.client.delete(f"/api/owner_identities/{identity_id}").status_code, 404)
        self.assertEqual(self.flows()["TRANSFERENCIA A TERCEROS JUAN PEREZ"], "expense")

    def test_patch_updates_the_other_side(self):
        self.load("g", "galicia", GALICIA)
        self.load("b", "bbva", BBVA)
        txn = next(r for r in self.rows() if r["amount"] == 500_000)
        self.assertEqual(
            self.client.patch(f"/api/transactions/{txn['id']}", json={"flow_type": "income"}).status_code, 200
        )
        self.assertEqual(self.flows()["TRANSFERENCIA A TERCEROS JUAN PEREZ"], "expense")


if __name__ == "__main__":
    unittest.main()
