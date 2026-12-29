"""INT-006 c2 — stored search vectors always match the encoder in use and the movement."""

import os
import sys
import tempfile
import types
import unittest
from contextlib import contextmanager
from unittest import mock

import main
from data_analysis.analysis import semantic_search_transactions, suggest_category_for_transaction
from data_load import embeddings
from db import db
from web_app import processor

ROWS = [
    ("Starbucks", "Leisure"), ("Cafe Martinez", "Leisure"),
    ("Coto", "Supermarket"), ("Edenor", "Utilities"),
]


class StubModel:
    """Same size as the built-in encoder, but each number means something else."""

    def __init__(self, fail_after=None):
        self.calls, self.fail_after = 0, fail_after

    def encode(self, texts, **_kwargs):
        self.calls += 1
        if self.fail_after is not None and self.calls > self.fail_after:
            raise RuntimeError("model broke")
        vectors = [list(embeddings._encode_local_semantic(t)) for t in texts]
        return [v[100:] + v[:100] for v in vectors]


@contextmanager
def encoder(model):
    """Use the given model, or the built-in encoder with False."""
    with mock.patch.dict(os.environ, {"FINANCE_EMBEDDING_BACKEND": "auto"}), \
            mock.patch.object(embeddings, "_model", model):
        yield


class EmbeddingBackendTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "t.db")
        with encoder(False):
            db.write_intake_payload(
                file_name="x.pdf", bank="bbva", file_id="x", db_path=self.path,
                transactions=embeddings.generate_embeddings_for_transactions([
                    {
                        "date": f"2026-11-0{i}", "description": name, "normalized_merchant": name,
                        "amount": -100, "currency": "ARS", "account_type": "tdc",
                        "category": category, "macro_group": "10% Leisure & Others",
                        "flow_type": "expense", "excluded_from_budget": False,
                    }
                    for i, (name, category) in enumerate(ROWS, 1)
                ]),
            )

    def sync(self):
        with db.fresh_connection(self.path) as conn:
            return embeddings.sync_transaction_vectors(conn)

    def search(self, query="cafe"):
        result = processor.search_transactions_semantic(query, db_path=self.path)
        return {r["description"] for r in result["results"]}, result["engine"]["embedding_backend"]

    def one_id(self, description):
        with db.fresh_connection(self.path) as conn:
            return conn.execute(
                "SELECT id FROM transactions WHERE description = ?", (description,)
            ).fetchone()[0]

    def test_c2_1_search_works_after_switching_both_ways(self):
        coffee = {"Starbucks", "Cafe Martinez"}
        with encoder(False):
            self.assertEqual(self.search(), (coffee, "local_semantic_hash"))
        with encoder(StubModel()):
            self.assertEqual(self.search(), (coffee, "sentence_transformers"))
        with encoder(False):
            self.assertEqual(self.search(), (coffee, "local_semantic_hash"))

    def test_c2_2_only_outdated_vectors_are_rebuilt(self):
        with encoder(False):
            self.assertEqual(self.sync()["updated"], 0)
            with db.fresh_connection(self.path) as conn:
                # A change that does not touch the vector, as removing a duplicate does
                conn.execute("UPDATE transactions SET notes = 'x' WHERE description = 'Coto'")
                conn.commit()
            self.assertEqual(self.sync()["updated"], 1)
            self.assertEqual(self.sync()["updated"], 0)
        with encoder(StubModel()):
            self.assertEqual(self.sync()["updated"], len(ROWS))
            self.assertEqual(self.sync()["updated"], 0)

    def test_c2_2_changed_word_lists_count_as_another_encoder(self):
        with encoder(False), mock.patch.object(embeddings, "_LOCAL_BACKEND_ID", "changed"):
            self.assertEqual(self.sync()["updated"], len(ROWS))

    def test_c2_3_databases_from_before_are_rebuilt_once(self):
        with db.fresh_connection(self.path) as conn:
            conn.execute("DROP TABLE transaction_vector_state")
            conn.execute("PRAGMA user_version = 19")
            conn.commit()
            db.init_db(conn)
        with encoder(False):
            self.assertEqual(self.sync()["updated"], len(ROWS))
            self.assertEqual(self.sync()["updated"], 0)

    def test_c2_4_analysis_alone_never_compares_different_encoders(self):
        with encoder(StubModel()), db.fresh_connection(self.path) as conn:
            found = semantic_search_transactions(conn, "cafe")["results"]
            self.assertEqual({r["description"] for r in found}, {"Starbucks", "Cafe Martinez"})
            query = embeddings.encode_text("cafe")
            self.assertEqual(db.search_transaction_vectors(conn, query, backend=query.backend), [])
            txn = {"description": "Cafe Tortoni"}
            self.assertIsNone(suggest_category_for_transaction(conn, txn))
            embeddings.sync_transaction_vectors(conn)
            self.assertEqual(suggest_category_for_transaction(conn, txn)["category"], "Leisure")

    def test_c2_4_plain_table_search_also_filters_by_encoder(self):
        with encoder(False), db.fresh_connection(self.path) as conn:
            conn.execute("DROP TABLE transaction_vectors")
            conn.execute("CREATE TABLE transaction_vectors (id INTEGER PRIMARY KEY, embedding TEXT)")
            conn.commit()
            self.assertEqual(embeddings.sync_transaction_vectors(conn)["updated"], len(ROWS))
            query = embeddings.encode_text("cafe")
            search = db.search_transaction_vectors
            self.assertEqual(len(search(conn, query, backend=query.backend)), len(ROWS))
            self.assertEqual(search(conn, query, backend="other"), [])

    def test_c2_5_a_model_that_fails_leaves_one_encoder(self):
        for fail_after in (0, 1):
            with self.subTest(fail_after=fail_after), encoder(StubModel(fail_after)):
                with self.assertLogs("data_load.embeddings", "ERROR"):
                    if fail_after:
                        self.sync()
                    self.assertEqual(self.search()[0], {"Starbucks", "Cafe Martinez"})
                self.assertEqual(self.sync()["backend"], "local_semantic_hash")
            with db.fresh_connection(self.path) as conn:
                backends = conn.execute("SELECT DISTINCT backend FROM transaction_vector_state")
                self.assertEqual([r[0] for r in backends], [embeddings._LOCAL_BACKEND_ID])

    def test_c2_6_vectors_without_a_movement_are_removed(self):
        coto = self.one_id("Coto")
        with encoder(False), db.fresh_connection(self.path) as conn:
            conn.execute("DELETE FROM transactions WHERE id = ?", (coto,))
            conn.commit()
            self.assertEqual(embeddings.sync_transaction_vectors(conn)["removed"], 1)
            self.assertNotIn(coto, db.list_vector_ids(conn))
            self.assertNotIn(coto, db.list_vector_ids(conn, embeddings._LOCAL_BACKEND_ID))

    def test_c2_6_a_failed_rebuild_changes_nothing(self):
        with encoder(StubModel()), db.fresh_connection(self.path) as conn:
            upsert, calls = db.upsert_transaction_vector, []

            def broken(*args):
                calls.append(1)
                if len(calls) == 3:
                    raise RuntimeError("disk full")
                upsert(*args)

            with mock.patch.object(db, "upsert_transaction_vector", broken), \
                    self.assertRaises(RuntimeError):
                embeddings.sync_transaction_vectors(conn)
            self.assertEqual(
                len(db.list_vector_ids(conn, embeddings._LOCAL_BACKEND_ID)), len(ROWS)
            )

    def test_c2_7_only_the_download_command_uses_the_network(self):
        calls = []

        class Model(StubModel):
            def __init__(self, name, local_files_only=False):
                super().__init__()
                calls.append((name, local_files_only, os.environ["HF_HUB_OFFLINE"]))
                if local_files_only:
                    raise OSError("not on this computer")

        library = types.SimpleNamespace(SentenceTransformer=Model)
        name = embeddings._MODEL_NAME
        with encoder(None), mock.patch.dict(sys.modules, {"sentence_transformers": library}), \
                mock.patch.dict(os.environ, {"FINANCE_DB_PATH": self.path}), \
                mock.patch.object(db, "DB_PATH", self.path, create=True):
            self.assertEqual(self.search(), ({"Starbucks", "Cafe Martinez"}, "local_semantic_hash"))
            self.assertEqual(calls, [(name, True, "1")])
            with mock.patch.object(sys, "argv", ["main.py", "download-model"]), \
                    mock.patch("builtins.print") as output:
                main.main()
            self.assertEqual(calls[1:], [(name, False, "0")])
            self.assertIn("MiniLM", output.call_args.args[0])
            self.assertEqual(self.search()[1], "sentence_transformers")


if __name__ == "__main__":
    unittest.main()
