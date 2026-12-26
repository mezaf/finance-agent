"""
data_load/orchestrator.py — Intake Orchestrator.

Processes bank statement PDFs through five strictly sequential steps:
  TASK 0: Bank Identification
  TASK 1: Extraction
  TASK 2: Categorization
  TASK 3: Embedding
  TASK 4: Database Write

Rules:
  - Do not skip, merge, or parallelize steps.
  - Each step's output is the next step's only input.
  - Fail loud, not silent.
"""

import os

from data_load.bank import identify_bank
from data_load.extractor import extract_statement_data
from data_load.categorize import categorize_transactions
from data_load.embeddings import generate_embeddings_for_transactions
from data_load.duplicates import clean_duplicates
from data_load.transfers import reconcile_transfers
from db import db
from db.db import write_intake_payload


def _after_persist(conn) -> dict:
    """Runs before commit: duplicates go first, so transfers pair only with real movements."""
    removed = clean_duplicates(conn)
    return {**reconcile_transfers(conn), "duplicates_removed": removed}


class IntakeOrchestrator:
    """Intake Orchestrator enforcing 5 strictly sequential processing tasks."""

    def process_file(
        self,
        pdf_path: str,
        file_id: str | None = None,
        filename: str | None = None,
        db_path: str | None = None,
        reprocess: bool = False,
    ) -> dict:
        target_filename = filename or os.path.basename(pdf_path)

        # TASK 0: Bank Identification
        task0_output = identify_bank(pdf_path, filename=target_filename)
        bank = task0_output["bank"]

        # TASK 1: Extraction
        task1_output = extract_statement_data(pdf_path, bank=bank)
        close_date = task1_output.get("close_date")
        transactions = task1_output.get("transactions", [])
        upcoming_installments = task1_output.get("upcoming_installments", [])
        balance_snapshots = task1_output.get("balance_snapshots", [])

        # Load persisted category rules before Task 2 (INV-08)
        with db.fresh_connection(db_path) as conn:
            db.init_db(conn)
            rules = db.list_category_rules(conn, enabled_only=True)

        # TASK 2: Categorization
        # (card payments are paired in Task 4, across all stored statements)
        task2_output = categorize_transactions(
            transactions, rules=rules, pair_card_payments=False
        )

        # TASK 3: Embedding
        task3_output = generate_embeddings_for_transactions(task2_output)

        # TASK 4: Database Write + transfer detection, in one transaction
        write_kwargs = {
            "file_name": target_filename,
            "bank": bank,
            "transactions": task3_output,
            "upcoming_installments": upcoming_installments,
            "file_id": file_id or target_filename,
            "on_persisted": _after_persist,
        }
        if reprocess:
            write_kwargs["reprocess"] = True
        if close_date is not None:
            write_kwargs["close_date"] = close_date
        if task1_output.get("currency_exchanges"):
            write_kwargs["currency_exchanges"] = task1_output["currency_exchanges"]
        if balance_snapshots:
            write_kwargs["balance_snapshots"] = balance_snapshots
        if db_path is not None:
            write_kwargs["db_path"] = db_path
        task4_output = write_intake_payload(**write_kwargs)

        return task4_output


def run_intake(
    pdf_path: str,
    file_id: str | None = None,
    filename: str | None = None,
    db_path: str | None = None,
    reprocess: bool = False,
) -> dict:
    """
    Helper function to run the Intake Orchestrator on a single PDF statement.

    reprocess=True re-reads an already loaded statement and adds only missing movements.
    """
    orchestrator = IntakeOrchestrator()
    return orchestrator.process_file(
        pdf_path,
        file_id=file_id,
        filename=filename,
        db_path=db_path,
        reprocess=reprocess,
    )
