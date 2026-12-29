"""Data loading package for statement ingestion and orchestration."""

from data_load.orchestrator import IntakeOrchestrator, run_intake
from data_load.bank import identify_bank
from data_load.extractor import extract_statement_data
from data_load.categorize import (
    categorize_transactions,
    categorize_single_transaction,
    detect_category_rule_conflicts,
    normalize_merchant,
    reapply_category_rules,
)
from data_load.transfers import reconcile_transfers
from data_load.embeddings import (
    generate_embeddings_for_transactions,
    encode_text,
    encode_transaction,
    build_embedding_text,
    download_model,
    get_embedding_backend,
    get_embedding_backend_of,
    sync_transaction_vectors,
)

__all__ = [
    "IntakeOrchestrator",
    "run_intake",
    "identify_bank",
    "extract_statement_data",
    "categorize_transactions",
    "categorize_single_transaction",
    "detect_category_rule_conflicts",
    "normalize_merchant",
    "reapply_category_rules",
    "reconcile_transfers",
    "generate_embeddings_for_transactions",
    "encode_text",
    "encode_transaction",
    "build_embedding_text",
    "download_model",
    "get_embedding_backend",
    "get_embedding_backend_of",
    "sync_transaction_vectors",
]
