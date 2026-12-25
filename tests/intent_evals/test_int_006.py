"""
tests/intent_evals/test_int_006.py — Independent Intent Verification for INT-006.

Verifies INT-006 (Proactive Money Leakage Detection & Local Semantic Search) and
applicable invariants: INV-01, INV-02, INV-03, INV-04, INV-05, INV-06, INV-09, INV-10, INV-11.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import socket
import subprocess
import tempfile
import unittest
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

from data_analysis.analysis import get_money_leakage, semantic_search_transactions
from data_load.embeddings import build_embedding_text, encode_text, encode_transaction
from db import db

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


class _IsolatedFlaskMixin:
    """Provides an isolated temp SQLite DB and Flask test_client without touching repo finance.db."""

    def _setup_isolated_flask(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp_dir.name) / "test_int_006.db")
        self._orig_db_path = db.DB_PATH
        self._orig_env_db_path = os.environ.get("FINANCE_DB_PATH")

        db.DB_PATH = self.db_path
        os.environ["FINANCE_DB_PATH"] = self.db_path

        with db.fresh_connection(self.db_path) as conn:
            db.init_db(conn)

        self.web_app_module = importlib.import_module("web_app.app")
        self.web_app_module.app.config["TESTING"] = True
        self.client = self.web_app_module.app.test_client()

    def _teardown_isolated_flask(self) -> None:
        db.DB_PATH = self._orig_db_path
        if self._orig_env_db_path is None:
            os.environ.pop("FINANCE_DB_PATH", None)
        else:
            os.environ["FINANCE_DB_PATH"] = self._orig_env_db_path
        self._tmp_dir.cleanup()

    def _insert_txns(self, file_name: str, file_id: str, bank: str, txns: list[dict]) -> None:
        enriched = []
        for t in txns:
            row = dict(t)
            row.setdefault("normalized_merchant", row["description"])
            row.setdefault("account_type", "tdc")
            row.setdefault("currency", "ARS")
            row.setdefault("flow_type", "expense" if row["amount"] < 0 else "refund")
            row.setdefault("excluded_from_budget", False)
            if "embedding" not in row:
                row["embedding"] = encode_transaction(row)
            enriched.append(row)
        db.write_intake_payload(
            file_name=file_name,
            bank=bank,
            transactions=enriched,
            file_id=file_id,
            db_path=self.db_path,
        )


class TestINV09LocalSemanticSearch(unittest.TestCase, _IsolatedFlaskMixin):
    """INT-006 Criterion 1: Offline local semantic search, zero API calls, INV-01/02/05."""

    def setUp(self):
        self._setup_isolated_flask()
        self._insert_txns(
            file_name="bbva_jul.pdf",
            file_id="bbva_jul_1",
            bank="bbva",
            txns=[
                {
                    "date": "2026-07-05",
                    "close_date": "2026-07-25",
                    "description": "STARBUCKS PALERMO",
                    "normalized_merchant": "STARBUCKS",
                    "amount": -5000.0,
                    "currency": "ARS",
                    "category": "Leisure",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "expense",
                },
                {
                    "date": "2026-07-08",
                    "close_date": "2026-07-25",
                    "description": "STARBUCKS PALERMO REINTEGRO",
                    "normalized_merchant": "STARBUCKS",
                    "amount": 1000.0,
                    "currency": "ARS",
                    "category": "Leisure",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "refund",
                },
                {
                    "date": "2026-07-10",
                    "close_date": "2026-07-25",
                    "description": "EDENOR LUZ",
                    "normalized_merchant": "EDENOR",
                    "amount": -35000.0,
                    "currency": "ARS",
                    "category": "Utilities",
                    "macro_group": "70% Needs/Fixed Pays",
                    "flow_type": "expense",
                },
                {
                    "date": "2026-07-12",
                    "close_date": "2026-07-25",
                    "description": "CARREFOUR EXPRESS",
                    "normalized_merchant": "CARREFOUR",
                    "amount": -25000.0,
                    "currency": "ARS",
                    "category": "Supermarket",
                    "macro_group": "70% Needs/Fixed Pays",
                    "flow_type": "expense",
                },
                {
                    "date": "2026-07-18",
                    "close_date": "2026-07-25",
                    "description": "STARBUCKS AIRPORT",
                    "normalized_merchant": "STARBUCKS",
                    "amount": -6.0,
                    "currency": "USD",
                    "category": "Leisure",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "expense",
                },
            ],
        )
        self._insert_txns(
            file_name="galicia_jul.pdf",
            file_id="galicia_jul_1",
            bank="galicia",
            txns=[
                {
                    "date": "2026-07-15",
                    "close_date": "2026-07-28",
                    "description": "TIENDA DE CAFE",
                    "normalized_merchant": "TIENDA DE CAFE",
                    "amount": -4000.0,
                    "currency": "ARS",
                    "category": "Leisure",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "expense",
                    "account_type": "checking",
                },
                {
                    "date": "2026-06-15",
                    "close_date": "2026-06-28",
                    "description": "TIENDA DE CAFE BELGRANO",
                    "normalized_merchant": "TIENDA DE CAFE",
                    "amount": -3200.0,
                    "currency": "ARS",
                    "category": "Leisure",
                    "macro_group": "10% Leisure & Others",
                    "flow_type": "expense",
                    "account_type": "checking",
                },
            ],
        )

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_coffee_cafe_accented_queries_zero_external_calls_and_native_refund_totals(self):
        saved_key = os.environ.pop("GEMINI_API_KEY", None)

        def _forbid(*args, **kwargs):
            raise AssertionError("External network or Gemini call attempted during local search!")

        try:
            with (
                mock.patch("data_analysis.analysis.get_client", side_effect=_forbid),
                mock.patch.object(urllib.request, "urlopen", side_effect=_forbid),
                mock.patch.object(socket, "create_connection", side_effect=_forbid),
            ):
                for query in ("coffee", "cafe", "café"):
                    res = self.client.get(f"/api/search?q={urllib.parse.quote(query)}&month=2026-07")
                    self.assertEqual(res.status_code, 200, f"Search failed for '{query}'")
                    body = res.get_json()
                    self.assertIs(body["engine"]["zero_external_api_calls"], True)
                    merchants = [r["normalized_merchant"] for r in body["results"]]
                    self.assertIn("STARBUCKS", merchants, f"STARBUCKS missing for '{query}'")
                    self.assertIn("TIENDA DE CAFE", merchants, f"TIENDA DE CAFE missing for '{query}'")

                    # Coffee matches must rank strictly ahead of unrelated utilities (if present)
                    coffee_indices = [
                        i for i, m in enumerate(merchants) if m in ("STARBUCKS", "TIENDA DE CAFE")
                    ]
                    if "EDENOR" in merchants:
                        self.assertLess(max(coffee_indices), merchants.index("EDENOR"))
                    else:
                        self.assertNotIn("EDENOR", merchants)
                    self.assertNotIn("CARREFOUR", merchants)

                    # INV-05 source statement citations
                    self.assertIn("bbva_jul.pdf", body["source_files"])
                    self.assertIn("galicia_jul.pdf", body["source_files"])

                    # INV-01 native separation (ARS never mixed with USD) & INV-02 refund netting:
                    # Gross ARS: 5000 + 4000 = 9000; Net ARS: 9000 - 1000 refund = 8000; USD: 6.0
                    self.assertEqual(body["totals"]["gross_expense_by_currency"], {"ARS": 9000.0, "USD": 6.0})
                    self.assertEqual(body["totals"]["net_spend_by_currency"], {"ARS": 8000.0, "USD": 6.0})
        finally:
            if saved_key is not None:
                os.environ["GEMINI_API_KEY"] = saved_key

    def test_sql_metadata_filters_and_invalid_search_params(self):
        # currency filter
        r_usd = self.client.get("/api/search?q=coffee&currency=USD")
        self.assertEqual(r_usd.status_code, 200)
        usd_body = r_usd.get_json()
        self.assertEqual(usd_body["count"], 1)
        self.assertEqual(usd_body["results"][0]["currency"], "USD")
        self.assertEqual(usd_body["totals"]["net_spend_by_currency"], {"USD": 6.0})

        # account_type filter
        r_chk = self.client.get("/api/search?q=cafe&account_type=checking&month=2026-07")
        self.assertEqual(r_chk.status_code, 200)
        chk_body = r_chk.get_json()
        self.assertEqual(chk_body["count"], 1)
        self.assertEqual(chk_body["results"][0]["normalized_merchant"], "TIENDA DE CAFE")

        # category filter
        r_cat = self.client.get("/api/search?q=coffee&category=Utilities")
        self.assertEqual(r_cat.status_code, 200)
        self.assertEqual(r_cat.get_json()["count"], 0)

        # month filter isolates June vs July
        r_jun = self.client.get("/api/search?q=cafe&month=2026-06")
        self.assertEqual(r_jun.status_code, 200)
        self.assertEqual(r_jun.get_json()["count"], 1)
        self.assertEqual(r_jun.get_json()["totals"]["net_spend_by_currency"], {"ARS": 3200.0})

        # Invalid query parameters -> 400
        for bad_url in (
            "/api/search?q=",
            "/api/search",
            "/api/search?q=coffee&currency=EUR",
            "/api/search?q=coffee&limit=0",
            "/api/search?q=coffee&limit=501",
            "/api/search?q=coffee&limit=abc",
            "/api/search?q=coffee&month=2026-13",
        ):
            self.assertEqual(
                self.client.get(bad_url).status_code,
                400,
                f"Expected HTTP 400 for {bad_url}",
            )

    def test_manual_transaction_is_embedded_and_searchable_and_text_excludes_numbers_dates(self):
        # build_embedding_text excludes raw numeric amounts and dates
        emb_text = build_embedding_text(
            {
                "normalized_merchant": "Havanna Cafe",
                "description": "HAVANNA CAFE RECOLETA",
                "category": "Leisure",
                "macro_group": "10% Leisure & Others",
                "notes": "Morning espresso",
                "amount": -98765.43,
                "date": "2026-07-19",
                "close_date": "2026-07-25",
            }
        )
        self.assertNotIn("98765", emb_text)
        self.assertNotIn("2026-07-19", emb_text)
        self.assertNotIn("2026-07-25", emb_text)
        self.assertIn("havanna", emb_text)
        self.assertIn("morning espresso", emb_text)

        # POST /api/manual_transactions immediately embeds into transaction_vectors
        saved_key = os.environ.pop("GEMINI_API_KEY", None)
        try:
            r_create = self.client.post(
                "/api/manual_transactions",
                json={
                    "date": "2026-07-22",
                    "description": "CAFE MARTINEZ OBELISCO",
                    "amount": -4500.0,
                    "currency": "ARS",
                    "flow_type": "expense",
                    "category": "Leisure",
                    "macro_group": "10% Leisure & Others",
                    "account_type": "cash",
                    "notes": "Flat white coffee",
                },
            )
            self.assertEqual(r_create.status_code, 201)
            txn_id = r_create.get_json()["transaction"]["id"]

            with db.fresh_connection(self.db_path) as conn:
                vec = db.get_transaction_vector(conn, txn_id)
                self.assertIsNotNone(vec)
                self.assertEqual(len(vec), 384)

            r_search = self.client.get("/api/search?q=coffee&account_type=cash")
            self.assertEqual(r_search.status_code, 200)
            s_body = r_search.get_json()
            self.assertEqual(s_body["count"], 1)
            self.assertEqual(s_body["results"][0]["id"], txn_id)
            self.assertEqual(s_body["results"][0]["source_file"], "manual")
        finally:
            if saved_key is not None:
                os.environ["GEMINI_API_KEY"] = saved_key


class TestDuplicateChargesSubscriptionsAndPriceCreep(unittest.TestCase, _IsolatedFlaskMixin):
    """INT-006 Criteria 2 & 3: duplicate_charge (<=48h vs 72h), active/stopped subs, price_creep (+30%), cuotas excluded."""

    def setUp(self):
        self._setup_isolated_flask()

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_duplicate_charge_24h_and_48h_detected_but_72h_excluded(self):
        self._insert_txns(
            file_name="bbva_dup_test.pdf",
            file_id="dup_1",
            bank="bbva",
            txns=[
                # 24h pair -> MUST trigger
                {
                    "date": "2026-07-10",
                    "close_date": "2026-07-25",
                    "description": "FARMACITY PALERMO",
                    "normalized_merchant": "FARMACITY",
                    "amount": -12000.0,
                    "category": "Health",
                    "macro_group": "70% Needs/Fixed Pays",
                },
                {
                    "date": "2026-07-11",
                    "close_date": "2026-07-25",
                    "description": "FARMACITY PALERMO",
                    "normalized_merchant": "FARMACITY",
                    "amount": -12000.0,
                    "category": "Health",
                    "macro_group": "70% Needs/Fixed Pays",
                },
                # 72h pair -> MUST NOT trigger
                {
                    "date": "2026-07-20",
                    "close_date": "2026-07-25",
                    "description": "YPF ESTACION",
                    "normalized_merchant": "YPF",
                    "amount": -20000.0,
                    "category": "Utilities",
                    "macro_group": "70% Needs/Fixed Pays",
                },
                {
                    "date": "2026-07-23",
                    "close_date": "2026-07-25",
                    "description": "YPF ESTACION",
                    "normalized_merchant": "YPF",
                    "amount": -20000.0,
                    "category": "Utilities",
                    "macro_group": "70% Needs/Fixed Pays",
                },
            ],
        )
        self._insert_txns(
            file_name="galicia_dup_test.pdf",
            file_id="dup_2",
            bank="galicia",
            txns=[
                # 48h boundary pair -> MUST trigger
                {
                    "date": "2026-07-14",
                    "close_date": "2026-07-28",
                    "description": "COTO DIGITAL",
                    "normalized_merchant": "COTO",
                    "amount": -15000.0,
                    "category": "Supermarket",
                    "macro_group": "70% Needs/Fixed Pays",
                },
                {
                    "date": "2026-07-16",
                    "close_date": "2026-07-28",
                    "description": "COTO DIGITAL",
                    "normalized_merchant": "COTO",
                    "amount": -15000.0,
                    "category": "Supermarket",
                    "macro_group": "70% Needs/Fixed Pays",
                },
            ],
        )

        r = self.client.get("/api/leakage")
        self.assertEqual(r.status_code, 200)
        alerts = [a for a in r.get_json()["alerts"] if a["signal_type"] == "duplicate_charge"]
        by_merchant = {a["evidence"]["merchant"]: a for a in alerts}

        self.assertIn("FARMACITY", by_merchant)
        self.assertIn("COTO", by_merchant)
        self.assertNotIn("YPF", by_merchant)

        farma = by_merchant["FARMACITY"]
        self.assertEqual(farma["severity"], "high")
        self.assertEqual(farma["source_files"], ["bbva_dup_test.pdf"])
        self.assertEqual(farma["evidence"]["days_apart"], 1)
        self.assertEqual(len(farma["evidence"]["transactions"]), 2)
        self.assertEqual(
            [t["date"] for t in farma["evidence"]["transactions"]],
            ["2026-07-10", "2026-07-11"],
        )
        self.assertTrue(all(isinstance(t["id"], int) for t in farma["evidence"]["transactions"]))

        coto = by_merchant["COTO"]
        self.assertEqual(coto["source_files"], ["galicia_dup_test.pdf"])
        self.assertEqual(coto["evidence"]["days_apart"], 2)

    def test_active_subscription_price_creep_30pct_cuotas_excluded_and_stopped_sub(self):
        # 3 consecutive months of NETFLIX with +30% jump on the 3rd bill
        for m, amt, fname in (
            ("2026-06", -10000.0, "bbva_2026_06.pdf"),
            ("2026-07", -10000.0, "bbva_2026_07.pdf"),
            ("2026-08", -13000.0, "bbva_2026_08.pdf"),
        ):
            self._insert_txns(
                file_name=fname,
                file_id=f"sub_{m}",
                bank="bbva",
                txns=[
                    {
                        "date": f"{m}-05",
                        "close_date": f"{m}-25",
                        "description": "NETFLIX.COM",
                        "normalized_merchant": "NETFLIX",
                        "amount": amt,
                        "category": "Streaming",
                        "macro_group": "10% Leisure & Others",
                    }
                ],
            )

        # Installment plan (C.01/12 .. C.03/12) -> MUST NOT be misclassified as subscription
        for idx, m in enumerate(("2026-06", "2026-07", "2026-08"), start=1):
            self._insert_txns(
                file_name=f"bbva_cuota_{m}.pdf",
                file_id=f"cuota_{m}",
                bank="bbva",
                txns=[
                    {
                        "date": f"{m}-10",
                        "close_date": f"{m}-25",
                        "description": f"MERCADOLIBRE TV C.0{idx}/12",
                        "normalized_merchant": "MERCADOLIBRE TV",
                        "amount": -40000.0,
                        "installment": f"0{idx}/12",
                        "category": "Leisure",
                        "macro_group": "10% Leisure & Others",
                    }
                ],
            )

        # Stopped subscription (SPOTIFY in 2026-05 & 2026-06, absent in 2026-07 & 2026-08)
        for m in ("2026-05", "2026-06"):
            self._insert_txns(
                file_name=f"bbva_spot_{m}.pdf",
                file_id=f"spot_{m}",
                bank="bbva",
                txns=[
                    {
                        "date": f"{m}-02",
                        "close_date": f"{m}-25",
                        "description": "SPOTIFY",
                        "normalized_merchant": "SPOTIFY",
                        "amount": -5000.0,
                        "category": "Streaming",
                        "macro_group": "10% Leisure & Others",
                    }
                ],
            )

        body = self.client.get("/api/leakage").get_json()
        alerts = body["alerts"]

        active_subs = [a for a in alerts if a["signal_type"] == "active_subscription"]
        sub_merchants = [a["evidence"]["merchant"] for a in active_subs]
        self.assertIn("NETFLIX", sub_merchants)
        self.assertNotIn("MERCADOLIBRE TV", sub_merchants)
        self.assertNotIn("SPOTIFY", sub_merchants)

        netflix_sub = next(a for a in active_subs if a["evidence"]["merchant"] == "NETFLIX")
        self.assertEqual(netflix_sub["monthly_impact"], 13000.0)
        self.assertEqual(netflix_sub["annualized_impact"], 156000.0)
        self.assertEqual(netflix_sub["evidence"]["streak_months"], 3)
        self.assertEqual(
            netflix_sub["source_files"],
            ["bbva_2026_06.pdf", "bbva_2026_07.pdf", "bbva_2026_08.pdf"],
        )

        creeps = [a for a in alerts if a["signal_type"] == "price_creep"]
        self.assertEqual(len(creeps), 1)
        creep = creeps[0]
        self.assertEqual(creep["evidence"]["merchant"], "NETFLIX")
        self.assertEqual(creep["severity"], "high")
        self.assertEqual(creep["evidence"]["pct_increase"], 30.0)
        self.assertEqual(creep["monthly_impact"], 3000.0)
        self.assertEqual(creep["annualized_impact"], 36000.0)
        self.assertEqual(
            creep["source_files"],
            ["bbva_2026_06.pdf", "bbva_2026_07.pdf", "bbva_2026_08.pdf"],
        )

        stopped_merchants = [s["merchant"] for s in body["stopped_subscriptions"]]
        self.assertIn("SPOTIFY", stopped_merchants)


class TestAcknowledgmentsPersistenceAndRestore(unittest.TestCase, _IsolatedFlaskMixin):
    """INT-006 Criterion 4: Dismiss, expected, resolved, invalid status, persist & restore."""

    def setUp(self):
        self._setup_isolated_flask()
        self._insert_txns(
            file_name="bbva_ack.pdf",
            file_id="ack_1",
            bank="bbva",
            txns=[
                {
                    "date": "2026-07-01",
                    "close_date": "2026-07-25",
                    "description": "DB.RG 4815",
                    "normalized_merchant": "DB.RG 4815",
                    "amount": -18000.0,
                    "category": "Taxes/Fees",
                    "macro_group": "70% Needs/Fixed Pays",
                }
            ],
        )

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_acknowledge_dismiss_expected_resolved_invalid_and_restore(self):
        initial = self.client.get("/api/leakage").get_json()
        self.assertGreaterEqual(len(initial["alerts"]), 1)
        target = next(a for a in initial["alerts"] if a["signal_type"] == "fees_fx_tax")
        fp = target["fingerprint"]
        st = target["signal_type"]

        # Invalid status & empty fields -> 400
        self.assertEqual(
            self.client.post(
                "/api/leakage/acknowledge",
                json={"signal_type": st, "fingerprint": fp, "status": "ignored"},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/leakage/acknowledge",
                json={"signal_type": "", "fingerprint": fp, "status": "dismissed"},
            ).status_code,
            400,
        )

        # Dismiss -> persisted in DB, hidden from active alerts, shown with include_acknowledged=true
        r_dismiss = self.client.post(
            "/api/leakage/acknowledge",
            json={"signal_type": st, "fingerprint": fp, "status": "dismissed", "note": "Verified"},
        )
        self.assertEqual(r_dismiss.status_code, 200)
        self.assertEqual(r_dismiss.get_json()["acknowledgment"]["status"], "dismissed")

        with db.fresh_connection(self.db_path) as conn:
            row = db.get_leakage_acknowledgment(conn, fp)
            self.assertIsNotNone(row)
            self.assertEqual(row["status"], "dismissed")
            self.assertEqual(row["note"], "Verified")

        hidden = self.client.get("/api/leakage").get_json()
        self.assertNotIn(fp, [a["fingerprint"] for a in hidden["alerts"]])
        self.assertEqual(hidden["summary"]["acknowledged_count"], 1)
        self.assertEqual(hidden["acknowledged_alerts"], [])

        shown = self.client.get("/api/leakage?include_acknowledged=true").get_json()
        ack_fps = [a["fingerprint"] for a in shown["acknowledged_alerts"]]
        self.assertIn(fp, ack_fps)

        # Update statuses to 'expected' and 'resolved'
        for new_status in ("expected", "resolved"):
            r_upd = self.client.post(
                "/api/leakage/acknowledge",
                json={"signal_type": st, "fingerprint": fp, "status": new_status},
            )
            self.assertEqual(r_upd.status_code, 200)
            self.assertEqual(r_upd.get_json()["acknowledgment"]["status"], new_status)

        # Restore via DELETE (200, repeat -> 404)
        enc_fp = urllib.parse.quote(fp, safe="")
        self.assertEqual(self.client.delete(f"/api/leakage/acknowledge/{enc_fp}").status_code, 200)
        self.assertEqual(self.client.delete(f"/api/leakage/acknowledge/{enc_fp}").status_code, 404)

        restored = self.client.get("/api/leakage").get_json()
        self.assertIn(fp, [a["fingerprint"] for a in restored["alerts"]])
        self.assertEqual(restored["summary"]["acknowledged_count"], 0)


class TestRemainingLeakageSignalsAndFX(unittest.TestCase, _IsolatedFlaskMixin):
    """uva_drag, fees_fx_tax, uncategorized_blind_spot + suggest_category, gastos_hormiga, FX."""

    def setUp(self):
        self._setup_isolated_flask()
        with db.fresh_connection(self.db_path) as conn:
            # UVA rises +25% (1000 -> 1250) while USD MEP rises +5% (1000 -> 1050) -> real USD drag
            db.create_debt(
                conn,
                name="Hipotecario UVA",
                lender="BNA",
                debt_type="uva_loan",
                is_uva_indexed=True,
                original_principal=2000.0,
                principal_remaining=1000.0,
                principal_unit="UVA",
                interest_rate_tna=8.0,
                monthly_payment_units=50.0,
            )
            db.upsert_uva_rate(conn, as_of_date="2026-06-01", ars_per_uva=1000.0)
            db.upsert_uva_rate(conn, as_of_date="2026-07-01", ars_per_uva=1250.0)

        self._insert_txns(
            file_name="bbva_signals.pdf",
            file_id="sig_1",
            bank="bbva",
            txns=[
                # FX tax perceptions (high severity, MEP guidance)
                {
                    "date": "2026-07-03",
                    "close_date": "2026-07-25",
                    "description": "DB.RG 4815",
                    "normalized_merchant": "DB.RG 4815",
                    "amount": -15000.0,
                    "category": "Taxes/Fees",
                    "macro_group": "70% Needs/Fixed Pays",
                },
                {
                    "date": "2026-07-04",
                    "close_date": "2026-07-25",
                    "description": "IMP.PAIS",
                    "normalized_merchant": "IMP.PAIS",
                    "amount": -10000.0,
                    "category": "Taxes/Fees",
                    "macro_group": "70% Needs/Fixed Pays",
                },
                # Bank fees & financing interest (medium severity)
                {
                    "date": "2026-07-06",
                    "close_date": "2026-07-25",
                    "description": "COMISION MANTENIMIENTO DE CUENTA",
                    "normalized_merchant": "COMISION MANTENIMIENTO",
                    "amount": -8000.0,
                    "category": "Taxes/Fees",
                    "macro_group": "70% Needs/Fixed Pays",
                },
                {
                    "date": "2026-07-07",
                    "close_date": "2026-07-25",
                    "description": "INTERESES FINANCIACION",
                    "normalized_merchant": "INTERESES FINANCIACION",
                    "amount": -4000.0,
                    "category": "Taxes/Fees",
                    "macro_group": "70% Needs/Fixed Pays",
                },
                # Labeled coffee merchant to train nearest-neighbor category suggestion
                {
                    "date": "2026-07-01",
                    "close_date": "2026-07-25",
                    "description": "STARBUCKS ALTO PALERMO",
                    "normalized_merchant": "STARBUCKS",
                    "amount": -6000.0,
                    "category": "Leisure",
                    "macro_group": "10% Leisure & Others",
                },
                # Uncategorized blind spot semantically similar to STARBUCKS / coffee
                {
                    "date": "2026-07-09",
                    "close_date": "2026-07-25",
                    "description": "TIENDA DE CAFE EXPRESS",
                    "normalized_merchant": "TIENDA DE CAFE",
                    "amount": -5500.0,
                    "category": "Other/Uncategorized",
                    "macro_group": "10% Leisure & Others",
                },
                # Gastos hormiga: 4x small-ticket food delivery
                *[
                    {
                        "date": f"2026-07-{10 + i * 3:02d}",
                        "close_date": "2026-07-25",
                        "description": f"PEDIDOSYA ORDER {i}",
                        "normalized_merchant": "PEDIDOSYA",
                        "amount": -8000.0,
                        "category": "Food Delivery",
                        "macro_group": "10% Leisure & Others",
                    }
                    for i in range(4)
                ],
            ],
        )

    def tearDown(self):
        self._teardown_isolated_flask()

    def test_all_remaining_signals_suggest_category_and_fx_handling(self):
        # First call with NO fx_rates -> fx_missing=True graceful degradation
        r_missing = self.client.get("/api/leakage?convert_to=USD")
        self.assertEqual(r_missing.status_code, 200)
        missing_body = r_missing.get_json()
        self.assertIs(missing_body["fx_missing"], True)
        self.assertEqual(missing_body["mode"], "native")
        self.assertIsNone(missing_body["fx_applied"])

        # Add manual FX rates (MEP +5% while UVA grew +25%)
        with db.fresh_connection(self.db_path) as conn:
            db.upsert_fx_rate(conn, as_of_date="2026-06-01", ars_per_usd_mep=1000.0)
            db.upsert_fx_rate(conn, as_of_date="2026-07-01", ars_per_usd_mep=1050.0)

        # Invalid convert_to -> 400
        self.assertEqual(self.client.get("/api/leakage?convert_to=EUR").status_code, 400)

        # Native mode check for all signals
        native = self.client.get("/api/leakage").get_json()
        alerts = native["alerts"]
        by_type: dict[str, list[dict]] = {}
        for a in alerts:
            by_type.setdefault(a["signal_type"], []).append(a)

        # 1. uva_drag
        self.assertIn("uva_drag", by_type)
        uva = by_type["uva_drag"][0]
        self.assertEqual(uva["severity"], "high")
        self.assertIs(uva["evidence"]["uva_leakage_alert"], True)
        self.assertEqual(uva["source_files"], ["manual_debt"])

        # 2. fees_fx_tax (both FX perception high + bank fees medium)
        self.assertIn("fees_fx_tax", by_type)
        by_subtype = {a["evidence"]["subtype"]: a for a in by_type["fees_fx_tax"]}
        self.assertIn("fx_tax_perception", by_subtype)
        self.assertEqual(by_subtype["fx_tax_perception"]["severity"], "high")
        self.assertEqual(by_subtype["fx_tax_perception"]["evidence"]["total"], 25000.0)
        self.assertIn("MEP", by_subtype["fx_tax_perception"]["summary"])
        self.assertIn("bank_fees_interest", by_subtype)
        self.assertEqual(by_subtype["bank_fees_interest"]["severity"], "medium")
        self.assertEqual(by_subtype["bank_fees_interest"]["evidence"]["total"], 12000.0)

        # 3. uncategorized_blind_spot + suggest_category endpoint
        # STARBUCKS (cos=0.6349, coffee concept match) must beat 4x PEDIDOSYA (cos=0.4283 each).
        self.assertIn("uncategorized_blind_spot", by_type)
        uncat = by_type["uncategorized_blind_spot"][0]
        uncat_item = uncat["evidence"]["top_items"][0]
        self.assertIsNotNone(uncat_item["suggested_category"])
        self.assertEqual(
            uncat_item["suggested_category"]["category"],
            "Leisure",
            (
                f"Expected nearest semantic neighbor 'Leisure' (STARBUCKS, cos=0.6349) for "
                f"'TIENDA DE CAFE EXPRESS', got {uncat_item['suggested_category']}"
            ),
        )

        r_sug = self.client.get(f"/api/transactions/{uncat_item['id']}/suggest_category")
        self.assertEqual(r_sug.status_code, 200)
        self.assertEqual(r_sug.get_json()["suggestion"]["category"], "Leisure")
        self.assertEqual(self.client.get("/api/transactions/999999/suggest_category").status_code, 404)

        # Regression: unrelated uncategorized merchant must NOT falsely match 'Food Delivery' (4x PEDIDOSYA)
        from data_analysis.analysis import suggest_category_for_transaction

        with db.fresh_connection(self.db_path) as conn:
            ferr_sug = suggest_category_for_transaction(
                conn,
                {
                    "description": "FERRETERIA EL TORNILLO",
                    "normalized_merchant": "FERRETERIA EL TORNILLO",
                    "category": "Other/Uncategorized",
                    "macro_group": "10% Leisure & Others",
                },
            )
            self.assertTrue(
                ferr_sug is None or ferr_sug["category"] != "Food Delivery",
                f"Unrelated merchant falsely matched Food Delivery: {ferr_sug}",
            )

    def test_gastos_hormiga_and_fx_conversion(self):
        with db.fresh_connection(self.db_path) as conn:
            db.upsert_fx_rate(conn, as_of_date="2026-06-01", ars_per_usd_mep=1000.0)
            db.upsert_fx_rate(conn, as_of_date="2026-07-01", ars_per_usd_mep=1050.0)

        native = self.client.get("/api/leakage").get_json()
        hormiga_list = [a for a in native["alerts"] if a["signal_type"] == "gastos_hormiga"]
        self.assertEqual(len(hormiga_list), 1)
        hormiga = hormiga_list[0]
        self.assertEqual(hormiga["evidence"]["merchant"], "PEDIDOSYA")
        self.assertEqual(hormiga["evidence"]["count"], 4)
        self.assertEqual(hormiga["evidence"]["total_spend"], 32000.0)
        self.assertEqual(hormiga["annualized_impact"], 384000.0)

        # Converted mode check (latest MEP = 1050.0)
        conv = self.client.get("/api/leakage?convert_to=USD").get_json()
        self.assertEqual(conv["mode"], "converted")
        self.assertEqual(conv["currency"], "USD")
        self.assertEqual(conv["fx_applied"]["rate"], 1050.0)
        self.assertEqual(conv["summary"]["currency"], "USD")
        self.assertGreater(conv["summary"]["monthly_total"], 0.0)
        self.assertGreater(conv["summary"]["annualized_total"], 0.0)
        for sig in conv["alerts"]:
            self.assertEqual(sig["converted_currency"], "USD")
            self.assertAlmostEqual(
                sig["converted_annualized_impact"],
                round(sig["annualized_impact"] / 1050.0, 2),
                places=2,
            )


class TestV6ToV7MigrationAndVectorCrud(unittest.TestCase):
    """v6 -> v7 schema migration preserves rows, creates leakage_acknowledgments, and vector CRUD works."""

    def test_v6_to_v7_migration_and_vector_crud(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            v6_path = str(Path(tmp_dir) / "legacy_v6.db")
            with db.fresh_connection(v6_path) as conn:
                db._migrate_v0_to_v1(conn)
                db._migrate_v1_to_v2(conn)
                db._migrate_v2_to_v3(conn)
                db._migrate_v3_to_v4(conn)
                db._migrate_v4_to_v5(conn)
                db._migrate_v5_to_v6(conn)
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 6)

                acct = db.create_account(
                    conn, name="BBVA Checking", bank="bbva", account_type="checking", currency="ARS"
                )
                db.upsert_balance_snapshot(
                    conn, account_id=acct["id"], as_of_date="2026-07-31", balance=450000.0, currency="ARS"
                )
                txn = db.create_manual_transaction(
                    conn,
                    date="2026-07-15",
                    description="STARBUCKS V6",
                    amount=-4000.0,
                    currency="ARS",
                    flow_type="expense",
                    category="Leisure",
                    macro_group="10% Leisure & Others",
                )
                pre_accounts = db.list_accounts(conn)
                conn.commit()

                # Migrate v6 -> SCHEMA_VERSION (>= 7)
                db.init_db(conn)
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION)
                self.assertGreaterEqual(db.SCHEMA_VERSION, 7)

                # Idempotent re-run
                db.init_db(conn)
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION)

                # Existing v6 rows preserved (BBVA Checking + auto-created manual Checking account)
                self.assertEqual(db.list_accounts(conn), pre_accounts)
                self.assertEqual(len(pre_accounts), 2)
                self.assertEqual(len(db.list_balance_snapshots(conn)), 1)
                self.assertEqual(db.get_transaction_by_id(conn, txn["id"])["description"], "STARBUCKS V6")

                # leakage_acknowledgments table exists & usable
                ack = db.upsert_leakage_acknowledgment(
                    conn, "duplicate_charge", "dup:test:1", "dismissed", "ok"
                )
                self.assertEqual(ack["status"], "dismissed")
                self.assertEqual(len(db.list_leakage_acknowledgments(conn, status="dismissed")), 1)
                self.assertTrue(db.delete_leakage_acknowledgment(conn, "dup:test:1"))

                # Vector CRUD round-trip (upsert -> get -> search -> delete)
                coffee_vec = encode_text("starbucks coffee")
                util_vec = encode_text("edenor electricity bill")
                db.upsert_transaction_vector(conn, txn["id"], coffee_vec)
                db.upsert_transaction_vector(conn, txn["id"] + 100, util_vec)

                fetched = db.get_transaction_vector(conn, txn["id"])
                self.assertIsNotNone(fetched)
                self.assertEqual(len(fetched), 384)

                hits = db.search_transaction_vectors(conn, encode_text("cafe"), top_k=2)
                self.assertEqual(len(hits), 2)
                self.assertEqual(hits[0]["id"], txn["id"])
                self.assertGreater(hits[0]["similarity"], hits[1]["similarity"])

                self.assertTrue(db.delete_transaction_vector(conn, txn["id"]))
                self.assertIsNone(db.get_transaction_vector(conn, txn["id"]))


class TestUIContractAndINV11INT006(unittest.TestCase):
    """UI wiring, static DOM ID integrity, node --check, and INV-11 Plotly 2.35.2 pins."""

    def test_index_html_int_006_wiring_dom_ids_js_and_cdn_pins(self):
        index_path = REPO_ROOT / "web_app" / "frontend_static" / "index.html"
        html = index_path.read_text(encoding="utf-8")

        for token in (
            "navLeakageBtn",
            "leakageTabBadge",
            "leakageView",
            "leakageCardsContainer",
            "semanticSearchInput",
            "semanticSearchResults",
            "/api/leakage",
            "/api/leakage/acknowledge",
            "/api/search",
            "/api/source_pdf",
        ):
            self.assertIn(token, html, f"Expected INT-006 UI token '{token}' in index.html")

        # INV-11: Plotly CDN primary + fallback URLs pin exact 2.35.2
        plotly_urls = re.findall(r"https://[^\s'\"]+plotly[^\s'\"]*", html, re.I)
        self.assertGreaterEqual(len(plotly_urls), 3)
        for url in plotly_urls:
            self.assertIn("2.35.2", url, f"Expected Plotly CDN pin 2.35.2 in '{url}'")

        # Check all inline <script> blocks pass node --check
        scripts = re.findall(r"<script([^>]*)>(.*?)</script>", html, re.S | re.I)
        inline_js_parts: list[str] = []
        js_checked = 0
        for attrs, body in scripts:
            attrs_lower = attrs.lower()
            if "src=" in attrs_lower:
                continue
            if "application/json" in attrs_lower:
                json.loads(body)
                continue
            inline_js_parts.append(body)
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".js", encoding="utf-8", delete=False
            ) as tmp_js:
                tmp_js.write(body)
                tmp_js_path = tmp_js.name
            try:
                proc = subprocess.run(
                    ["node", "--check", tmp_js_path],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"node --check failed on inline script:\n{proc.stderr}",
                )
                js_checked += 1
            finally:
                if os.path.exists(tmp_js_path):
                    os.remove(tmp_js_path)

        self.assertGreaterEqual(js_checked, 1)

        # Static getElementById references all exist in index.html DOM
        html_ids = set(re.findall(r'\bid\s*=\s*"([^"]+)"', html))
        html_ids |= set(re.findall(r"\bid\s*=\s*'([^']+)'", html))
        all_js = "\n".join(inline_js_parts)
        id_refs = set(re.findall(r"""getElementById\(\s*['"]([^'"]+)['"]\s*\)""", all_js))
        missing_ids = sorted(ref for ref in id_refs if ref not in html_ids)
        self.assertEqual(
            missing_ids,
            [],
            f"Found getElementById() references missing from HTML DOM: {missing_ids}",
        )


if __name__ == "__main__":
    unittest.main()
